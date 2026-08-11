#!/usr/bin/env python3
"""
compute_candidates.py — Voice identification: speaker-to-person candidate scoring.

Computes a 5-signal composite score for each unidentified speaker against each
known person, populating the speaker_candidates table for UI-driven identification.

Signals (barème réel, cf. WEIGHTS ci-dessous — corrigé 2026-08 : la version
précédente de ce docstring documentait un barème périmé 0.40/0.20/0.15/0.15/0.10
qui ne correspondait plus au code depuis longtemps, cf. audit_archive/2_AUDIT.md
tableau "Écarts documentation <-> réalité"):
  - S_vocal (0.70): cosine similarity of acoustic embeddings, rescaled from
    [VOCAL_FLOOR, 1.0] to [0, 1] before weighting (S_vocal clusters tightly in
    [0.5, 0.7] raw, so the floor rescale restores full variance)
  - S_gps   (0.10): GPS proximity between operator and person
  - S_cofile(0.10): co-presence in same file
  - S_transcript(0.05): name mention in transcription
  - S_opwin (0.05): identification in neighboring files (±30min)

Performance: vectorized vocal scoring, pre-loaded GPS cache, batch processing.
"""

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from bisect import bisect_left
from math import radians, sin, cos, sqrt, atan2
import logging

import numpy as np
from psycopg2.extras import execute_batch

from editmind_client import get_connection

# ============================================================================
# CONFIGURATION
# ============================================================================

# Poids mesures le 2026-08-11 sur 256 029 comparaisons reelles
# (data/analysis/calibration_poids.json). Taux de base : 1,1 % de bonnes reponses.
# Ce que vaut chaque signal quand il est fort :
#   voix        69 % entre 0,6 et 0,8 de ressemblance, 100 % au-dela de 0,8  -> LE signal
#   cofile      43,5 % (personne deja identifiee comme un autre locuteur du fichier)
#   opwin       17,8 % contre 0,3 % quand il est nul                        -> departage bien
#   transcript  10,8 % au mieux                                             -> tres faible
#   gps         87 % mais sur 339 couples seulement                         -> trop peu de donnees
# Le nom prononce passe donc de 5 % a 2 %, les 3 points vont a la fenetre horaire.
# Une regression logistique sur ces memes donnees fait MOINS bien que ces poids
# (85,2 % contre 89,8 % de bonnes reponses au rang 1) : la voix domine trop pour
# qu il y ait grand chose a redistribuer. On ne touche a rien d autre.
WEIGHTS = {
    "vocal": 0.70,
    "gps": 0.10,
    "cofile": 0.10,
    "transcript": 0.02,
    "opwin": 0.08,
}

# Vocal rescaling: map [VOCAL_FLOOR, 1.0] -> [0, 1] before weighting.
# S_vocal values cluster in [0.5, 0.7] so we rescale to give vocal full variance.
VOCAL_FLOOR = 0.40

# Depuis 2026-08 (Modification 3 de l interface voix) : le score composite et le
# seuil vocal ne servent JAMAIS de filtre pour afficher ou non des candidats
# (regle produit partagee par Remi). Ils restent reglables en option de ligne de
# commande pour des analyses ponctuelles, mais aucune ligne ne doit plus etre
# ecartee par defaut sur la seule base d un score.
MIN_COMPOSITE = 0.0
MIN_VOCAL_THRESHOLD = 0.0
GPS_PROXIMITY_WINDOW_MIN = 5  # ±5 minutes around file start
GPS_MAX_DISTANCE_M = 2000  # distance at which S_gps_raw = 0
OPWIN_WINDOW_MIN = 30  # ±30 minutes for operator window
BATCH_SIZE = 1000
PRINT_INTERVAL = 500

# Morocco timezone (UTC+1, no DST during Feb-Feb timeframe)
MOROCCO_TZ = timezone(timedelta(hours=1))

# Logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)


# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

def haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Haversine distance between two GPS points.

    Args:
        lat1, lon1, lat2, lon2: coordinates in decimal degrees

    Returns:
        distance in meters
    """
    R = 6371000  # Earth radius in meters

    lat1_rad = radians(lat1)
    lat2_rad = radians(lat2)
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)

    a = sin(dlat / 2) ** 2 + cos(lat1_rad) * cos(lat2_rad) * sin(dlon / 2) ** 2
    c = 2 * atan2(sqrt(a), sqrt(1 - a))

    return R * c


def parse_vector(vec_str: str) -> np.ndarray:
    """
    Parse a pgvector string representation to numpy array.

    pgvector format: '[0.1,0.2,...]' or None
    """
    if vec_str is None:
        return None
    vec_str = vec_str.strip()
    if not vec_str or vec_str == "None":
        return None
    # Remove brackets and parse
    vec_str = vec_str.strip("[]")
    try:
        return np.array([float(x) for x in vec_str.split(",")])
    except (ValueError, AttributeError):
        return None


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """
    Cosine similarity between two vectors.
    Handles zero vectors gracefully (returns 0).
    """
    if a is None or b is None:
        return 0.0

    norm_a = np.linalg.norm(a)
    norm_b = np.linalg.norm(b)

    if norm_a == 0 or norm_b == 0:
        return 0.0

    return float(np.dot(a, b) / (norm_a * norm_b))


# ============================================================================
# DATA LOADING & CACHING
# ============================================================================

class DataCache:
    """Pre-load all necessary data into memory for fast lookups."""

    def __init__(self, conn):
        self.conn = conn
        logger.info("Initializing data cache...")

        # Pre-load speakers
        self.speakers = self._load_speakers()
        logger.info(f"Loaded {len(self.speakers)} speakers")

        # Pre-load persons
        self.persons = self._load_persons()
        logger.info(f"Loaded {len(self.persons)} persons")

        # Build embeddings matrices, replacing None with zeros
        self.speaker_ids = [s["id"] for s in self.speakers]
        embedding_dim = 256  # pgvector dimension

        self.speaker_embeddings = np.zeros((len(self.speakers), embedding_dim))
        for i, s in enumerate(self.speakers):
            if s["embedding"] is not None:
                self.speaker_embeddings[i] = s["embedding"]

        self.person_embeddings = np.zeros((len(self.persons), embedding_dim))
        for i, p in enumerate(self.persons):
            if p["embedding"] is not None:
                self.person_embeddings[i] = p["embedding"]

        logger.info(f"Built embeddings: speakers {self.speaker_embeddings.shape}, persons {self.person_embeddings.shape}")

        # Pre-load files and timing
        self.files = self._load_files()
        logger.info(f"Loaded {len(self.files)} files")

        # Pre-load GPS infrastructure
        self.operator_tracker_map = self._load_operator_tracker_map()
        logger.info(f"Loaded operator→tracker mapping: {len(self.operator_tracker_map)} entries")

        self.person_tracker_map = self._load_person_tracker_map()
        logger.info(f"Loaded person→tracker mapping: {len(self.person_tracker_map)} entries")

        # Pre-load GPS tracks (expensive, only relevant trackers)
        relevant_trackers = set()
        for (op, day), (tid, conf) in self.operator_tracker_map.items():
            relevant_trackers.add(tid)
        for person_id, (tid, conf) in self.person_tracker_map.items():
            relevant_trackers.add(tid)

        self.gps_tracks = self._load_gps_tracks(relevant_trackers)
        logger.info(f"Loaded GPS tracks for {len(relevant_trackers)} trackers, {sum(len(v) for v in self.gps_tracks.values())} points")

        # Pre-load identified speakers per file
        self.file_identified_persons = self._load_file_identified_persons()
        logger.info(f"Loaded file→identified_persons mapping for {len(self.file_identified_persons)} files")

        # Pre-load transcript mentions
        self.transcript_mentions = self._load_transcript_mentions()
        logger.info(f"Loaded transcript mentions: {len(self.transcript_mentions)} (file, person) pairs")

        # Pre-build file indices for opwin
        self.operator_files_by_time = self._build_operator_files_by_time()
        logger.info(f"Built operator→files(time) index: {len(self.operator_files_by_time)} operators")

        # Pre-load speaker→person mapping by file and label for transcript scoring
        self.speaker_person_by_file_label = self._load_speaker_persons_by_file_label()
        logger.info(f"Loaded speaker→person mapping: {len(self.speaker_person_by_file_label)} entries")

        # Compute batch vocal scores matrix
        self.compute_batch_vocal_scores()
        logger.info(f"Computed vocal scores matrix: {self.vocal_scores.shape}")

    def _load_speakers(self):
        """Load all speakers with embeddings, excluding already identified."""
        cur = self.conn.cursor()
        cur.execute("""
            SELECT id, file_id, speaker_label, person_id,
                   acoustic_embedding::text as embedding, total_speech_s
            FROM speakers
            WHERE person_id IS NULL AND is_noise = FALSE
            ORDER BY id
        """)
        speakers = []
        for row in cur.fetchall():
            spk_id, file_id, label, person_id, emb_str, total_s = row
            embedding = parse_vector(emb_str)
            speakers.append({
                "id": spk_id,
                "file_id": file_id,
                "speaker_label": label,
                "person_id": person_id,
                "embedding": embedding,
                "total_speech_s": total_s,
            })
        cur.close()
        return speakers

    def _load_persons(self):
        """Load all persons with voice centroids."""
        cur = self.conn.cursor()
        cur.execute("""
            SELECT id, name, voice_centroid::text as centroid,
                   dossard, race_category
            FROM persons
            ORDER BY id
        """)
        persons = []
        for row in cur.fetchall():
            p_id, name, centroid_str, dossard, race_cat = row
            centroid = parse_vector(centroid_str)
            persons.append({
                "id": p_id,
                "name": name,
                "embedding": centroid,
                "dossard": dossard,
                "race_category": race_cat,
            })
        cur.close()
        return persons

    def _load_files(self):
        """Load files with timing and operator info."""
        cur = self.conn.cursor()
        cur.execute("""
            SELECT f.id, f.filename, f.operator, f.shoot_date,
                   ft.wall_clock_start, ft.wall_clock_end, ft.method
            FROM files f
            LEFT JOIN file_timing_resolved ft ON f.id = ft.file_id
            WHERE f.id IN (SELECT DISTINCT file_id FROM speakers WHERE person_id IS NULL)
            ORDER BY f.id
        """)
        files = {}
        for row in cur.fetchall():
            f_id, filename, operator, shoot_date, wc_start, wc_end, method = row
            files[f_id] = {
                "filename": filename,
                "operator": operator,
                "shoot_date": shoot_date,
                "wall_clock_start": wc_start,
                "wall_clock_end": wc_end,
                "method": method,
            }
        cur.close()
        return files

    def _load_operator_tracker_map(self):
        """Load operator→tracker mapping from operator_tracker_map."""
        cur = self.conn.cursor()
        cur.execute("""
            SELECT operator, tracker_id, day_label, gps_confidence
            FROM operator_tracker_map
            ORDER BY operator, COALESCE(day_label, '')
        """)
        mapping = {}
        for row in cur.fetchall():
            operator, tracker_id, day_label, gps_conf = row
            key = (operator, day_label)
            mapping[key] = (tracker_id, gps_conf if gps_conf else 1.0)
        cur.close()
        return mapping

    def _load_person_tracker_map(self):
        """Load person→tracker mapping from gps_trackers."""
        cur = self.conn.cursor()
        cur.execute("""
            SELECT person_id, id, gps_confidence
            FROM gps_trackers
            WHERE person_id IS NOT NULL
            ORDER BY person_id
        """)
        mapping = {}
        for row in cur.fetchall():
            person_id, tracker_id, gps_conf = row
            mapping[person_id] = (tracker_id, gps_conf if gps_conf else 1.0)
        cur.close()
        return mapping

    def _load_gps_tracks(self, relevant_trackers: set):
        """
        Load GPS points for relevant trackers, indexed by tracker_id.
        Only load points where gap_type IN ('moving', 'stationary').

        Returns: dict tracker_id → sorted list of (timestamp, lat, lon) tuples
        Also builds gps_timestamps dict for bisect binary search.
        """
        if not relevant_trackers:
            self.gps_timestamps = {}
            return {}

        cur = self.conn.cursor()
        placeholders = ",".join(["%s"] * len(relevant_trackers))
        cur.execute(f"""
            SELECT gp.track_id, gt.tracker_id, gp.recorded_at, gp.lat, gp.lon
            FROM gps_points gp
            JOIN gps_tracks gt ON gp.track_id = gt.id
            WHERE gt.tracker_id IN ({placeholders})
              AND gp.gap_type IN ('moving', 'stationary')
            ORDER BY gt.tracker_id, gp.recorded_at
        """, list(relevant_trackers))

        tracks = {}
        for row in cur.fetchall():
            track_id, tracker_id, recorded_at, lat, lon = row
            if tracker_id not in tracks:
                tracks[tracker_id] = []
            tracks[tracker_id].append((recorded_at, lat, lon))
        cur.close()

        # Build timestamps list for bisect binary search
        self.gps_timestamps = {}
        for tracker_id, points in tracks.items():
            self.gps_timestamps[tracker_id] = [p[0] for p in points]

        return tracks

    def _load_file_identified_persons(self):
        """
        For each file, load the set of person_ids already identified in that file.
        """
        cur = self.conn.cursor()
        cur.execute("""
            SELECT file_id, person_id
            FROM speakers
            WHERE person_id IS NOT NULL
            GROUP BY file_id, person_id
            ORDER BY file_id
        """)

        file_persons = {}
        for file_id, person_id in cur.fetchall():
            if file_id not in file_persons:
                file_persons[file_id] = set()
            file_persons[file_id].add(person_id)
        cur.close()

        return file_persons

    def _load_transcript_mentions(self):
        """
        Load transcript name mentions.

        Returns: dict (file_id, person_id) → {
            'mention_type': str,
            'confidence': float,
            'spoken_by_speaker_label': str or None
        }
        """
        cur = self.conn.cursor()
        cur.execute("""
            SELECT file_id, person_id, mention_type, confidence, spoken_by_speaker_label
            FROM transcript_name_mentions
            ORDER BY file_id, person_id, confidence DESC
        """)

        mentions = {}
        for file_id, person_id, mention_type, confidence, spoken_by in cur.fetchall():
            key = (file_id, person_id)
            if key not in mentions or mentions[key]["confidence"] < confidence:
                mentions[key] = {
                    "mention_type": mention_type,
                    "confidence": confidence if confidence else 0.0,
                    "spoken_by_speaker_label": spoken_by,
                }
        cur.close()

        return mentions

    def _build_operator_files_by_time(self):
        """
        Build index: operator → sorted list of (wall_clock_start, file_id, file_info).
        Used for opwin scoring.
        """
        index = {}
        for file_id, file_info in self.files.items():
            operator = file_info.get("operator")
            wc_start = file_info.get("wall_clock_start")

            if not operator or not wc_start:
                continue

            if operator not in index:
                index[operator] = []
            index[operator].append((wc_start, file_id, file_info))

        # Sort each operator's files by time
        for operator in index:
            index[operator].sort(key=lambda x: x[0])

        return index

    def _load_speaker_persons_by_file_label(self):
        """
        Pre-load mapping: (file_id, speaker_label) → person_id for identified speakers.
        Used in score_transcript to avoid DB queries.
        """
        cur = self.conn.cursor()
        cur.execute("""
            SELECT file_id, speaker_label, person_id
            FROM speakers
            WHERE person_id IS NOT NULL
        """)
        mapping = {}
        for file_id, label, person_id in cur.fetchall():
            # speaker_label is stored as text like "speaker_0" or just "0"
            mapping[(file_id, str(label))] = person_id
        cur.close()
        return mapping

    def compute_batch_vocal_scores(self):
        """
        Compute cosine similarity matrix: speakers × persons using vectorized numpy.
        Normalizes embeddings and computes all similarities at once.
        """
        # Normalize speaker embeddings
        spk_norms = np.linalg.norm(self.speaker_embeddings, axis=1, keepdims=True)
        spk_norms[spk_norms == 0] = 1  # avoid division by zero
        spk_normalized = self.speaker_embeddings / spk_norms

        # Normalize person embeddings
        per_norms = np.linalg.norm(self.person_embeddings, axis=1, keepdims=True)
        per_norms[per_norms == 0] = 1  # avoid division by zero
        per_normalized = self.person_embeddings / per_norms

        # Matrix multiplication: (n_speakers, dim) @ (dim, n_persons) → (n_speakers, n_persons)
        self.vocal_scores = spk_normalized @ per_normalized.T

    def get_gps_position_at_time(self, tracker_id: int, target_time: datetime) -> tuple:
        """
        Find the nearest GPS position for a tracker at a given time (±window_min).
        Uses binary search (bisect) for O(log n) lookup instead of O(n) scan.

        Returns: (lat, lon, None) or (None, None, None) if not found
        """
        if tracker_id not in self.gps_tracks:
            return None, None, None

        points = self.gps_tracks[tracker_id]
        if not points:
            return None, None, None

        # Window: ±5 minutes
        window = timedelta(minutes=GPS_PROXIMITY_WINDOW_MIN)
        min_time = target_time - window
        max_time = target_time + window

        # Get timestamps list for binary search
        timestamps = self.gps_timestamps.get(tracker_id)
        if timestamps is None:
            return None, None, None

        # Use bisect to find insertion point
        idx = bisect_left(timestamps, target_time)

        best_dist = float("inf")
        best_point = None

        # Search around the insertion point (window of ±50 points)
        for i in range(max(0, idx - 50), min(len(points), idx + 50)):
            recorded_at, lat, lon = points[i]
            if recorded_at < min_time:
                continue
            if recorded_at > max_time:
                break
            time_dist = abs((recorded_at - target_time).total_seconds())
            if time_dist < best_dist:
                best_dist = time_dist
                best_point = (lat, lon)

        if best_point:
            return best_point[0], best_point[1], None

        return None, None, None


# ============================================================================
# SCORING FUNCTIONS
# ============================================================================

def score_gps(speaker: dict, person: dict, file_info: dict, cache: DataCache) -> float:
    """
    Signal 2: S_gps — GPS proximity between operator and person.

    Returns: [0, 1]
    """
    operator = file_info.get("operator")
    wc_start = file_info.get("wall_clock_start")

    if not operator or not wc_start:
        return 0.0

    # Find operator tracker using empty string (all days) as day_label
    # All current operator_tracker_map entries use day_label = '' (all days)
    op_key = (operator, '')
    if op_key not in cache.operator_tracker_map:
        return 0.0

    operator_tracker_id, operator_gps_conf = cache.operator_tracker_map[op_key]

    # Find person tracker
    if person["id"] not in cache.person_tracker_map:
        return 0.0

    person_tracker_id, person_gps_conf = cache.person_tracker_map[person["id"]]

    # Get positions at wc_start
    op_lat, op_lon, _ = cache.get_gps_position_at_time(operator_tracker_id, wc_start)
    person_lat, person_lon, _ = cache.get_gps_position_at_time(person_tracker_id, wc_start)

    if op_lat is None or person_lat is None:
        return 0.0

    # Compute distance
    distance_m = haversine(op_lat, op_lon, person_lat, person_lon)

    # Linear decay: 1.0 at 0m, 0.0 at 2000m
    s_gps_raw = max(0.0, 1.0 - distance_m / GPS_MAX_DISTANCE_M)

    # Apply GPS confidence
    gps_conf = min(operator_gps_conf, person_gps_conf)

    return s_gps_raw * gps_conf


def score_cofile(speaker: dict, person: dict, cache: DataCache) -> float:
    """
    Signal 3: S_cofile — is this person already identified in the same file?

    Returns: 1.0 if yes, 0.0 if no
    """
    file_id = speaker["file_id"]

    if file_id not in cache.file_identified_persons:
        return 0.0

    if person["id"] in cache.file_identified_persons[file_id]:
        return 1.0

    return 0.0


def score_transcript(speaker: dict, person: dict, cache: DataCache, file_info: dict) -> float:
    """
    Signal 4: S_transcript — name mention in file transcription.

    Returns: [0, 1]
    """
    file_id = speaker["file_id"]

    key = (file_id, person["id"])
    if key not in cache.transcript_mentions:
        return 0.0

    mention = cache.transcript_mentions[key]
    mention_type = mention.get("mention_type", "")

    # Base score by mention type
    if mention_type == "full_name":
        s_transcript = 0.8
    elif mention_type == "first_name":
        s_transcript = 0.6
    elif mention_type == "last_name":
        s_transcript = 0.4
    else:
        s_transcript = 0.0

    # Bonus: if spoken by a different identified speaker (pre-cached lookup)
    spoken_by = mention.get("spoken_by_speaker_label")
    if spoken_by is not None:
        label_key = (file_id, str(spoken_by))
        speaker_person = cache.speaker_person_by_file_label.get(label_key)
        if speaker_person is not None and speaker_person != person["id"]:
            # Someone else mentioned this person
            s_transcript = min(1.0, s_transcript * 1.2)

    return s_transcript


def score_opwin(speaker: dict, person: dict, cache: DataCache, file_info: dict) -> float:
    """
    Signal 5: S_opwin — is person identified in neighboring files (±30min)?

    Returns: 1.0 if yes, 0.0 if no
    """
    operator = file_info.get("operator")
    wc_start = file_info.get("wall_clock_start")

    if not operator or not wc_start or operator not in cache.operator_files_by_time:
        return 0.0

    window = timedelta(minutes=OPWIN_WINDOW_MIN)
    min_time = wc_start - window
    max_time = wc_start + window

    # Check neighboring files from same operator
    for other_wc, other_file_id, other_file_info in cache.operator_files_by_time[operator]:
        if other_file_id == speaker["file_id"]:
            continue  # Skip the speaker's own file

        if min_time <= other_wc <= max_time:
            # Check if person is identified in this neighboring file
            if other_file_id in cache.file_identified_persons:
                if person["id"] in cache.file_identified_persons[other_file_id]:
                    return 1.0

    return 0.0


# ============================================================================
# MAIN PROCESSING
# ============================================================================

def process_candidates(
    conn,
    reset: bool = False,
    limit: int = None,
    person_id_filter: int = None,
    min_vocal_threshold: float = MIN_VOCAL_THRESHOLD,
    min_composite: float = MIN_COMPOSITE,
):
    """
    Main candidate computation loop.

    Args:
        conn: psycopg2 connection
        reset: if True, truncate speaker_candidates before computing
        limit: if set, only process first N speakers
        person_id_filter: if set, only compute candidates for this person
        min_vocal_threshold: minimum S_vocal to not skip (0 = no filter)
        min_composite: minimum S_composite to keep (0 = no filter)
    """

    # Initialize cache
    cache = DataCache(conn)

    # Filter speakers if needed
    speakers_to_process = cache.speakers
    if limit:
        speakers_to_process = speakers_to_process[:limit]

    logger.info(f"Processing {len(speakers_to_process)} speakers")

    # Clear table if requested
    if reset:
        cur = conn.cursor()
        cur.execute("TRUNCATE TABLE speaker_candidates")
        conn.commit()
        cur.close()
        logger.info("Truncated speaker_candidates")

    # Prepare batch insert data
    batch_data = []
    candidates_stored = 0
    total_candidates = 0
    composite_scores = []

    start_time = time.time()

    for speaker_idx, speaker in enumerate(speakers_to_process):
        if speaker_idx % PRINT_INTERVAL == 0:
            elapsed = time.time() - start_time
            logger.info(f"Progress: {speaker_idx}/{len(speakers_to_process)} speakers, "
                       f"{candidates_stored} candidates stored, "
                       f"elapsed {elapsed:.1f}s")

        speaker_id = speaker["id"]
        file_id = speaker["file_id"]
        file_info = cache.files.get(file_id, {})

        if not file_info:
            continue

        # Compute candidates for each person
        for person_idx, person in enumerate(cache.persons):
            if person_id_filter and person["id"] != person_id_filter:
                continue

            person_id = person["id"]

            # Skip if speaker already identified as this person
            if speaker["person_id"] == person_id:
                continue

            # Use precomputed vocal scores matrix instead of score_vocal()
            s_vocal = float(cache.vocal_scores[speaker_idx, person_idx])
            if s_vocal < min_vocal_threshold and person["embedding"] is not None:
                # Skip if vocal score too low and person has embedding
                continue

            # Compute remaining scores (GPS, cofile, transcript, opwin)
            s_gps = score_gps(speaker, person, file_info, cache)
            s_cofile = score_cofile(speaker, person, cache)
            s_transcript = score_transcript(speaker, person, cache, file_info)
            s_opwin = score_opwin(speaker, person, cache, file_info)

            # Rescale vocal: [VOCAL_FLOOR, 1.0] -> [0, 1] to give it full variance.
            # Keeps the raw s_vocal for DB storage (transparency / debugging).
            s_vocal_scaled = max(0.0, (s_vocal - VOCAL_FLOOR) / (1.0 - VOCAL_FLOOR))

            # Composite score (vocal dominant at 70%, weak signals as tie-breakers)
            s_composite = (
                WEIGHTS["vocal"] * s_vocal_scaled +
                WEIGHTS["gps"] * s_gps +
                WEIGHTS["cofile"] * s_cofile +
                WEIGHTS["transcript"] * s_transcript +
                WEIGHTS["opwin"] * s_opwin
            )

            # Filtre composite : avec la valeur par defaut 0.0, aucun candidat n est
            # ecarte sur la base d un score (regle produit : le score n est jamais
            # un filtre d affichage). Le filtre ne s active que si un seuil reel est
            # fourni explicitement en ligne de commande.
            if min_composite > 0 and s_composite <= min_composite:
                continue

            total_candidates += 1
            composite_scores.append(s_composite)

            # Build detail dict
            detail = {
                "s_vocal": round(s_vocal, 4),
                "s_gps": round(s_gps, 4),
                "s_cofile": round(s_cofile, 4),
                "s_transcript": round(s_transcript, 4),
                "s_opwin": round(s_opwin, 4),
            }

            # Prepare insert
            batch_data.append((
                speaker_id,
                person_id,
                detail.get("s_vocal", 0.0),
                detail.get("s_gps", 0.0),
                detail.get("s_cofile", 0.0),
                detail.get("s_transcript", 0.0),
                detail.get("s_opwin", 0.0),
                s_composite,
                file_id,
                json.dumps(detail),
                datetime.now(tz=MOROCCO_TZ),
                "suggested",
            ))

            candidates_stored += 1

            # Flush batch
            if len(batch_data) >= BATCH_SIZE:
                _insert_batch(conn, batch_data)
                batch_data = []

    # Final flush
    if batch_data:
        _insert_batch(conn, batch_data)

    elapsed = time.time() - start_time

    # Summary
    logger.info("=" * 70)
    logger.info(f"SUMMARY")
    logger.info(f"  Speakers processed: {len(speakers_to_process)}")
    logger.info(f"  Total candidate pairs evaluated: {total_candidates}")
    logger.info(f"  Candidates stored (above threshold): {candidates_stored}")
    logger.info(f"  Elapsed time: {elapsed:.1f}s")

    if composite_scores:
        logger.info(f"  Avg composite score: {np.mean(composite_scores):.4f}")
        logger.info(f"  Min/max: {np.min(composite_scores):.4f} / {np.max(composite_scores):.4f}")

        # Top 10 candidates by score
        logger.info(f"\nTop 10 candidates:")
        cur = conn.cursor()
        cur.execute("""
            SELECT speaker_id, person_id, s_composite, persons.name
            FROM speaker_candidates
            JOIN persons ON speaker_candidates.person_id = persons.id
            ORDER BY s_composite DESC
            LIMIT 10
        """)
        for spk_id, pers_id, score, name in cur.fetchall():
            logger.info(f"    Speaker {spk_id} → {name} (person {pers_id}): {score:.4f}")
        cur.close()

    logger.info("=" * 70)


def _insert_batch(conn, batch_data: list):
    """Insert a batch of speaker_candidates."""
    if not batch_data:
        return

    cur = conn.cursor()
    try:
        execute_batch(
            cur,
            """
            INSERT INTO speaker_candidates
            (speaker_id, person_id, s_vocal, s_gps, s_cofile, s_transcript, s_opwin,
             s_composite, file_id, detail, computed_at, status)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (speaker_id, person_id) DO UPDATE SET
                s_vocal = EXCLUDED.s_vocal,
                s_gps = EXCLUDED.s_gps,
                s_cofile = EXCLUDED.s_cofile,
                s_transcript = EXCLUDED.s_transcript,
                s_opwin = EXCLUDED.s_opwin,
                s_composite = EXCLUDED.s_composite,
                file_id = EXCLUDED.file_id,
                detail = EXCLUDED.detail,
                computed_at = EXCLUDED.computed_at
            """,
            batch_data,
            page_size=1000
        )
        conn.commit()
    except Exception as e:
        logger.error(f"Batch insert error: {e}")
        conn.rollback()
        raise
    finally:
        cur.close()


# ============================================================================
# CLI
# ============================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Compute speaker-to-person candidate scores for voice identification"
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Truncate speaker_candidates before computing"
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only process first N speakers (for testing)"
    )
    parser.add_argument(
        "--person-id",
        type=int,
        default=None,
        help="Only compute candidates for a specific person"
    )
    parser.add_argument(
        "--min-vocal",
        type=float,
        default=MIN_VOCAL_THRESHOLD,
        help=f"Minimum S_vocal threshold (default {MIN_VOCAL_THRESHOLD}: no filter)"
    )
    parser.add_argument(
        "--min-composite",
        type=float,
        default=MIN_COMPOSITE,
        help=f"Minimum S_composite threshold (default {MIN_COMPOSITE}: no filter)"
    )
    parser.add_argument(
        "--host",
        default=None,
        help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)"
    )

    args = parser.parse_args()

    try:
        # get_connection() (editmind_client) résout l'hôte/mot de passe sans
        # fallback en dur (corrige le bug audité : DB_CONFIG lisait DB_HOST,
        # jamais injecté par le container, avec une IP et un mot de passe
        # codés en dur en repli silencieux). On déballe la connexion psycopg2
        # native ensuite : ce script garde son propre style de curseur
        # (tuples, pas RealDictCursor) pour le DataCache vectorisé — inchangé
        # par rapport à l'architecture auditée comme saine.
        conn = get_connection(host=args.host)._conn
        logger.info("Connected to database")

        process_candidates(
            conn,
            reset=args.reset,
            limit=args.limit,
            person_id_filter=args.person_id,
            min_vocal_threshold=args.min_vocal,
            min_composite=args.min_composite,
        )

        conn.close()
        logger.info("Done")

    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
