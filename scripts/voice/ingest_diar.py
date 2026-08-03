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

DEFAULT_THRESHOLD        = 0.25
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

def run_clustering(conn, threshold: float, dry_run: bool, allow_orphans: bool = False) -> dict:
    from scipy.cluster.hierarchy import linkage, fcluster
    from scipy.spatial.distance import pdist

    t0 = time.perf_counter()
    print(f"  Fetch embeddings DB...")

    with conn.cursor() as cur:
        # Correctif P0-1 : exclut du reclustering (1) les speakers déjà membres
        # d'un cluster non-pending (validated / incertain / rejected / merged)
        # et (2) les speakers marqués bruit. Seul l'espace pending/nouveau est
        # reclusterisé — un cluster validé ne peut plus, par construction,
        # perdre ses membres lors d'une passe suivante.
        cur.execute("""
            SELECT s.id, s.acoustic_embedding, s.total_speech_s
            FROM speakers s
            WHERE s.acoustic_embedding IS NOT NULL
              AND COALESCE(s.is_noise, FALSE) = FALSE
              AND NOT EXISTS (
                  SELECT 1
                  FROM speaker_cluster_members scm
                  JOIN speaker_clusters sc ON sc.id = scm.cluster_id
                  WHERE scm.speaker_id = s.id
                    AND sc.status <> 'pending'
              )
            ORDER BY s.id
        """)
        rows = cur.fetchall()

    n = len(rows)
    print(f"  {n} speakers avec embedding (hors clusters validés/incertains, hors bruit)")

    if n < 2:
        print("  Pas assez de speakers (< 2) — clustering ignoré")
        return {"n_speakers": n, "n_clusters": 0}

    speaker_ids = [r["id"] for r in rows]
    embeddings  = np.array([_parse_vector(r["acoustic_embedding"]) for r in rows], dtype=np.float32)
    speech_s    = np.array([r["total_speech_s"] or 0.0 for r in rows], dtype=np.float32)

    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    norms = np.where(norms < 1e-8, 1.0, norms)
    embeddings = embeddings / norms

    t1 = time.perf_counter()
    dists = pdist(embeddings, metric="cosine")
    Z     = linkage(dists, method="average")
    labels = fcluster(Z, t=threshold, criterion="distance")
    print(f"  Clustering: {len(np.unique(labels))} clusters en {time.perf_counter()-t1:.1f}s")

    unique_clusters = np.unique(labels)
    n_clusters = len(unique_clusters)

    if dry_run:
        sizes = sorted([int(np.sum(labels == c)) for c in unique_clusters], reverse=True)
        print(f"  [DRY-RUN] top 10 tailles : {sizes[:10]}")
        return {"n_speakers": n, "n_clusters": n_clusters}

    # Correctif P0-1 : les 3 étapes d'écriture (delete pending, insert clusters,
    # insert memberships + n_files) et le garde-fou final sont regroupés dans une
    # seule transaction (un seul commit en sortie normale, rollback sur exception).
    # Avant : 3 commits intermédiaires pouvaient laisser speaker_cluster_members
    # partiellement vide si le process crashait entre deux étapes.
    orphans = 0
    try:
        with conn.cursor() as cur:
            cur.execute("""
                DELETE FROM speaker_cluster_members
                WHERE cluster_id IN (SELECT id FROM speaker_clusters WHERE status = 'pending')
            """)
            cur.execute("DELETE FROM speaker_clusters WHERE status = 'pending'")

        cluster_id_map = {}
        with conn.cursor() as cur:
            for cluster_label in unique_clusters:
                mask     = labels == cluster_label
                c_embs   = embeddings[mask]
                c_speech = speech_s[mask]
                weights  = c_speech + 1.0
                centroid = np.average(c_embs, axis=0, weights=weights)
                norm     = np.linalg.norm(centroid)
                if norm > 1e-8:
                    centroid = centroid / norm
                sims    = c_embs @ centroid
                avg_sim = float(np.mean(sims))
                cur.execute("""
                    INSERT INTO speaker_clusters
                        (centroid, n_speakers, n_files, total_speech_s, avg_intra_similarity, status)
                    VALUES (%s, %s, 0, %s, %s, 'pending') RETURNING id
                """, (centroid.tolist(), int(mask.sum()), float(c_speech.sum()), avg_sim))
                cluster_id_map[int(cluster_label)] = cur.fetchone()["id"]

        members_data = []
        for cluster_label in unique_clusters:
            mask     = labels == cluster_label
            idxs     = [i for i, m in enumerate(mask) if m]
            c_embs   = embeddings[mask]
            c_db_id  = cluster_id_map[int(cluster_label)]
            weights  = speech_s[mask] + 1.0
            centroid = np.average(c_embs, axis=0, weights=weights)
            norm     = np.linalg.norm(centroid)
            if norm > 1e-8:
                centroid = centroid / norm
            sims      = c_embs @ centroid
            best_local = int(np.argmax(sims))
            for local_i, global_i in enumerate(idxs):
                members_data.append((
                    speaker_ids[global_i], c_db_id,
                    float(sims[local_i]), local_i == best_local,
                ))

        with conn.cursor() as cur:
            execute_values(cur, """
                INSERT INTO speaker_cluster_members
                    (speaker_id, cluster_id, similarity_to_centroid, is_representative)
                VALUES %s
                ON CONFLICT (speaker_id) DO UPDATE SET
                    cluster_id             = EXCLUDED.cluster_id,
                    similarity_to_centroid = EXCLUDED.similarity_to_centroid,
                    is_representative      = EXCLUDED.is_representative,
                    assigned_at            = NOW()
            """, members_data)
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

        # Correctif P0-1 (garde-fou) : par construction, l'exclusion de la requête
        # source empêche désormais l'upsert de vider un cluster validated. On
        # vérifie quand même après coup — échec bruyant plutôt que corruption
        # silencieuse. Les ghost clusters PRÉ-existant à ce correctif feront
        # échouer ce garde-fou tant qu'ils n'ont pas été requalifiés (cf.
        # docs/audits/corrections_proposees_20260711.md, section "Requalification
        # des ghost clusters existants") — --allow-orphans permet de ne pas
        # bloquer --watch le temps de cette requalification.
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

    print(f"  ✓ {n_clusters} clusters insérés ({time.perf_counter()-t0:.1f}s total)")
    return {"n_speakers": n, "n_clusters": n_clusters, "orphan_validated_clusters": orphans}


# ── Mode WATCH (démon temps réel) ─────────────────────────────────────────────

def run_watch(
    conn,
    extract_root: Path,
    threshold: float,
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

                cs = run_clustering(conn, threshold=threshold, dry_run=dry_run, allow_orphans=allow_orphans)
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
        cs = run_clustering(conn, threshold=threshold, dry_run=dry_run, allow_orphans=allow_orphans)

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
            poll_interval=args.poll_interval,
            cluster_interval=args.cluster_interval,
            cluster_minutes=args.cluster_minutes,
            dry_run=args.dry_run,
            allow_orphans=args.allow_orphans,
        )

    elif args.cluster_only:
        print("\nClustering seul...")
        cs = run_clustering(conn, threshold=args.threshold, dry_run=args.dry_run,
                             allow_orphans=args.allow_orphans)
        print(f"→ {cs['n_clusters']} clusters sur {cs['n_speakers']} speakers")

    else:
        run_oneshot(
            conn, EXTRACT_ROOT,
            do_cluster=args.cluster,
            threshold=args.threshold,
            dry_run=args.dry_run,
            allow_orphans=args.allow_orphans,
        )

    conn.close()
    print("\nDone.\n")


if __name__ == "__main__":
    main()
