#!/usr/bin/env python3
"""
Hypothese de Remi : beaucoup de "voix" ne sont pas des voix (bruits de bouche,
onomatopees), et certaines etiquettes de locuteur melangent plusieurs personnes.
Les empreintes correspondantes polluent les voix de reference.

On ne peut pas mesurer directement "c est du bruit" ni "il y a 3 personnes dedans"
(une seule empreinte par couple fichier/locuteur, pas d empreinte par segment).
On mesure donc des signaux indirects, sur les voix DEJA identifiees :

  A. les deux fichiers cites en exemple, en detail
  B. distance de chaque voix identifiee au medoide de sa personne (leave-one-out) —
     une voix loin de sa propre reference est soit mal attribuee, soit polluee ;
     croisee avec la duree, le nombre de segments et la longueur moyenne de segment
  C. ce que couterait un plancher de duree : combien de voix et de personnes restent
  D. deplacement du medoide de chaque personne si on applique le plancher
Lecture seule.
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import psycopg2
import psycopg2.extras

DSN = dict(host=os.environ["PG_HOST"], port=5432, dbname=os.environ["PG_DB"],
           user=os.environ["PG_USER"], password=os.environ["PG_PASS"])
OUT = "/data/analysis/stats_pollution.json"
FICHIERS = ["DJI_20260128091102_0009_D.MP4", "DJI_20260131140144_0004_D_E02.MP4"]
PLANCHERS = [0, 2, 3, 5, 10]


def vec(t):
    return np.fromstring(t.strip()[1:-1], sep=",", dtype=np.float64)


def unit(v):
    n = np.linalg.norm(v)
    return v / n if n else v


def medoid(M):
    d = 1.0 - M @ M.T
    return M[int(np.argmin(d.mean(axis=1)))]


def q(a, qs=(5, 25, 50, 75, 95)):
    return {f"p{x}": round(float(np.percentile(a, x)), 3) for x in qs} if len(a) else {}


def main():
    conn = psycopg2.connect(**DSN)
    cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
    rep = {}

    # ---------------- A. les deux fichiers cites ----------------
    detail = []
    for nom in FICHIERS:
        cur.execute("""
            SELECT f.id AS file_id, f.rel_path, s.id AS speaker_id, s.speaker_label,
                   s.person_id, p.name AS person_name, s.total_speech_s, s.n_segments,
                   s.purity_pct, s.identification_method,
                   (SELECT COUNT(*) FROM speaker_segments g WHERE g.speaker_id = s.id) AS n_seg_table,
                   (SELECT ROUND(AVG(g.duration_s)::numeric, 2) FROM speaker_segments g
                     WHERE g.speaker_id = s.id) AS duree_moy_segment,
                   (SELECT ROUND(MAX(g.duration_s)::numeric, 2) FROM speaker_segments g
                     WHERE g.speaker_id = s.id) AS duree_max_segment
            FROM files f JOIN speakers s ON s.file_id = f.id
            LEFT JOIN persons p ON p.id = s.person_id
            WHERE f.rel_path LIKE %s ORDER BY s.total_speech_s DESC
        """, ("%" + nom,))
        rows = [dict(r) for r in cur.fetchall()]
        for r in rows:
            for k, v in list(r.items()):
                if hasattr(v, "__float__") and not isinstance(v, (int, float)):
                    r[k] = float(v)
        detail.append({"fichier": nom, "locuteurs": rows})
    rep["A_fichiers_cites"] = detail

    # ---------------- chargement des voix identifiees ----------------
    cur.execute("""
        SELECT s.id, s.person_id, s.file_id, COALESCE(s.total_speech_s,0) AS dur,
               COALESCE(s.n_segments,0) AS nseg, s.purity_pct,
               s.acoustic_embedding::text AS emb
        FROM speakers s
        WHERE s.person_id IS NOT NULL AND NOT s.is_noise AND s.acoustic_embedding IS NOT NULL
    """)
    rows = cur.fetchall()
    conn.close()

    per = np.array([r["person_id"] for r in rows])
    dur = np.array([float(r["dur"]) for r in rows])
    nseg = np.array([int(r["nseg"]) for r in rows])
    pur = np.array([float(r["purity_pct"]) if r["purity_pct"] is not None else np.nan for r in rows])
    X = np.vstack([unit(vec(r["emb"])) for r in rows])
    seglen = np.where(nseg > 0, dur / np.maximum(nseg, 1), dur)

    # ---------------- B. distance a sa propre reference (leave-one-out) ----------------
    idx_of = defaultdict(list)
    for i, p in enumerate(per):
        idx_of[int(p)].append(i)
    d_self = np.full(len(rows), np.nan)
    for p, idxs in idx_of.items():
        if len(idxs) < 2:
            continue
        for i in idxs:
            others = [j for j in idxs if j != i]
            m = medoid(X[others])
            d_self[i] = float(1.0 - m @ X[i])
    ok = ~np.isnan(d_self)

    def tranche_stats(mask, nom):
        n = int(mask.sum())
        if n < 20:
            return {"tranche": nom, "n": n, "note": "effectif faible"}
        return {"tranche": nom, "n": n,
                "distance_mediane_a_sa_reference": round(float(np.median(d_self[mask])), 3),
                "part_au_dela_de_0_50_pct": round(100.0 * float((d_self[mask] > 0.50).mean()), 1),
                "duree_mediane_s": round(float(np.median(dur[mask])), 1)}

    par_seglen = []
    for lo, hi, nom in [(0, 1, "<1s"), (1, 2, "1-2s"), (2, 4, "2-4s"),
                        (4, 8, "4-8s"), (8, 1e9, ">=8s")]:
        par_seglen.append(tranche_stats(ok & (seglen >= lo) & (seglen < hi),
                                        f"segment moyen {nom}"))
    par_duree = []
    for lo, hi, nom in [(0, 2, "<2s"), (2, 5, "2-5s"), (5, 10, "5-10s"),
                        (10, 30, "10-30s"), (30, 60, "30-60s"), (60, 1e9, ">=60s")]:
        par_duree.append(tranche_stats(ok & (dur >= lo) & (dur < hi), f"duree totale {nom}"))
    par_nseg = []
    for lo, hi, nom in [(1, 3, "1-2"), (3, 6, "3-5"), (6, 15, "6-14"),
                        (15, 40, "15-39"), (40, 1e9, ">=40")]:
        par_nseg.append(tranche_stats(ok & (nseg >= lo) & (nseg < hi), f"{nom} segments"))

    rep["B_distance_a_sa_reference"] = {
        "n_voix_mesurees": int(ok.sum()),
        "percentiles": q(d_self[ok]),
        "correlation_duree": round(float(np.corrcoef(dur[ok], d_self[ok])[0, 1]), 3),
        "correlation_longueur_moyenne_segment": round(float(np.corrcoef(seglen[ok], d_self[ok])[0, 1]), 3),
        "correlation_nombre_segments": round(float(np.corrcoef(nseg[ok], d_self[ok])[0, 1]), 3),
        "par_longueur_moyenne_de_segment": par_seglen,
        "par_duree_totale": par_duree,
        "par_nombre_de_segments": par_nseg,
    }

    # ---------------- C/D. effet d un plancher de duree ----------------
    eff = []
    for pl in PLANCHERS:
        keep = dur >= pl
        n_pers_ok = sum(1 for p, idxs in idx_of.items()
                        if sum(1 for i in idxs if keep[i]) >= 1)
        n_pers_3 = sum(1 for p, idxs in idx_of.items()
                       if sum(1 for i in idxs if keep[i]) >= 3)
        # deplacement du medoide de chaque personne
        depl = []
        for p, idxs in idx_of.items():
            sub = [i for i in idxs if keep[i]]
            if len(idxs) < 2 or len(sub) < 1:
                continue
            m_all = medoid(X[idxs])
            m_sub = medoid(X[sub]) if len(sub) > 1 else X[sub[0]]
            depl.append(float(1.0 - m_all @ m_sub))
        eff.append({
            "plancher_s": pl,
            "voix_conservees": int(keep.sum()),
            "pct_voix": round(100.0 * float(keep.mean()), 1),
            "heures_conservees": round(float(dur[keep].sum() / 3600), 2),
            "pct_temps_de_parole": round(100.0 * float(dur[keep].sum() / dur.sum()), 1),
            "personnes_avec_au_moins_1_voix": n_pers_ok,
            "personnes_avec_au_moins_3_voix": n_pers_3,
            "deplacement_median_du_medoide": round(float(np.median(depl)), 4) if depl else None,
            "personnes_dont_le_medoide_bouge_de_plus_de_0_20": int(sum(1 for d in depl if d > 0.20)),
        })
    rep["C_effet_du_plancher"] = eff

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(rep, open(OUT, "w"), indent=1, ensure_ascii=False, default=float)
    print("ok", OUT, file=sys.stderr)


if __name__ == "__main__":
    main()
