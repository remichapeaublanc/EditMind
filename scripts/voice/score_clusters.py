#!/usr/bin/env python3
"""
score_clusters.py — Calcule la similarité cosinus entre chaque cluster pending
et les centroides des personnes validées.

Ne fait AUCUNE attribution automatique. Écrit uniquement :
  - best_match_person_id : personne la plus proche parmi les validées
  - best_match_score     : similarité cosinus (0→1, 1=identique)

Usage :
    python3 scripts/voice/score_clusters.py
    python3 scripts/voice/score_clusters.py --host 192.168.1.100
"""

import argparse
import numpy as np
import psycopg2.extras

from editmind_client import get_db

parser = argparse.ArgumentParser()
parser.add_argument("--host", default=None,
                    help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
args = parser.parse_args()

with get_db(host=args.host) as conn:
    # execute_batch (psycopg2.extras) a besoin d'un curseur psycopg2 natif — non
    # exposé par le wrapper editmind_client (RealDictCursor via conn.execute()).
    cur = conn._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    # ─── 1. Centroides-personnes ──────────────────────────────────────────────────
    print("Chargement des centroides personnes validées...")

    cur.execute("""
        SELECT p.id, p.name,
               (SELECT COUNT(*) FROM speaker_clusters sc
                WHERE sc.person_id = p.id AND sc.status = 'validated') AS n_clusters,
               p.voice_centroid::text AS person_centroid
        FROM persons p
        WHERE p.voice_centroid IS NOT NULL
        ORDER BY n_clusters DESC
    """)

    persons = cur.fetchall()
    print(f"  → {len(persons)} personnes avec centroide\n")

    person_ids, person_names, person_centroids = [], [], []
    for row in persons:
        vec = np.array([float(x) for x in row['person_centroid'].strip('[]').split(',')], dtype=np.float32)
        norm = np.linalg.norm(vec)
        if norm > 0:
            vec = vec / norm
        person_ids.append(row['id'])
        person_names.append(row['name'])
        person_centroids.append(vec)
        print(f"  {row['name']:<35} {row['n_clusters']:>2} clusters validés")

    person_centroids = np.stack(person_centroids)  # (N_persons, 256)
    print(f"\n  Matrice centroides : {person_centroids.shape}")

    # ─── 2. Clusters pending ──────────────────────────────────────────────────────
    print("\nChargement des clusters pending...")
    cur.execute("""
        SELECT id, centroid::text
        FROM speaker_clusters
        WHERE status = 'pending' AND centroid IS NOT NULL
    """)
    clusters = cur.fetchall()
    print(f"  → {len(clusters)} clusters à scorer\n")

    # ─── 3. Calcul ────────────────────────────────────────────────────────────────
    updates = []
    score_dist = {s: 0 for s in [">0.95", ">0.90", ">0.85", ">0.80", ">0.75", "<=0.75"]}

    print("Calcul des similarités...")
    for i, row in enumerate(clusters):
        vec = np.array([float(x) for x in row['centroid'].strip('[]').split(',')], dtype=np.float32)
        norm = np.linalg.norm(vec)
        if norm == 0:
            updates.append((None, None, row['id']))
            continue
        vec = vec / norm

        sims = person_centroids @ vec       # dot product sur vecteurs normalisés = cosine sim
        best_idx = int(np.argmax(sims))
        best_score = float(sims[best_idx])

        updates.append((person_ids[best_idx], round(best_score, 4), row['id']))

        if   best_score > 0.95: score_dist[">0.95"] += 1
        elif best_score > 0.90: score_dist[">0.90"] += 1
        elif best_score > 0.85: score_dist[">0.85"] += 1
        elif best_score > 0.80: score_dist[">0.80"] += 1
        elif best_score > 0.75: score_dist[">0.75"] += 1
        else:                   score_dist["<=0.75"] += 1

        if (i + 1) % 1000 == 0:
            print(f"  {i+1}/{len(clusters)}...")

    # ─── 4. Écriture BDD ──────────────────────────────────────────────────────────
    print(f"\nÉcriture de {len(updates)} scores...")
    psycopg2.extras.execute_batch(cur, """
        UPDATE speaker_clusters
        SET best_match_person_id = %s, best_match_score = %s
        WHERE id = %s
    """, updates, page_size=500)
    conn.commit()
    print("  → Commit OK")

    # ─── 5. Rapport ───────────────────────────────────────────────────────────────
    total = len(clusters)
    print("\n" + "="*65)
    print("DISTRIBUTION DES BEST_MATCH_SCORE (vs personnes connues)")
    print("="*65)
    for label, count in score_dist.items():
        pct = count / total * 100 if total else 0
        bar = "█" * int(pct / 2)
        print(f"  {label:>8}  {count:>5} clusters  ({pct:5.1f}%)  {bar}")
    print(f"\n  TOTAL : {total} clusters scorés")

    print("\n" + "="*65)
    print("CLUSTERS PENDING AVEC SCORE > 0.85 — par personne suggérée")
    print("="*65)
    cur.execute("""
        SELECT p.name,
               COUNT(*) AS n,
               ROUND(AVG(sc.best_match_score)::numeric, 3) AS avg_score,
               ROUND(MAX(sc.best_match_score)::numeric, 3) AS max_score,
               SUM(sc.n_files) AS total_files,
               ROUND(SUM(sc.total_speech_s/60)::numeric, 1) AS total_min
        FROM speaker_clusters sc
        JOIN persons p ON p.id = sc.best_match_person_id
        WHERE sc.status = 'pending' AND sc.best_match_score > 0.85
        GROUP BY p.name
        ORDER BY n DESC
    """)
    for row in cur.fetchall():
        print(f"  {row['name']:<30}  {row['n']:>4} clusters  "
              f"avg={row['avg_score']}  max={row['max_score']}  "
              f"{row['total_min']}min")

    print("\n" + "="*65)
    print("SEUILS DE CALIBRATION — combien de clusters par seuil")
    print("="*65)
    for threshold in [0.92, 0.90, 0.87, 0.85, 0.82, 0.80]:
        cur.execute("""
            SELECT COUNT(*) AS n, COUNT(DISTINCT best_match_person_id) AS n_persons
            FROM speaker_clusters
            WHERE status = 'pending' AND best_match_score > %s
        """, (threshold,))
        r = cur.fetchone()
        print(f"  > {threshold:.2f}  →  {r['n']:>5} clusters suggérés  "
              f"({r['n_persons']} personnes concernées)")

    cur.close()

print("\nTerminé.")
