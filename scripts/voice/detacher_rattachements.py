#!/usr/bin/env python3
"""
Detache les voix SANS IDENTITE des clusters valides, puis recalcule les
metadonnees de ces clusters.

Pourquoi : le regroupement ne reevalue jamais une voix deja membre d un cluster
non-pending (garde-fou anti-regression P0-1). Les 1796 rattachements produits par
le reglage sans contrainte d ecart sont donc geles et ne peuvent pas etre revus.
On les libere pour que la nouvelle regle (--min-gap) puisse les reexaminer.

Ce qui n est JAMAIS touche : speakers.person_id, speakers.human_confirmed_at,
le nom des clusters, leurs membres identifies. Seules des lignes
speaker_cluster_members de voix sans identite sont supprimees.

Le centroide est recalcule avec la convention du projet pour
speaker_clusters.centroid : moyenne ponderee par le temps de parole, normalisee
(ingest_diar.py). Ce n est PAS persons.voice_centroid, qui reste soumis a la
regle P0-2 (medoide uniquement) et n est pas touche ici.
"""
import csv
import os
import sys

import numpy as np
import psycopg2
import psycopg2.extras

DSN = dict(host=os.environ["PG_HOST"], port=5432, dbname=os.environ["PG_DB"],
           user=os.environ["PG_USER"], password=os.environ["PG_PASS"])
SAUVEGARDE = "/data/analysis/rattachements_detaches.csv"
APPLIQUER = "--apply" in sys.argv


def vec(t):
    return np.fromstring(t.strip()[1:-1], sep=",", dtype=np.float64)


def main():
    conn = psycopg2.connect(**DSN)
    conn.autocommit = False
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    cur.execute("""
        SELECT m.speaker_id, m.cluster_id, m.similarity_to_centroid,
               m.is_representative, m.runner_up_dist, m.assigned_at,
               sc.person_id AS cluster_person_id
        FROM speaker_cluster_members m
        JOIN speaker_clusters sc ON sc.id = m.cluster_id
        JOIN speakers sp ON sp.id = m.speaker_id
        WHERE sc.status = 'validated' AND sc.person_id IS NOT NULL
          AND sp.person_id IS NULL
        ORDER BY m.cluster_id, m.speaker_id
    """)
    lignes = cur.fetchall()
    clusters = sorted({r["cluster_id"] for r in lignes})
    print(f"a detacher : {len(lignes)} voix dans {len(clusters)} clusters")

    os.makedirs(os.path.dirname(SAUVEGARDE), exist_ok=True)
    with open(SAUVEGARDE, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(lignes[0].keys()))
        w.writeheader()
        for r in lignes:
            w.writerow(dict(r))
    print(f"sauvegarde : {SAUVEGARDE}")

    if not APPLIQUER:
        print("mode simulation — rien n a ete ecrit (ajouter --apply)")
        conn.rollback()
        return

    cur.execute("""
        DELETE FROM speaker_cluster_members m
        USING speaker_clusters sc, speakers sp
        WHERE sc.id = m.cluster_id AND sp.id = m.speaker_id
          AND sc.status = 'validated' AND sc.person_id IS NOT NULL
          AND sp.person_id IS NULL
    """)
    print(f"lignes supprimees : {cur.rowcount}")

    # ---- recalcul des metadonnees des clusters touches ----
    maj = 0
    for cid in clusters:
        cur.execute("""
            SELECT sp.id, sp.file_id, COALESCE(sp.total_speech_s, 0) AS dur,
                   sp.acoustic_embedding::text AS emb
            FROM speaker_cluster_members m
            JOIN speakers sp ON sp.id = m.speaker_id
            WHERE m.cluster_id = %s AND sp.acoustic_embedding IS NOT NULL
        """, (cid,))
        membres = cur.fetchall()
        if not membres:
            print(f"  cluster {cid} : plus aucun membre avec empreinte — laisse tel quel")
            continue
        M = np.vstack([vec(r["emb"]) for r in membres])
        M /= np.linalg.norm(M, axis=1, keepdims=True)
        poids = np.array([float(r["dur"]) for r in membres]) + 1.0
        c = np.average(M, axis=0, weights=poids)
        n = np.linalg.norm(c)
        if n == 0:
            continue
        c = c / n
        sims = M @ c
        cur.execute("""
            UPDATE speaker_clusters
               SET centroid = %s, n_speakers = %s, n_files = %s,
                   total_speech_s = %s, avg_intra_similarity = %s, updated_at = NOW()
             WHERE id = %s
        """, (c.tolist(), len(membres), len({r["file_id"] for r in membres}),
              float(sum(float(r["dur"]) for r in membres)), float(sims.mean()), cid))
        maj += 1
    print(f"clusters dont les metadonnees ont ete recalculees : {maj}")

    conn.commit()
    print("valide")


if __name__ == "__main__":
    main()
