#!/usr/bin/env python3
"""
Complement de stats_seuils.py : grille (seuil x marge) et projection reelle.

1) Grille de decision sur la verite terrain, au grain reel de la Phase A
   (ancres = centroides des clusters valides), protocole leave-one-file-out.
2) Projection de la meme regle sur les 5246 voix inconnues.
3) Reaudit des 1777 rattachements deja en base sous la regle de marge.
Lecture seule.
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import psycopg2

DSN = dict(host=os.environ.get("PG_HOST"), port=5432,
           dbname=os.environ.get("PG_DB"), user=os.environ.get("PG_USER"),
           password=os.environ["PG_PASS"])
OUT = "/data/analysis/stats_grille.json"
SEUILS = [0.25, 0.30, 0.35, 0.40, 0.42, 0.45, 0.50, 0.55, 0.60]
MARGES = [0.0, 0.02, 0.05, 0.08, 0.10, 0.15]


def parse_vec(t):
    return np.fromstring(t.strip()[1:-1], sep=",", dtype=np.float64)


def l2(X):
    n = np.linalg.norm(X, axis=1, keepdims=True)
    n[n == 0] = 1.0
    return X / n


def unit(v):
    n = np.linalg.norm(v)
    return v / n if n else None


def main():
    conn = psycopg2.connect(**DSN)
    cur = conn.cursor()
    cur.execute("""
        SELECT id, person_id, file_id, acoustic_embedding::text
        FROM speakers WHERE NOT is_noise AND acoustic_embedding IS NOT NULL ORDER BY id
    """)
    rows = cur.fetchall()
    sid = np.array([r[0] for r in rows])
    per = np.array([r[1] if r[1] is not None else -1 for r in rows])
    fil = np.array([r[2] if r[2] is not None else -1 for r in rows])
    X = l2(np.vstack([parse_vec(r[3]) for r in rows]))
    pos = {int(s): k for k, s in enumerate(sid)}

    cur.execute("""
        SELECT m.speaker_id, m.cluster_id, sc.person_id
        FROM speaker_cluster_members m
        JOIN speaker_clusters sc ON sc.id = m.cluster_id
        WHERE sc.status = 'validated' AND sc.person_id IS NOT NULL
    """)
    memb = cur.fetchall()
    conn.close()

    cl_members, cl_person = defaultdict(list), {}
    for s, c, p in memb:
        if int(s) in pos:
            cl_members[c].append(pos[int(s)])
            cl_person[c] = int(p)
    cl_ids = sorted(cl_members)
    owners = np.array([cl_person[c] for c in cl_ids])
    col = {c: k for k, c in enumerate(cl_ids)}
    A = np.vstack([unit(X[cl_members[c]].mean(axis=0)) for c in cl_ids])

    by_file = defaultdict(set)
    for c, mem in cl_members.items():
        for j in mem:
            by_file[int(fil[j])].add(c)
    of_speaker = {}
    for c, mem in cl_members.items():
        for j in mem:
            of_speaker[j] = c
    cache = {}

    def scores(i, exclude_file):
        """Distances aux ancres, en retirant la voix testee de l'ancre concernee."""
        d = 1.0 - (A @ X[i])
        if exclude_file:
            for c in by_file.get(int(fil[i]), ()):
                key = (c, int(fil[i]))
                if key not in cache:
                    mem2 = [j for j in cl_members[c] if fil[j] != fil[i]]
                    cache[key] = unit(X[mem2].mean(axis=0)) if mem2 else None
                a = cache[key]
                d[col[c]] = 2.0 if a is None else 1.0 - float(a @ X[i])
        else:
            c = of_speaker.get(i)
            if c is not None:
                mem2 = [j for j in cl_members[c] if j != i]
                a = unit(X[mem2].mean(axis=0)) if mem2 else None
                d[col[c]] = 2.0 if a is None else 1.0 - float(a @ X[i])
        j = int(np.argmin(d))
        best_d, best_p = float(d[j]), int(owners[j])
        other = d[owners != best_p]
        return best_d, best_p, (float(other.min()) - best_d) if len(other) else 2.0

    lab = [i for i in range(len(sid)) if per[i] != -1]
    unk = [i for i in range(len(sid)) if per[i] == -1]

    L = np.array([scores(i, True) for i in lab])           # (d, p_pred, marge)
    ok = L[:, 1] == per[lab]
    grille = []
    for t in SEUILS:
        for m in MARGES:
            sel = (L[:, 0] <= t) & (L[:, 2] >= m)
            n = int(sel.sum())
            grille.append({
                "seuil": t, "marge": m,
                "voix_rattachees": n,
                "couverture_pct": round(100.0 * n / len(lab), 2),
                "correctes": int(ok[sel].sum()),
                "erreurs": n - int(ok[sel].sum()),
                "precision_pct": round(100.0 * ok[sel].sum() / n, 2) if n else None,
            })

    Uarr = np.array([scores(i, False) for i in unk])
    proj = []
    for t in SEUILS:
        for m in MARGES:
            sel = (Uarr[:, 0] <= t) & (Uarr[:, 2] >= m)
            n = int(sel.sum())
            g = next(x for x in grille if x["seuil"] == t and x["marge"] == m)
            proj.append({
                "seuil": t, "marge": m,
                "voix_inconnues_rattachees": n,
                "pct_du_stock": round(100.0 * n / len(unk), 2),
                "precision_mesuree_pct": g["precision_pct"],
                "erreurs_attendues": round(n * (100 - g["precision_pct"]) / 100.0, 1)
                if g["precision_pct"] is not None else None,
            })

    # rattachements deja en base (voix sans identite membres d'un cluster identifie)
    att = [i for i in unk if i in of_speaker]
    Aarr = np.array([scores(i, False) for i in att]) if att else np.zeros((0, 3))
    reaudit = [{
        "marge_min": m,
        "rattachements_conserves": int(((Aarr[:, 2] >= m)).sum()),
    } for m in MARGES] if len(Aarr) else []

    rep = {
        "n_voix_etiquetees": len(lab),
        "n_voix_inconnues": len(unk),
        "n_ancres_clusters": len(cl_ids),
        "grille_verite_terrain": grille,
        "projection_stock_inconnu": proj,
        "rattachements_actuels": {
            "total": len(att),
            "percentiles_distance": {f"p{q}": round(float(np.percentile(Aarr[:, 0], q)), 4)
                                     for q in (5, 25, 50, 75, 95)} if len(Aarr) else {},
            "percentiles_marge": {f"p{q}": round(float(np.percentile(Aarr[:, 2], q)), 4)
                                  for q in (5, 25, 50, 75, 95)} if len(Aarr) else {},
            "conserves_par_marge": reaudit,
        },
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(rep, open(OUT, "w"), indent=1, ensure_ascii=False)
    json.dump(rep, sys.stdout, indent=1, ensure_ascii=False)


if __name__ == "__main__":
    main()
