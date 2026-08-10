#!/usr/bin/env python3
"""
ingest_diar.py — Ingestion des .diar.json PyAnnote en base de données + clustering

Portage EditMind_v0 -> EditMind (Jalon 2) depuis la version `app/ingest_diar.py`
(celle qui tournait réellement en production via run_ingest.sh — la copie à la
racine de l'ancien dépôt, `ON CONFLICT DO NOTHING`, divergeait et n'était pas
utilisée, cf. audit_archive/2_AUDIT.md Priorité 0 point 3).

Correctif P0-1 (le plus important de la mission de portage) appliqué dans
run_clustering() — cf. docs/audits/corrections_proposees_20260711.md (C1) de
l'ancien projet :
  Avant : la requête source du clustering sélectionnait TOUS les speakers avec
  embedding, sans exclure ceux déjà membres d'un cluster validated/incertain.
  Résultat : chaque passe de clustering (toutes les 500 ingestions ou 30 min en
  mode --watch) réassignait CES speakers à de nouveaux clusters 'pending',
  effaçant le travail de validation humaine en continu ("ghost clusters").
  Après : la requête exclut désormais les speakers déjà membres d'un cluster
  non-pending et les speakers marqués bruit (is_noise) ; par construction,
  l'upsert de membership ne peut plus toucher un cluster validé. Les 3 étapes
   d'écriture (delete pending, insert clusters, insert memberships) sont
   regroupées en une seule transaction, avec un garde-fou de non-régression en
   fin de passe (voir --allow-orphans).

   Refonte "affectation vocale" (Lot 1/6, calibration mesurée sur 2×500 paires
   réelles — voir le rapport de mission) : l'ancien clustering hiérarchique
   global (scipy linkage + fcluster, seuil 25 % de distance cosinus) est bien
   trop strict (95 % des clusters ne couvraient qu'un rush). Il est remplacé
   par une affectation en DEUX PHASES.

   Règle en vigueur depuis le 2026-08-11, exprimée en POURCENTAGE DE RESSEMBLANCE
   (100 % = empreintes identiques) et non plus en distance : une voix est
   rattachée automatiquement quand elle ressemble à **au moins 75 %** à un
   ancrage. Ce niveau vient d'une calibration sur 251 896 comparaisons réelles
   (data/analysis/calibration_vocale.json) : au-dessus de 75 %, moins de 2 % des
   comparaisons tombent sur quelqu'un d'autre. En interne le code raisonne encore
   en distance cosinus (75 % de ressemblance = 0.25 de distance, --threshold).
     - Phase A : rattachement de chaque empreinte non assignée à l'ANCRAGE le
       plus proche — centroid d'un cluster 'validated' OU voice_centroid d'une
       personne — si la ressemblance >= 75 %. La distance au meilleur ancrage
       d'une AUTRE personne est enregistrée (colonne runner_up_dist), ce qui
       permet de repérer les cas ambigus sans les refuser.
     - Phase B : découverte de NOUVEAUX liens entre empreintes restées non
       assignées, limitée aux paires MUTUELLEMENT plus proches voisines
       (A a B pour plus proche voisin ET B a A), agrégées transitivement —
       nouveaux clusters 'pending', runner_up_dist NULL.
   Ce remplace le filtre P0-1 par un garde-fou AUSSI, plus protecteur :
   INTOUCHABLES ABSOLUS = (1) tout speaker déjà membre d'un cluster
   validated/incertain/rejected, (2) tout speaker avec person_id IS NOT NULL,
   (3) tout speaker avec human_confirmed_at IS NOT NULL. La transaction unique,
   le garde-fou anti-orphelins et --allow-orphans sont conservés.

Modes :
  --watch           Daemon en temps réel : poll toutes les N secondes,
                    ingère dès qu'un nouveau .diar.json apparaît,
                    re-cluster automatiquement tous les K fichiers ingérés.
                    Tourne jusqu'à Ctrl+C ou création de STOP_INGEST dans le répertoire.
  --cluster         Lance une seule passe ingest + cluster
  --cluster-only    Cluster sans ingest
  --dry-run         Simulation sans écriture DB

Usage (hors container — Mac ou hôte NAS) :
  python3 scripts/voice/ingest_diar.py --watch --host 192.168.1.100
  python3 scripts/voice/ingest_diar.py --watch --host 192.168.1.100 --poll-interval 20
  python3 scripts/voice/ingest_diar.py --cluster --host 192.168.1.100
  python3 scripts/voice/ingest_diar.py --cluster-only --host 192.168.1.100
  python3 scripts/voice/ingest_diar.py --dry-run --cluster --host 192.168.1.100

Signaux de contrôle (dans le CONTROL_DIR, cf. --control-dir) :
  touch STOP_INGEST     → arrêt propre après le cycle en cours
  touch FORCE_CLUSTER   → déclenche un reclustering immédiat (sans attendre --cluster-interval)
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
from psycopg2.extras import RealDictCursor, execute_values

from editmind_client import get_connection


def _parse_vector(v) -> list:
    """
    Convertit une valeur pgvector en liste Python.
    psycopg2 sans adapter retourne le vecteur comme string '[0.1,-0.2,...]'.
    """
    if isinstance(v, (list, np.ndarray)):
        return v
    if isinstance(v, str):
        return [float(x) for x in v.strip('[]').split(',')]
    raise ValueError(f"Type inattendu pour embedding: {type(v)}")

# ── Configuration ──────────────────────────────────────────────────────────────

IN_DOCKER = os.path.exists("/.dockerenv")

EXTRACT_ROOT = (
    Path("/lrt/EXTRACT") if IN_DOCKER
    else Path("/mnt/user/TEMP/DEMO-SHOOT/EXTRACT")
)
RESULTS_MD = (
    Path("/data/RESULTS.md") if IN_DOCKER
    else Path("/mnt/system/appdata/EditMind/RESULTS.md")
)
CONTROL_DIR = (
    Path("/data") if IN_DOCKER
    else Path("/mnt/system/appdata/EditMind")
)

# Regle de rattachement automatique, decidee le 2026-08-11 sur mesure.
# On raisonne en POURCENTAGE DE RESSEMBLANCE (100 % = empreintes identiques), jamais en
# distance : une ressemblance de 75 % correspond a une distance cosinus de 0.25.
# Calibration mesuree sur 251 896 comparaisons reelles (data/analysis/calibration_vocale.json) :
# au-dessus de 75 % de ressemblance, moins de 2 % des comparaisons tombent sur quelqu un
# d autre. C est le niveau retenu pour rattacher SANS relecture humaine.
DEFAULT_MIN_SIMILARITY   = 0.75  # ressemblance minimale pour un rattachement automatique
DEFAULT_THRESHOLD        = 1.0 - DEFAULT_MIN_SIMILARITY   # meme regle exprimee en distance
# Ecart minimum avec le meilleur ancrage d une AUTRE personne. Devenu inutile a 75 % de
# ressemblance (la calibration y garantit deja moins de 2 % d erreur), donc desactive par
# defaut ; le parametre reste disponible pour experimenter a des seuils plus permissifs.
DEFAULT_MIN_GAP          = 0.0
DEFAULT_POLL_INTERVAL    = 30    # secondes entre chaque scan
DEFAULT_CLUSTER_INTERVAL = 500   # re-cluster tous les N fichiers ingérés
DEFAULT_CLUSTER_MINUTES  = 30    # ou toutes les N minutes si moins de fichiers


# ── DB helper ──────────────────────────────────────────────────────────────────

def get_db(host: str | None):
    """Connexion psycopg2 native via editmind_client (résolution PG_HOST/PG_PASS
    sans fallback en dur — élimine l'ancienne relecture manuelle de .env de ce
    script). cursor_factory=RealDictCursor posé sur la connexion pour que tous
    les `with conn.cursor() as cur:` existants continuent de retourner des
    lignes accessibles par nom de colonne, sans toucher au reste du fichier."""
    conn = get_connection(host=host)._conn
    conn.cursor_factory = RealDictCursor
    return conn


def write_results(content: str):
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    block = f"\n## ingest_diar — {ts}\n\n{content}\n"
    with open(RESULTS_MD, "a", encoding="utf-8") as f:
        f.write(block)


# ── Seed des fichiers déjà ingérés ─────────────────────────────────────────────

def load_already_ingested_stems(conn) -> set[str]:
    """
    Charge en mémoire les stems des fichiers déjà ingérés (identification_method='pyannote').
    Évite de re-scanner la DB à chaque poll.
    """
    with conn.cursor() as cur:
        cur.execute("""
            SELECT DISTINCT f.filename
            FROM speakers s
            JOIN files f ON f.id = s.file_id
            WHERE s.identification_method = 'pyannote'
        """)
        rows = cur.fetchall()
    # Stocker les stems sans extension pour matcher les .diar.json
    return {Path(r["filename"]).stem for r in rows}


# ── Lookup file_id ─────────────────────────────────────────────────────────────

_file_id_cache: dict[str, int | None] = {}

def resolve_file_id(conn, diar_rel_path: str) -> int | None:
    stem = Path(diar_rel_path).stem
    if stem in _file_id_cache:
        return _file_id_cache[stem]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM files WHERE rel_path LIKE %s LIMIT 1",
            (f"%/{stem}.%",)
        )
        row = cur.fetchone()
    result = row["id"] if row else None
    _file_id_cache[stem] = result
    return result


# ── Ingest d'un fichier ────────────────────────────────────────────────────────

def ingest_one(conn, diar_path: Path, dry_run: bool = False) -> dict:
    result = {"path": str(diar_path), "file_id": None, "n_speakers": 0,
              "skipped": False, "error": None}
    try:
        data = json.loads(diar_path.read_text())
    except Exception as e:
        result["error"] = f"JSON parse error: {e}"
        return result

    rel_path      = data.get("rel_path", "")
    n_speakers    = data.get("n_speakers", 0)
    duration_s    = data.get("duration_s", 0)
    embeddings    = data.get("embeddings", {})
    speakers_info = data.get("speakers", {})

    result["n_speakers"] = n_speakers

    file_id = resolve_file_id(conn, rel_path)
    if file_id is None:
        result["error"] = f"file_id introuvable: {Path(rel_path).stem}"
        return result
    result["file_id"] = file_id

    if dry_run:
        return result

    try:
        for spk_label, spk_info in speakers_info.items():
            emb     = embeddings.get(spk_label)
            total_s = spk_info.get("total_speech_s", 0)
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO speakers
                        (file_id, speaker_label, identification_method,
                         acoustic_embedding, embedding_model, total_speech_s, updated_at)
                    VALUES (%s, %s, 'pyannote', %s, 'wespeaker-voxceleb-resnet34-LM', %s, NOW())
                    ON CONFLICT (file_id, speaker_label) DO UPDATE
                        SET acoustic_embedding = EXCLUDED.acoustic_embedding,
                            total_speech_s = EXCLUDED.total_speech_s,
                            updated_at = NOW()
                """, (file_id, spk_label, emb, total_s))

        with conn.cursor() as cur:
            cur.execute("""
                INSERT INTO claims
                    (entity_type, entity_id, claim_type,
                     value_int, value_float, confidence, source_type, source_model, status)
                VALUES ('file', %s, 'speaker_count_pyannote', %s, %s,
                        0.9, 'model', 'pyannote/speaker-diarization-3.1', 'auto')
                ON CONFLICT DO NOTHING
            """, (file_id, n_speakers, duration_s))

        with conn.cursor() as cur:
            cur.execute(
                "UPDATE files SET audio_status = 'diarized' WHERE id = %s",
                (file_id,)
            )
        conn.commit()

    except Exception as e:
        conn.rollback()
        result["error"] = str(e)

    return result


# ── Scan et ingest batch ───────────────────────────────────────────────────────

def scan_and_ingest(
    conn,
    extract_root: Path,
    already_ingested_stems: set[str],
    dry_run: bool,
    verbose: bool = True,
) -> tuple[int, int, list[dict]]:
    """
    Scanne extract_root pour les .diar.json dont le stem n'est pas déjà ingéré.
    Retourne (n_ingested, n_errors, error_list).
    Met à jour already_ingested_stems in-place.
    """
    all_diar = list(extract_root.rglob("*.diar.json"))
    new_diar = [
        p for p in all_diar
        if p.stem not in already_ingested_stems
    ]

    if not new_diar:
        return 0, 0, []

    n_ingested = 0
    n_errors   = 0
    errors     = []

    for diar_path in new_diar:
        r = ingest_one(conn, diar_path, dry_run=dry_run)
        if r["error"]:
            n_errors += 1
            errors.append(r)
            if verbose:
                print(f"    ✗ {diar_path.name}: {r['error']}")
        else:
            n_ingested += 1
            already_ingested_stems.add(diar_path.stem)
            if verbose and n_ingested % 50 == 0:
                print(f"    … {n_ingested} nouveaux fichiers ingérés")

    return n_ingested, n_errors, errors


# ── Clustering ─────────────────────────────────────────────────────────────────

class _UnionFind:
    """Union-Find minimal pour l'agrégation transitive des paires réciproques (Phase B)."""

    def __init__(self, n):
        self.parent = list(range(n))
        self.rank = [0] * n

    def find(self, x):
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra == rb:
            return
        if self.rank[ra] < self.rank[rb]:
            ra, rb = rb, ra
        self.parent[rb] = ra
        if self.rank[ra] == self.rank[rb]:
            self.rank[ra] += 1


def _normalize_rows(mat: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms < 1e-8, 1.0, norms)
    return mat / norms


def run_clustering(conn, threshold: float, dry_run: bool, allow_orphans: bool = False,
                   min_gap: float = DEFAULT_MIN_GAP,
                   use_cluster_anchors: bool = False) -> dict:
    """Affectation vocale en DEUX PHASES, ancrée sur les regroupements fiables existants.

    Remplace l'ancien clustering hiérarchique global (scipy linkage + fcluster,
    seuil 25 % de distance cosinus) qui était bien trop strict.

    PHASE A — rattachement aux ancrages fiables :
      Ancrages = (a) le centroid de chaque cluster de statut 'validated',
      (b) le voice_centroid de chaque personne qui en possède un.
      Pour CHAQUE empreinte non assignée : distance cosinus à tous les ancrages,
      on garde le plus proche ; si <= seuil, on y rattache. On enregistre aussi
      la distance au DEUXIÈME meilleur ancrage (runner_up_dist).

    PHASE B — découverte entre empreintes restées non assignées :
      Ne regroupe que les paires MUTUELLEMENT plus proches voisines (A a B pour
      plus proche voisin ET l'inverse) avec distance <= seuil, agrégées
      transitivement (Union-Find) → nouveaux clusters 'pending'.

    Garde-fou INTOUCHABLES ABSOLUS (durcit l'ancien filtre P0-1 qui n'excluait
    que par statut de cluster) : ne sont JAMAIS re-affectés
      - un speaker déjà membre d'un cluster 'validated'/'incertain'/'rejected',
      - un speaker avec person_id IS NOT NULL,
      - un speaker avec human_confirmed_at IS NOT NULL.
    """
    t0 = time.perf_counter()
    print(f"  Fetch embeddings DB...")

    with conn.cursor() as cur:
        # Correctif P0-1 durci — INTOUCHABLES ABSOLUS : la requête source exclut
        # tout speaker (1) déjà membre d'un cluster non-pending
        # (validated/incertain/rejected/merged), (2) marqué bruit, (3) rattaché
        # à une personne (person_id IS NOT NULL), (4) confirmé humainement
        # (human_confirmed_at IS NOT NULL). Par construction aucune écriture
        # ci-dessous ne peut toucher ces speakers. Seul l'espace pending/nouveau
        # est re-affecté.
        cur.execute("""
            SELECT s.id, s.acoustic_embedding, s.total_speech_s, s.file_id
            FROM speakers s
            WHERE s.acoustic_embedding IS NOT NULL
              AND COALESCE(s.is_noise, FALSE) = FALSE
              AND s.person_id IS NULL
              AND s.human_confirmed_at IS NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM speaker_cluster_members scm
                  JOIN speaker_clusters sc ON sc.id = scm.cluster_id
                  WHERE scm.speaker_id = s.id
                    AND sc.status <> 'pending'
              )
            ORDER BY s.id
        """)
        speaker_rows = cur.fetchall()

        # Ancrages de la Phase A :
        #   (a) centroid des clusters 'validated'
        cur.execute("""
            SELECT id, person_id, centroid FROM speaker_clusters
            WHERE status = 'validated' AND centroid IS NOT NULL
        """)
        anchor_clusters = cur.fetchall()
        #   (b) voice_centroid des personnes qui en ont un
        cur.execute("""
            SELECT id, voice_centroid FROM persons
            WHERE voice_centroid IS NOT NULL
        """)
        anchor_persons = cur.fetchall()

    n = len(speaker_rows)
    print(f"  {n} speakers éligibles (hors validated/incertain/rejected, hors bruit, "
          f"hors person_id, hors human_confirmed)")

    if n == 0:
        print("  Aucun speaker éligible — rien à re-affecter")
        return {"n_speakers": 0, "n_clusters": 0, "phase_a_attached": 0, "phase_b_groups": 0}

    speaker_ids = [r["id"] for r in speaker_rows]
    file_ids    = [r["file_id"] for r in speaker_rows]
    speech_s    = np.array([r["total_speech_s"] or 0.0 for r in speaker_rows], dtype=np.float32)
    embeddings  = np.array(
        [_parse_vector(r["acoustic_embedding"]) for r in speaker_rows], dtype=np.float32
    )
    embeddings  = _normalize_rows(embeddings)

    # ── Construire la matrice d'ancrages (type + référence + vecteur normalisé) ──
    #   anch_type: 0 = cluster 'validated', 1 = personne (voice_centroid)
    anch_type = []
    anch_ref  = []
    anch_owner = []      # personne proprietaire de l ancrage — cle de la regle d ecart
    anch_vectors = []

    # Un ancrage sans personne connue recoit un proprietaire fictif unique et negatif :
    # il ne se confondra avec aucun autre, donc il compte bien comme un rival.
    orphan_owner = -1

    # Ancrages nommes : la voix de REFERENCE des personnes uniquement.
    #
    # Mesure du 2026-08-11 qui a impose ce choix : le centroide median d un cluster valide
    # ne ressemble qu a 60,9 % a la voix de reference de sa propre personne, et 1 784 des
    # 2 026 clusters valides n ont qu UN SEUL membre — leur centroide est donc une prise de
    # son isolee, pas une voix. Se rattacher a 75 % d un tel centroide veut dire ressembler
    # a cet enregistrement precis (meme micro, meme moment, meme fond sonore), pas a la
    # personne : trois voix rattachees a des clusters de Participant E a plus de 75 %
    # ressemblaient a 5, 6 et 7 % a sa vraie voix de reference.
    # La calibration des 75 % a ete mesuree contre les voix de reference des personnes, pas
    # contre des centroides de clusters : elle ne se transporte pas. On n ancre donc que sur
    # ce qui est calibre. --anchor-clusters permet de retablir l ancien comportement.
    seen_cluster_ids = set()
    for r in (anchor_clusters if use_cluster_anchors else []):
        cid = r["id"]
        if cid in seen_cluster_ids:
            continue
        seen_cluster_ids.add(cid)
        v = np.asarray(_parse_vector(r["centroid"]), dtype=np.float32).reshape(1, -1)
        anch_type.append(0)
        anch_ref.append(cid)
        if r["person_id"] is not None:
            anch_owner.append(int(r["person_id"]))
        else:
            anch_owner.append(orphan_owner)
            orphan_owner -= 1
        anch_vectors.append(v)

    seen_person_ids = set()
    for r in anchor_persons:
        pid = r["id"]
        if pid in seen_person_ids:
            continue
        seen_person_ids.add(pid)
        v = np.asarray(_parse_vector(r["voice_centroid"]), dtype=np.float32).reshape(1, -1)
        anch_type.append(1)
        anch_ref.append(pid)
        anch_owner.append(int(pid))
        anch_vectors.append(v)

    anch_type  = np.array(anch_type, dtype=np.int8)
    anch_ref   = np.array(anch_ref, dtype=np.int64)
    anch_owner = np.array(anch_owner, dtype=np.int64)
    anch_vecs  = _normalize_rows(np.vstack(anch_vectors)) if anch_vectors else np.empty((0, embeddings.shape[1]))

    n_a = anch_vecs.shape[0]
    print(f"  Ancrages Phase A : {n_a} "
          f"({len(anchor_clusters) if use_cluster_anchors else 0} clusters validated, "
          f"{len(anchor_persons)} voix de reference de personnes)")
    if n_a == 0:
        print("  Aucun ancrage fiable — Phase A vide, on passe directement en Phase B")

    # ── PHASE A : distance de chaque empreinte à TOUS les ancrages ──
    t1 = time.perf_counter()
    if n_a > 0:
        sims_all = embeddings @ anch_vecs.T          # (n, n_a) similarités cosinus
        # distance cosinus = 1 - similitude (vecteurs unitaires)
        d2_all = 1.0 - sims_all
        best_idx = np.argmin(d2_all, axis=1)          # index du meilleur ancrage
        best_dist = d2_all[np.arange(n), best_idx]
        # Distance au DEUXIÈME meilleur ancrage
        # Distance au meilleur ancrage d une AUTRE PERSONNE. Ce n est volontairement
        # pas le deuxieme meilleur ancrage tout court : une personne possede souvent
        # des dizaines de clusters, et son propre deuxieme cluster serait toujours
        # tout proche — l ecart serait minuscule meme quand la decision est evidente.
        # Le seul rival qui compte est celui qui porterait un AUTRE nom.
        owner_of_best = anch_owner[best_idx]
        same_owner = anch_owner[None, :] == owner_of_best[:, None]
        d2_other = np.where(same_owner, np.inf, d2_all)
        runner_up = d2_other.min(axis=1)
        runner_up[~np.isfinite(runner_up)] = np.nan
    else:
        best_idx = np.full(n, -1, dtype=np.int64)
        best_dist = np.full(n, np.inf, dtype=np.float64)
        runner_up = np.full(n, np.nan, dtype=np.float64)

    # memberships data : on prépare 3 catégories qui seront écrites en une passe
    #   A_cluster : speakers rattachés à un cluster 'validated' existant
    #   A_person  : speakers rattachés au voice_centroid d'une personne
    #   B_group   : groupes découverts en Phase B
    A_cluster = {}   # cluster_id validated -> liste de (global_idx, similarity, runner_up)
    A_person  = {}   # person_id -> liste de (global_idx, similarity, runner_up)

    # Regle d ecart : on ne rattache que si le meilleur ancrage devance nettement
    # le meilleur ancrage d une autre personne. Mesure du 2026-08-09 sur les 2670
    # voix identifiees : la distance seule plafonne a 90 % de justesse quel que soit
    # le seuil, et laisse passer 63 % des voix appartenant a quelqu un sans voix de
    # reference. Avec un ecart minimum de 0.15 cette fuite tombe a 0.41 %.
    # Un ecart indisponible (aucun rival, cas d un seul ancrage) vaut +inf : on
    # accepte, il n y a aucune ambiguite possible.
    gap = np.where(np.isnan(runner_up), np.inf, runner_up - best_dist)
    phase_a_mask = (best_dist <= threshold) & (gap >= min_gap)
    n_rejetes_ecart = int(((best_dist <= threshold) & (gap < min_gap)).sum())
    print(f"  Regle : ressemblance minimale {100.0 * (1.0 - threshold):.0f} % "
          f"(distance {threshold:.3f})" + (f", ecart minimum {min_gap}" if min_gap > 0 else ""))
    for i in range(n):
        if not phase_a_mask[i]:
            continue
        ai = int(best_idx[i])
        sim = float(sims_all[i, ai]) if n_a > 0 else 0.0
        ru  = float(runner_up[i]) if np.isfinite(runner_up[i]) else None
        if anch_type[ai] == 0:
            A_cluster.setdefault(int(anch_ref[ai]), []).append((i, sim, ru))
        else:
            A_person.setdefault(int(anch_ref[ai]), []).append((i, sim, ru))

    n_a_attached = int(phase_a_mask.sum())

    # ── PHASE B : paires mutuellement plus proches voisines parmi le reste ──
    remaining = np.where(~phase_a_mask)[0]
    B_groups = []  # liste de listes de global_idx
    if len(remaining) >= 2:
        rem_emb = embeddings[remaining]
        n_rem = len(remaining)
        # pdist vectorisé par blocs pour éviter un O(n²) mémoire complet
        d_all = np.zeros((n_rem, n_rem), dtype=np.float64)
        CHUNK = 4000
        for s in range(0, n_rem, CHUNK):
            # distance cosinus = 1 - sim, et on force la diagonale à l'infini
            block = 1.0 - (rem_emb[s:s+CHUNK] @ rem_emb.T)
            block[np.arange(block.shape[0]), s + np.arange(block.shape[0])] = np.inf
            d_all[s:s+CHUNK] = block
        nn_idx   = np.argmin(d_all, axis=1)            # plus proche voisin (indice local)
        nn_dist  = d_all[np.arange(n_rem), nn_idx]     # distance au plus proche voisin
        # mutualité : A a B pour plus proche voisin ET B a A
        mutual = (nn_dist <= threshold) & (nn_idx[nn_idx] == np.arange(n_rem))

        # agrégation transitive des paires réciproques — NE relie jamais un point
        # à un voisin qui n'est réciproque qu'avec un autre point.
        uf = _UnionFind(n_rem)
        for i in range(n_rem):
            if mutual[i]:
                uf.union(i, int(nn_idx[i]))
        roots = {}
        for i in range(n_rem):
            r = uf.find(i)
            roots.setdefault(r, []).append(i)
        for r, members in roots.items():
            if len(members) >= 2:
                B_groups.append([int(remaining[m]) for m in members])

    n_b_groups = len(B_groups)
    print(f"  Ecart minimum exige : {min_gap} → {n_rejetes_ecart} rattachements refusés "
          f"(assez proches mais trop ambigus)")
    print(f"  Phase A : {n_a_attached} rattachés aux ancrages "
          f"({sum(len(v) for v in A_cluster.values())} → clusters validated, "
          f"{sum(len(v) for v in A_person.values())} → personnes) "
          f"en {time.perf_counter()-t1:.1f}s")
    print(f"  Phase B : {n_b_groups} nouveaux groupes pending "
          f"({sum(len(g) for g in B_groups)} speakers)")

    n_clusters_total = len(A_cluster) + len(A_person) + n_b_groups  # clusters nouveaux/objets créés
    if dry_run:
        # Simulation en mémoire : prédire la distribution n_files via file_id
        pred = []
        # clusters validated enrichis (A_cluster) — on regroupe par file
        for cid, members in A_cluster.items():
            files = {file_ids[i] for i, _, _ in members}
            pred.append(("A_cluster+validated", cid, len(members), len(files)))
        for pid, members in A_person.items():
            files = {file_ids[i] for i, _, _ in members}
            pred.append(("A_person", pid, len(members), len(files)))
        for g in B_groups:
            files = {file_ids[i] for i in g}
            pred.append(("B_pending", None, len(g), len(files)))
        sizes = sorted([p[2] for p in pred], reverse=True)
        files = sorted([p[3] for p in pred], reverse=True)
        print(f"  [DRY-RUN] top 10 tailles (speakers) : {sizes[:10]}")
        print(f"  [DRY-RUN] top 10 n_files          : {files[:10]}")
        mono = sum(1 for p in pred if p[3] <= 1)
        print(f"  [DRY-RUN] clusters mono-rush (n_files<=1) : {mono}/{len(pred)} ({100.0*mono/len(pred):.1f}%)" if pred else "  [DRY-RUN] aucun cluster prédit")
        return {"n_speakers": n, "n_clusters": n_clusters_total,
                "phase_a_attached": n_a_attached, "phase_b_groups": n_b_groups}

    # ── Écriture : une seule transaction, un seul commit, rollback sur exception ──
    orphans = 0
    try:
        with conn.cursor() as cur:
            cur.execute("""
                DELETE FROM speaker_cluster_members
                WHERE cluster_id IN (SELECT id FROM speaker_clusters WHERE status = 'pending')
            """)
            cur.execute("DELETE FROM speaker_clusters WHERE status = 'pending'")

        members_data = []   # (speaker_id, cluster_id, similarity, is_representative, runner_up)

        # 1) Rattachements Phase A vers des clusters 'validated' EXISTANTS
        for cid, members in A_cluster.items():
            best_sim = max((sim for _, sim, _ in members), default=-1.0)
            for i, sim, ru in members:
                members_data.append((
                    speaker_ids[i], cid, sim, sim == best_sim, ru,
                ))

        # 2) Rattachements Phase A vers des personnes → un cluster pending par personne
        with conn.cursor() as cur:
            for pid, members in A_person.items():
                idxs = [i for i, _, _ in members]
                c_embs = embeddings[idxs]
                c_speech = speech_s[idxs]
                weights = c_speech + 1.0
                centroid = np.average(c_embs, axis=0, weights=weights)
                centroid = _normalize_rows(centroid.reshape(1, -1))[0]
                sims = c_embs @ centroid
                best_local = int(np.argmax(sims))
                cur.execute("""
                    INSERT INTO speaker_clusters
                        (person_id, centroid, n_speakers, n_files, total_speech_s,
                         avg_intra_similarity, status)
                    VALUES (%s, %s, %s, 0, %s, %s, 'pending') RETURNING id
                """, (pid, centroid.tolist(), len(members),
                      float(c_speech.sum()), float(np.mean(sims))))
                cid = cur.fetchone()["id"]
                for local_i, (i, _, ru) in enumerate(members):
                    members_data.append((
                        speaker_ids[i], cid, float(sims[local_i]),
                        local_i == best_local, ru,
                    ))

        # 3) Groupes découverts en Phase B → nouveaux clusters pending
        with conn.cursor() as cur:
            for members in B_groups:
                idxs = list(members)
                c_embs = embeddings[idxs]
                c_speech = speech_s[idxs]
                weights = c_speech + 1.0
                centroid = np.average(c_embs, axis=0, weights=weights)
                centroid = _normalize_rows(centroid.reshape(1, -1))[0]
                sims = c_embs @ centroid
                best_local = int(np.argmax(sims))
                cur.execute("""
                    INSERT INTO speaker_clusters
                        (centroid, n_speakers, n_files, total_speech_s, avg_intra_similarity, status)
                    VALUES (%s, %s, 0, %s, %s, 'pending') RETURNING id
                """, (centroid.tolist(), len(members),
                      float(c_speech.sum()), float(np.mean(sims))))
                cid = cur.fetchone()["id"]
                for local_i, i in enumerate(idxs):
                    # Phase B : runner_up_dist = NULL (pas d'ancrage en Phase A)
                    members_data.append((
                        speaker_ids[i], cid, float(sims[local_i]),
                        local_i == best_local, None,
                    ))

        with conn.cursor() as cur:
            execute_values(cur, """
                INSERT INTO speaker_cluster_members
                    (speaker_id, cluster_id, similarity_to_centroid, is_representative, runner_up_dist)
                VALUES %s
                ON CONFLICT (speaker_id) DO UPDATE SET
                    cluster_id             = EXCLUDED.cluster_id,
                    similarity_to_centroid = EXCLUDED.similarity_to_centroid,
                    is_representative      = EXCLUDED.is_representative,
                    runner_up_dist         = EXCLUDED.runner_up_dist,
                    assigned_at            = NOW()
            """, members_data)
            # n_files recalculé sur l'ensemble des clusters concernés par cette passé
            cur.execute("""
                UPDATE speaker_clusters sc SET n_files = sub.n_files
                FROM (
                    SELECT scm.cluster_id, COUNT(DISTINCT s.file_id) AS n_files
                    FROM speaker_cluster_members scm
                    JOIN speakers s ON s.id = scm.speaker_id
                    GROUP BY scm.cluster_id
                ) sub
                WHERE sc.id = sub.cluster_id
            """)

        # 4) Recalcul des métadonnées des clusters 'validated' enrichis en Phase A.
        #    Ces clusters existent déjà (on n'y insère que de nouveaux membres) : leurs
        #    colonnes n_speakers, total_speech_s, centroid, avg_intra_similarity étaient
        #    restées figées sur l'ancienne composition. On les recalcule sur l'ensemble
        #    COMPLET des membres actuels (anciens + nouveaux), avec le même principe que
        #    pour les nouveaux clusters (A_person / B_groups) : centroid = moyenne pondérée
        #    par total_speech_s+1.0 des embeddings normalisés, avg_intra_similarity = cosinus
        #    moyen des membres à ce centroid. On ne touche NI à person_id NI au status
        #    (ils restent 'validated', c'est voulu et hors périmètre de ce lot).
        for cid in A_cluster.keys():
            with conn.cursor() as cur:
                cur.execute("""
                    SELECT s.acoustic_embedding, s.total_speech_s
                    FROM speaker_cluster_members scm
                    JOIN speakers s ON s.id = scm.speaker_id
                    WHERE scm.cluster_id = %s
                """, (cid,))
                mrows = cur.fetchall()
            if not mrows:
                continue
            c_embs   = np.array([_parse_vector(r["acoustic_embedding"]) for r in mrows], dtype=np.float32)
            c_speech = np.array([r["total_speech_s"] or 0.0 for r in mrows], dtype=np.float32)
            weights  = c_speech + 1.0
            centroid = np.average(c_embs, axis=0, weights=weights)
            centroid = _normalize_rows(centroid.reshape(1, -1))[0]
            sims     = c_embs @ centroid
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE speaker_clusters SET
                        n_speakers         = %s,
                        total_speech_s     = %s,
                        centroid           = %s,
                        avg_intra_similarity = %s,
                        updated_at         = NOW()
                    WHERE id = %s
                """, (len(mrows), float(c_speech.sum()), centroid.tolist(),
                      float(np.mean(sims)), cid))

        # Correctif P0-1 (garde-fou) : par construction, l'exclusion de la requête
        # source empêche tout écriture sur un cluster validated. On vérifie quand
        # même après coup — échec bruyant plutôt que corruption silencieuse. Les
        # ghost clusters PRÉ-existants feront échouer ce garde-fou tant qu'ils
        # n'ont pas été requalifiés (cf. docs/audits/corrections_proposees_20260711.md)
        # — --allow-orphans permet de ne pas bloquer --watch le temps de cette requalification.
        with conn.cursor() as cur:
            cur.execute("""
                SELECT COUNT(*) AS n FROM speaker_clusters sc
                WHERE sc.status = 'validated'
                  AND NOT EXISTS (SELECT 1 FROM speaker_cluster_members scm
                                  WHERE scm.cluster_id = sc.id)
            """)
            orphans = cur.fetchone()["n"]
        if orphans and not allow_orphans:
            raise RuntimeError(
                f"INVARIANT VIOLÉ : {orphans} clusters 'validated' sans membres après re-clustering. "
                f"Probablement des ghost clusters pré-existants (avant correctif P0-1) : "
                f"requalifiez-les (cf. corrections_proposees_20260711.md) ou relancez avec "
                f"--allow-orphans le temps de la transition."
            )

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    print(f"  ✓ {n_clusters_total} affectations ({time.perf_counter()-t0:.1f}s total)")
    return {"n_speakers": n, "n_clusters": n_clusters_total,
            "phase_a_attached": n_a_attached, "phase_b_groups": n_b_groups,
            "orphan_validated_clusters": orphans}


# ── Mode WATCH (démon temps réel) ─────────────────────────────────────────────

def run_watch(
    conn,
    extract_root: Path,
    threshold: float,
    min_gap: float,
    use_cluster_anchors: bool,
    poll_interval: int,
    cluster_interval: int,
    cluster_minutes: int,
    dry_run: bool,
    allow_orphans: bool = False,
):
    """
    Boucle infinie :
    - Toutes les `poll_interval` secondes : scan des nouveaux .diar.json → ingest
    - Toutes les `cluster_interval` fichiers ingérés OU `cluster_minutes` minutes : re-clustering
    - Arrêt propre si fichier STOP_INGEST dans CONTROL_DIR ou Ctrl+C
    - Reclustering forcé si fichier FORCE_CLUSTER dans CONTROL_DIR
    """
    ts_start = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n{'='*60}")
    print(f"  WATCH MODE — {ts_start}")
    print(f"  Poll: {poll_interval}s | Cluster tous les {cluster_interval} fichiers ou {cluster_minutes}min")
    print(f"  Arrêt: touch {CONTROL_DIR}/STOP_INGEST")
    print(f"  Force cluster: touch {CONTROL_DIR}/FORCE_CLUSTER")
    print(f"{'='*60}\n")

    # Seed : charger les stems déjà ingérés pour ne pas retraiter
    print("Chargement des fichiers déjà ingérés...")
    already_ingested = load_already_ingested_stems(conn)
    print(f"  {len(already_ingested)} fichiers déjà en base\n")

    total_ingested_session = 0
    ingested_since_cluster = 0
    last_cluster_time      = time.time()
    cycle                  = 0
    error_log              = []

    stop_file   = CONTROL_DIR / "STOP_INGEST"
    force_file  = CONTROL_DIR / "FORCE_CLUSTER"

    try:
        while True:
            cycle += 1
            t_cycle = time.time()

            # ── Arrêt propre ───────────────────────────────────────────────
            if stop_file.exists():
                print(f"\n[cycle {cycle}] STOP_INGEST détecté → arrêt propre")
                stop_file.unlink(missing_ok=True)
                break

            # ── Scan + ingest ──────────────────────────────────────────────
            n_new, n_err, errs = scan_and_ingest(
                conn, extract_root, already_ingested,
                dry_run=dry_run, verbose=(cycle <= 3),
            )
            total_ingested_session += n_new
            ingested_since_cluster += n_new
            error_log.extend(errs)

            now_str = datetime.now().strftime("%H:%M:%S")
            if n_new > 0:
                print(
                    f"[{now_str}] cycle {cycle} : +{n_new} ingérés "
                    f"(total session: {total_ingested_session}, "
                    f"déjà en base: {len(already_ingested)}"
                    + (f", {n_err} erreurs" if n_err else "")
                    + ")"
                )
            else:
                # Affichage compact si rien de nouveau
                n_on_disk = sum(1 for _ in extract_root.rglob("*.diar.json"))
                print(
                    f"[{now_str}] cycle {cycle} : "
                    f"{n_on_disk} .diar.json sur disque | "
                    f"{len(already_ingested)} en base | "
                    f"prochains .diar.json attendus…",
                    end="\r"
                )

            # ── Décision clustering ────────────────────────────────────────
            time_since_cluster = (time.time() - last_cluster_time) / 60
            force_cluster = force_file.exists()

            should_cluster = (
                force_cluster
                or (ingested_since_cluster >= cluster_interval)
                or (time_since_cluster >= cluster_minutes and ingested_since_cluster > 0)
            )

            if should_cluster:
                if force_cluster:
                    print(f"\n[{now_str}] FORCE_CLUSTER détecté → clustering immédiat")
                    force_file.unlink(missing_ok=True)
                else:
                    print(f"\n[{now_str}] Déclenchement clustering "
                          f"({ingested_since_cluster} fichiers / {time_since_cluster:.0f}min)")

                cs = run_clustering(conn, threshold=threshold, dry_run=dry_run,
                                    allow_orphans=allow_orphans, min_gap=min_gap,
                                    use_cluster_anchors=use_cluster_anchors)
                ingested_since_cluster = 0
                last_cluster_time = time.time()

                summary = (
                    f"**Watch** cycle {cycle} : +{n_new} ingérés, "
                    f"→ {cs['n_clusters']} clusters sur {cs['n_speakers']} speakers"
                )
                if not dry_run:
                    write_results(summary)
                print(f"  → {cs['n_clusters']} clusters\n")

            # ── Attendre avant prochain cycle ─────────────────────────────
            elapsed = time.time() - t_cycle
            sleep_s = max(0, poll_interval - elapsed)
            if sleep_s > 0:
                time.sleep(sleep_s)

    except KeyboardInterrupt:
        print(f"\n\nCtrl+C reçu — arrêt.")

    # Résumé final
    print(f"\n{'='*60}")
    print(f"Session terminée : {total_ingested_session} fichiers ingérés")
    if error_log:
        print(f"  {len(error_log)} erreurs (voir batch_errors.json)")
        err_path = CONTROL_DIR / "batch_errors.json"
        err_path.write_text(json.dumps(error_log, indent=2, ensure_ascii=False))

    if not dry_run and total_ingested_session > 0:
        summary = (
            f"**Session watch terminée** : {total_ingested_session} fichiers ingérés, "
            f"{len(error_log)} erreurs"
        )
        write_results(summary)


# ── Mode one-shot ─────────────────────────────────────────────────────────────

def run_oneshot(conn, extract_root: Path, do_cluster: bool, threshold: float, dry_run: bool,
                min_gap: float = DEFAULT_MIN_GAP,
                use_cluster_anchors: bool = False,
                 allow_orphans: bool = False):
    stats  = {"total": 0, "ingested": 0, "skipped": 0, "errors": 0}
    errors = []

    if not extract_root.exists():
        print(f"ERREUR : EXTRACT_ROOT introuvable : {extract_root}")
        sys.exit(1)

    already = load_already_ingested_stems(conn)
    all_diar = list(extract_root.rglob("*.diar.json"))
    stats["total"]   = len(all_diar)
    stats["skipped"] = len(already)
    print(f"  {stats['total']} .diar.json | {stats['skipped']} déjà en base")

    n_ing, n_err, errs = scan_and_ingest(
        conn, extract_root, already, dry_run=dry_run, verbose=True
    )
    stats["ingested"] = n_ing
    stats["errors"]   = n_err
    errors.extend(errs)

    print(f"\nIngest : {n_ing} ingérés, {stats['skipped']} skipped, {n_err} erreurs")

    cs = {"n_speakers": 0, "n_clusters": 0}
    if do_cluster:
        print("\nClustering...")
        cs = run_clustering(conn, threshold=threshold, dry_run=dry_run,
                                    allow_orphans=allow_orphans, min_gap=min_gap,
                                    use_cluster_anchors=use_cluster_anchors)

    summary_parts = [
        f"**Ingest** : {n_ing} ingérés, {stats['skipped']} skipped, {n_err} erreurs / {stats['total']} total",
    ]
    if do_cluster:
        summary_parts.append(
            f"**Clustering** : {cs['n_speakers']} speakers → {cs['n_clusters']} clusters "
            f"(threshold={threshold})"
        )
    summary_parts.append(f"\nDurée totale : {time.perf_counter():.1f}s")

    if not dry_run:
        write_results("\n".join(summary_parts))

    print("\n".join(summary_parts))


# ── Main ───────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="Ingest .diar.json → DB + clustering")
    parser.add_argument("--watch",            action="store_true",
                        help="Démon temps réel : poll + ingest + cluster en continu")
    parser.add_argument("--cluster",          action="store_true",
                        help="One-shot ingest + cluster")
    parser.add_argument("--cluster-only",     action="store_true",
                        help="Clustering seul (pas d'ingest)")
    parser.add_argument("--threshold",        type=float, default=DEFAULT_THRESHOLD)
    parser.add_argument("--anchor-clusters", action="store_true",
                        help="ancrer aussi sur les centroides des clusters valides "
                             "(ancien comportement, non calibre — voir le commentaire du code)")
    parser.add_argument("--min-gap",          type=float, default=DEFAULT_MIN_GAP,
                        help="ecart minimum avec le meilleur ancrage d une autre personne "
                             f"(defaut {DEFAULT_MIN_GAP} ; 0 = ancien comportement)")
    parser.add_argument("--poll-interval",    type=int, default=DEFAULT_POLL_INTERVAL,
                        help=f"Secondes entre chaque scan (watch, défaut: {DEFAULT_POLL_INTERVAL})")
    parser.add_argument("--cluster-interval", type=int, default=DEFAULT_CLUSTER_INTERVAL,
                        help=f"Re-cluster tous les N fichiers ingérés (défaut: {DEFAULT_CLUSTER_INTERVAL})")
    parser.add_argument("--cluster-minutes",  type=int, default=DEFAULT_CLUSTER_MINUTES,
                        help=f"Re-cluster toutes les N minutes si nouveaux fichiers (défaut: {DEFAULT_CLUSTER_MINUTES})")
    parser.add_argument("--dry-run",          action="store_true")
    parser.add_argument("--allow-orphans",    action="store_true",
                        help="Ne pas bloquer sur le garde-fou P0-1 si des clusters 'validated' sans "
                             "membre existent déjà (ghost clusters pré-correctif, le temps de leur "
                             "requalification — cf. docs de correction C1)")
    parser.add_argument("--host", default=None,
                        help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
    args = parser.parse_args()

    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"\n=== ingest_diar.py — {ts} ===")
    if args.dry_run:
        print("  *** DRY RUN — aucune écriture en base ***")

    conn = get_db(args.host)

    if args.watch:
        run_watch(
            conn, EXTRACT_ROOT,
            threshold=args.threshold,
            min_gap=args.min_gap,
            use_cluster_anchors=args.anchor_clusters,
            poll_interval=args.poll_interval,
            cluster_interval=args.cluster_interval,
            cluster_minutes=args.cluster_minutes,
            dry_run=args.dry_run,
            allow_orphans=args.allow_orphans,
        )

    elif args.cluster_only:
        print("\nClustering seul...")
        cs = run_clustering(conn, threshold=args.threshold, dry_run=args.dry_run,
                            min_gap=args.min_gap,
                            use_cluster_anchors=args.anchor_clusters,
                             allow_orphans=args.allow_orphans)
        print(f"→ {cs['n_clusters']} clusters sur {cs['n_speakers']} speakers")

    else:
        run_oneshot(
            conn, EXTRACT_ROOT,
            do_cluster=args.cluster,
            threshold=args.threshold,
            min_gap=args.min_gap,
            use_cluster_anchors=args.anchor_clusters,
            dry_run=args.dry_run,
            allow_orphans=args.allow_orphans,
        )

    conn.close()
    print("\nDone.\n")


if __name__ == "__main__":
    main()
