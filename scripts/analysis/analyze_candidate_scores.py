#!/usr/bin/env python3
"""
analyze_candidate_scores.py — Analyse statistique hors-ligne des seuils de filtrage.

Calcule, pour CHAQUE speaker identifié (vérité terrain), les 5 sous-scores et le
composite contre CHAQUE personne ayant un voice_centroid — SANS AUCUN filtre,
seuil ni LIMIT. But : savoir si les seuils de compute_candidates.py
(s_vocal >= 0.50, s_composite > 0.25) masquent de vrais positifs (faux négatifs).

N'ÉCRIT RIEN EN BASE : sortie = un seul CSV.

Aucune écriture en base / aucune modification de compute_candidates.py.
Le calcul des 5 signaux réutilise les fonctions exactes de compute_candidates
(signal imports externes : rigueur de fidélité au système réel).

Anti-fuite statistique (leave-one-out) : quand une voix S est évaluée contre sa
PROPRE personne P (is_true_person=1), le centroïde de P est recalculé en EXCLUANT
S, car S participe déjà au voice_centroid stocké -> score artificiellement gonflé.
On reproduit fidèlement la méthode de app/modules/voice_helpers.py
compute_person_medoid_centroid() : medoid + cascade de pureté (70,50,0 cible 3,
selfie inclus) — mais SANS la requête UPDATE (aucune écriture).

Usage (dans le container editmind) :
    python /scripts/voice/analyze_candidate_scores.py
Variables d'env optionnelles :
    OUT_CSV    : chemin de sortie (défaut /data/analysis/candidate_scores_full.csv)
    MAX_SPKR   : limite le nombre de speakers traités (débogage)
    SAMPLE     : "1" pour tirer 800 speakers au hasard avec graine fixe 42
"""

import random
import sys
import time
import logging
from collections import OrderedDict

import numpy as np

# Réutilise les fonctions et constantes EXACTES de compute_candidates :
#   WEIGHTS{ vocal, gps, cofile, transcript, opwin }, VOCAL_FLOOR,
#   parse_vector, cosine_similarity, score_gps, score_cofile,
#   score_transcript, score_opwin
import compute_candidates as cc

from editmind_client import get_connection

random.seed(42)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger(__name__)

DEFAULT_OUT = "/data/analysis/candidate_scores_full.csv"

# Reference constants for LOO/metadata (identique à voice_helpers/recompute)
CASCADE_SEUILS = (70.0, 50.0, 0.0)
TARGET = 3


# ============================================================================
# Medoid + cascade (reproduction fidèle de compute_person_medoid_centroid,
# SANS la requête UPDATE). Utilisé uniquement pour le leave-one-out.
# ============================================================================
def cosine_medoid(embeddings: np.ndarray):
    """Medoid = embedding réel minimisant la somme des distances cosinus aux autres."""
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    norms = np.where(norms > 0, norms, 1.0)
    e_norm = embeddings / norms
    dist = 1.0 - (e_norm @ e_norm.T)
    idx = int(np.argmin(dist.sum(axis=1)))
    return idx, embeddings[idx]


def compute_medoid_cascade(refs, exclude_speaker_id=None):
    """
    refs : liste de dicts {'kind', 'speaker_id'|None, 'purity', 'emb'}.
           kind 'selfie' -> purity 100 (non exclu par leave-one-out).
    exclude_speaker_id : voix de la personne à EXCLURE (leave-one-out).
    Retourne le medoid (np.ndarray) du sous-ensemble choisi par cascade,
    ou None si aucune référence après exclusion.
    Algorithme strictement identique à compute_person_medoid_centroid.
    """
    pool = [r for r in refs if r["speaker_id"] != exclude_speaker_id]
    # La cascade conserve les refs (selfie inclus) dont purity >= seuil.
    chosen = None
    for thr in CASCADE_SEUILS:
        filtered = [r for r in pool if r["purity"] >= thr]
        if len(filtered) >= TARGET:
            chosen = filtered
            break
    if chosen is None:
        chosen = pool  # fallback ultime (target jamais atteint)
    if not chosen:
        return None
    embs = np.stack([r["emb"] for r in chosen])
    _, medoid_emb = cosine_medoid(embs)
    return medoid_emb


# ============================================================================
# AnalyseCache : charge les données exactement comme compute_candidates.DataCache,
# mais pour les speakers de la VÉRITÉ TERRAIN (identifiés, non bruit, avec
# embedding). Seuls *_load_speakers et *_load_files diffèrent ; le reste est
# calqué ligne à ligne sur compute_candidates pour rester fidèle au signal.
# ============================================================================
class AnalysisCache:
    def __init__(self, conn):
        self.conn = conn
        logger.info("Chargement des données (vérité terrain)...")

        self.speakers = self._load_ground_truth_speakers()
        logger.info(f"Speakers vérité terrain chargés : {len(self.speakers)}")

        self.persons = self._load_persons()
        logger.info(f"Personnes avec voice_centroid : {len(self.persons)}")

        # Embeddings vectorisés
        self.speaker_embeddings = np.array(
            [s["embedding"] for s in self.speakers], dtype=np.float64
        )

        self.files = self._load_files()
        logger.info(f"Fichiers chargés : {len(self.files)}")

        self.operator_tracker_map = self._load_operator_tracker_map()
        self.person_tracker_map = self._load_person_tracker_map()

        relevant_trackers = set()
        for (op, day), (tid, conf) in self.operator_tracker_map.items():
            relevant_trackers.add(tid)
        for person_id, (tid, conf) in self.person_tracker_map.items():
            relevant_trackers.add(tid)

        self.gps_tracks, self.gps_timestamps = self._load_gps_tracks(relevant_trackers)
        logger.info(f"GPS tracks chargés pour {len(relevant_trackers)} trackers")

        self.file_identified_persons = self._load_file_identified_persons()
        self.transcript_mentions = self._load_transcript_mentions()
        self.operator_files_by_time = self._build_operator_files_by_time()
        self.speaker_person_by_file_label = self._load_speaker_persons_by_file_label()

        # Références par personne pour le leave-one-out (medoid+cascade)
        self._build_person_refs()

    def _load_ground_truth_speakers(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT id, file_id, speaker_label, person_id,
                   acoustic_embedding::text as embedding, total_speech_s, purity_pct
            FROM speakers
            WHERE person_id IS NOT NULL AND is_noise = FALSE
                  AND acoustic_embedding IS NOT NULL
            ORDER BY id
        """)
        rows = cur.fetchall()
        cur.close()
        out = []
        for (spk_id, file_id, label, person_id, emb_str, total_s, purity) in rows:
            emb = cc.parse_vector(emb_str)
            if emb is None:
                continue
            out.append({
                "id": spk_id,
                "file_id": file_id,
                "speaker_label": label,
                "person_id": person_id,
                "embedding": emb.astype(np.float64),
                "total_speech_s": total_s,
                "purity": purity if purity is not None else 0.0,
            })
        return out

    def _load_persons(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT id, name,
                   voice_centroid::text as centroid,
                   voice_embedding::text as selfie
            FROM persons
            WHERE voice_centroid IS NOT NULL
            ORDER BY id
        """)
        out = []
        for (p_id, name, cent_str, selfie_str) in cur.fetchall():
            centroid = cc.parse_vector(cent_str)
            if centroid is None:
                continue
            person = {
                "id": p_id,
                "name": name,
                "embedding": centroid.astype(np.float64),
                "selfie": (cc.parse_vector(selfie_str) if selfie_str else None),
            }
            out.append(person)
        cur.close()
        return out

    def _load_files(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT f.id, f.filename, f.operator, f.shoot_date,
                   ft.wall_clock_start, ft.wall_clock_end, ft.method
            FROM files f
            LEFT JOIN file_timing_resolved ft ON f.id = ft.file_id
            WHERE f.id IN (SELECT DISTINCT file_id FROM speakers
                           WHERE person_id IS NOT NULL AND is_noise = FALSE
                                 AND acoustic_embedding IS NOT NULL)
            ORDER BY f.id
        """)
        files = {}
        for (f_id, filename, operator, shoot_date,
             wc_start, wc_end, method) in cur.fetchall():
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
        cur = self.conn.cursor()
        cur.execute("""
            SELECT operator, tracker_id, day_label, gps_confidence
            FROM operator_tracker_map
            ORDER BY operator, COALESCE(day_label, '')
        """)
        mapping = {}
        for (operator, tracker_id, day_label, gps_conf) in cur.fetchall():
            mapping[(operator, day_label)] = (tracker_id, gps_conf if gps_conf else 1.0)
        cur.close()
        return mapping

    def _load_person_tracker_map(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT person_id, id, gps_confidence
            FROM gps_trackers
            WHERE person_id IS NOT NULL
            ORDER BY person_id
        """)
        mapping = {}
        for (person_id, tracker_id, gps_conf) in cur.fetchall():
            mapping[person_id] = (tracker_id, gps_conf if gps_conf else 1.0)
        cur.close()
        return mapping

    def _load_gps_tracks(self, relevant_trackers):
        if not relevant_trackers:
            return {}, {}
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
        for (track_id, tracker_id, recorded_at, lat, lon) in cur.fetchall():
            tracks.setdefault(tracker_id, []).append((recorded_at, lat, lon))
        cur.close()
        timestamps = {tid: [p[0] for p in pts] for tid, pts in tracks.items()}
        return tracks, timestamps

    def _load_file_identified_persons(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT file_id, person_id
            FROM speakers
            WHERE person_id IS NOT NULL
            GROUP BY file_id, person_id
            ORDER BY file_id
        """)
        file_persons = {}
        for (file_id, person_id) in cur.fetchall():
            file_persons.setdefault(file_id, set()).add(person_id)
        cur.close()
        return file_persons

    def _load_transcript_mentions(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT file_id, person_id, mention_type, confidence, spoken_by_speaker_label
            FROM transcript_name_mentions
            ORDER BY file_id, person_id, confidence DESC
        """)
        mentions = {}
        for (file_id, person_id, mention_type, confidence, spoken_by) in cur.fetchall():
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
        index = {}
        for file_id, info in self.files.items():
            operator = info.get("operator")
            wc_start = info.get("wall_clock_start")
            if not operator or not wc_start:
                continue
            index.setdefault(operator, []).append((wc_start, file_id, info))
        for operator in index:
            index[operator].sort(key=lambda x: x[0])
        return index

    def _load_speaker_persons_by_file_label(self):
        cur = self.conn.cursor()
        cur.execute("""
            SELECT file_id, speaker_label, person_id
            FROM speakers
            WHERE person_id IS NOT NULL
        """)
        mapping = {}
        for (file_id, label, person_id) in cur.fetchall():
            mapping[(file_id, str(label))] = person_id
        cur.close()
        return mapping

    # ----- Leave-one-out (anti-fuite) --------
    def _build_person_refs(self):
        """Construit, pour chaque personne, la liste complète de ses références
        (speakers identifiés non-bruit + selfie éventuel) — comme dans
        compute_person_medoid_centroid. Utilisée pour recalculer le centroïde
        en excluant la voix évaluée."""
        self.person_refs = {}
        # speakers groupe par personne
        for s in self.speakers:
            self.person_refs.setdefault(s["person_id"], []).append({
                "kind": "speaker",
                "speaker_id": s["id"],
                "purity": s["purity"],
                "emb": s["embedding"],
            })
        # selfie par personne (purity 100)
        for p in self.persons:
            if p.get("selfie") is not None:
                self.person_refs.setdefault(p["id"], []).append({
                    "kind": "selfie",
                    "speaker_id": None,
                    "purity": 100.0,
                    "emb": p["selfie"],
                })

        # Cache leave-one-out : speaker_id -> medoid (recalculé par personne,
        # chaque speaker n'étant la voix "vraie" que d'une seule personne)
        self.loo_cache = {}

    def get_gps_position_at_time(self, tracker_id, target_time):
        """Reproduit DataCache.get_gps_position_at_time (bissect ±5 min) — utilisé
        par score_gps."""
        from bisect import bisect_left
        from datetime import timedelta
        if tracker_id not in self.gps_tracks:
            return None, None, None
        points = self.gps_tracks[tracker_id]
        if not points:
            return None, None, None
        window = timedelta(minutes=cc.GPS_PROXIMITY_WINDOW_MIN)
        min_time = target_time - window
        max_time = target_time + window
        timestamps = self.gps_timestamps.get(tracker_id)
        if timestamps is None:
            return None, None, None
        idx = bisect_left(timestamps, target_time)
        best_dist = float("inf")
        best_point = None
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

    def get_centroid_for(self, person, speaker):
        """Retourne le centroïde à comparer à `speaker` pour `person`.
        - Si person est la VRAIE personne du speaker -> medoid leave-one-out
          (exclusion du speaker dans le pool de la personne), calculé une fois.
        - Sinon -> voice_centroid stocké (le speaker n'appartient pas à cette
          personne, donc pas de fuite)."""
        if person["id"] == speaker["person_id"]:
            spk_id = speaker["id"]
            if spk_id not in self.loo_cache:
                refs = self.person_refs.get(person["id"], [])
                med = compute_medoid_cascade(refs, exclude_speaker_id=spk_id)
                self.loo_cache[spk_id] = med
            return self.loo_cache[spk_id]
        return person["embedding"]


# ============================================================================
# Boucle principale
# ============================================================================

def run(conn, out_csv, max_speakers=None, sample=False):
    start = time.time()
    cache = AnalysisCache(conn)

    speakers = cache.speakers
    if sample:
        k = min(800, len(speakers))
        speakers = random.sample(speakers, k)
        logger.info(f"SAMPLED: {k} speakers tirés au hasard (graine 42)")
    if max_speakers:
        speakers = speakers[:max_speakers]
        logger.info(f"max_speakers={max_speakers}")

    persons = cache.persons
    persons_by_id = {p["id"]: p for p in persons}

    logger.info(f"Évaluation de {len(speakers)} speakers x {len(persons)} personnes")

    import os
    os.makedirs(os.path.dirname(out_csv), exist_ok=True)
    out_handle = open(out_csv, "w", newline="")
    writer = csv_writer(out_handle)
    writer.writerow([
        "speaker_id", "person_id", "is_true_person",
        "s_vocal", "s_vocal_scaled", "s_gps", "s_cofile",
        "s_transcript", "s_opwin", "s_composite",
    ])

    n_rows = 0
    for i, speaker in enumerate(speakers):
        if i % 100 == 0:
            logger.info(
                f"Progression {i}/{len(speakers)} speakers "
                f"({n_rows} lignes, {time.time()-start:.0f}s)"
            )
        file_info = cache.files.get(speaker["file_id"], {})
        if not file_info:
            file_info = {}
        for person in persons:
            p_id = person["id"]
            # Centroïde (leave-one-out pour la vraie personne, sinon stocké)
            centroid = cache.get_centroid_for(person, speaker)
            if centroid is None:
                # personne sans références exploitables -> s_vocal impossible
                s_vocal = 0.0
            else:
                s_vocal = cc.cosine_similarity(speaker["embedding"], centroid)

            s_vocal_scaled = max(0.0, (s_vocal - cc.VOCAL_FLOOR) / (1.0 - cc.VOCAL_FLOOR))

            s_gps = cc.score_gps(speaker, person, file_info, cache)
            s_cofile = cc.score_cofile(speaker, person, cache)
            s_transcript = cc.score_transcript(speaker, person, cache, file_info)
            s_opwin = cc.score_opwin(speaker, person, cache, file_info)

            s_composite = (
                cc.WEIGHTS["vocal"] * s_vocal_scaled
                + cc.WEIGHTS["gps"] * s_gps
                + cc.WEIGHTS["cofile"] * s_cofile
                + cc.WEIGHTS["transcript"] * s_transcript
                + cc.WEIGHTS["opwin"] * s_opwin
            )

            is_true = 1 if p_id == speaker["person_id"] else 0
            writer.writerow([
                speaker["id"], p_id, is_true,
                f"{s_vocal:.6f}", f"{s_vocal_scaled:.6f}",
                f"{s_gps:.6f}", f"{s_cofile:.6f}",
                f"{s_transcript:.6f}", f"{s_opwin:.6f}",
                f"{s_composite:.6f}",
            ])
            n_rows += 1

    out_handle.close()
    logger.info(f"Terminé : {n_rows} lignes -> {out_csv} ({time.time()-start:.0f}s)")


# ============================================================================
# CLI
# ============================================================================

def main():
    import argparse, os
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default=os.environ.get("OUT_CSV", DEFAULT_OUT),
                        help="Chemin CSV de sortie")
    parser.add_argument("--max-speakers", type=int, default=None,
                        help="Ne traiter que les N premiers speakers (débogage)")
    parser.add_argument("--sample", action="store_true",
                        help="Échantillonner 800 speakers au hasard (graine 42)")
    parser.add_argument("--host", default=None,
                        help="Override PG_HOST (cf. editmind_client)")
    args = parser.parse_args()

    conn = get_connection(host=args.host)._conn
    logger.info("Connecté à la base")
    try:
        run(conn, args.out, max_speakers=args.max_speakers, sample=args.sample)
    finally:
        conn.close()
        logger.info("Done")


def csv_writer(fh):
    import csv
    return csv.writer(fh)


if __name__ == "__main__":
    main()
