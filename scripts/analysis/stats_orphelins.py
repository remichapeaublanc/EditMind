#!/usr/bin/env python3
"""
Le test que je n'avais pas fait : et si la personne n'a AUCUNE voix de reference ?

Protocole "leave-one-person-out" : pour chaque personne P, on retire TOUS ses ancrages
(tous ses clusters valides), puis on presente ses voix a l'algorithme. La bonne reponse
est alors toujours « ne rattacher a personne ». Toute affectation est une erreur.

C'est exactement le scenario decrit par Remi : un intervenant qui n'a pas encore de voix
de reference, et dont la voix se retrouve collee au voisin le plus proche sans qu'aucun
concurrent ne vienne declencher la regle d'ecart.

Sortie : pour chaque couple (seuil, ecart minimum),
  - taux de fuite  : part des voix orphelines rattachees a tort
  - precision      : sur les voix dont la personne A des ancrages (leave-one-file-out)
  - scenarios      : erreur totale attendue selon la part d'orphelins dans le stock.
Lecture seule.
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import psycopg2

DSN = dict(host=os.environ["PG_HOST"], port=5432, dbname=os.environ["PG_DB"],
           user=os.environ["PG_USER"], password=os.environ["PG_PASS"])
OUT = "/data/analysis/stats_orphelins.json"
SEUILS = [0.20, 0.25, 0.30, 0.35, 0.40, 0.42, 0.45, 0.50, 0.55, 0.60]
MARGES = [0.0, 0.03, 0.05, 0.08, 0.10, 0.15]
PART_ORPHELINS = [0.2, 0.5, 0.8]


def parse_vec(t):
    return np.fromstring(t.strip()[1:-1], sep=",", dtype=np.float64)


def unit(v):
    n = np.linalg.norm(v)
    return v / n if n else None


def main():
    conn = psycopg2.connect(**DSN)
    cur = conn.cursor()
    cur.execute("""
        SELECT id, person_id, file_id, COALESCE(total_speech_s,0), acoustic_embedding::text
        FROM speakers WHERE NOT is_noise AND acoustic_embedding IS NOT NULL ORDER BY id
    """)
    rows = cur.fetchall()
    sid = np.array([r[0] for r in rows])
    per = np.array([r[1] if r[1] is not None else -1 for r in rows])
    fil = np.array([r[2] if r[2] is not None else -1 for r in rows])
    dur = np.array([float(r[3]) for r in rows])
    X = np.vstack([parse_vec(r[4]) for r in rows])
    X /= np.linalg.norm(X, axis=1, keepdims=True)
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
    A = np.vstack([unit(X[cl_members[c]].mean(axis=0)) for c in cl_ids])
    col = {c: k for k, c in enumerate(cl_ids)}
    of_spk = {j: c for c, mem in cl_members.items() for j in mem}
    by_file = defaultdict(set)
    for c, mem in cl_members.items():
        for j in mem:
            by_file[int(fil[j])].add(c)

    lab = [i for i in range(len(sid)) if per[i] != -1]
    uniq_p = sorted({int(per[i]) for i in lab})
    p_voices = {p: [i for i in lab if per[i] == p] for p in uniq_p}

    def decide(d, mask_valid):
        dd = np.where(mask_valid, d, 2.0)
        j = int(np.argmin(dd))
        bd, bp = float(dd[j]), int(owners[j])
        other = dd[owners != bp]
        return bd, bp, (float(other.min()) - bd) if len(other) else 2.0

    # ---------- 1. ORPHELINS : la personne n'a AUCUN ancrage ----------
    orph = []
    for p in uniq_p:
        mask = owners != p                      # on retire tous les clusters de P
        if not mask.any():
            continue
        for i in p_voices[p]:
            d = 1.0 - (A @ X[i])
            bd, bp, gap = decide(d, mask)
            orph.append((bd, gap, float(dur[i])))
    O = np.array(orph)

    # ---------- 2. REFERENCE : la personne a des ancrages (leave-one-file-out) ----------
    cache, ref = {}, []
    for i in lab:
        d = 1.0 - (A @ X[i])
        for c in by_file.get(int(fil[i]), ()):
            key = (c, int(fil[i]))
            if key not in cache:
                k2 = [j for j in cl_members[c] if fil[j] != fil[i]]
                cache[key] = unit(X[k2].mean(axis=0)) if k2 else None
            a = cache[key]
            d[col[c]] = 2.0 if a is None else 1.0 - float(a @ X[i])
        bd, bp, gap = decide(d, np.ones(len(owners), bool))
        ref.append((bd, gap, bp == per[i], float(dur[i])))
    R = np.array(ref)

    grille = []
    for t in SEUILS:
        for m in MARGES:
            selO = (O[:, 0] <= t) & (O[:, 1] >= m)
            fuite = 100.0 * selO.mean()
            selR = (R[:, 0] <= t) & (R[:, 1] >= m)
            nR = int(selR.sum())
            prec = 100.0 * R[selR, 2].mean() if nR else None
            couv = 100.0 * nR / len(R)
            entry = {"seuil": t, "marge": m,
                     "taux_fuite_orphelins_pct": round(fuite, 2),
                     "couverture_pct": round(couv, 2),
                     "precision_si_reference_existe_pct": round(prec, 2) if prec else None}
            for phi in PART_ORPHELINS:
                # sur 100 voix du stock : phi orphelines, (1-phi) avec reference
                n_att_o = phi * fuite
                n_att_r = (1 - phi) * couv
                n_err = n_att_o + (n_att_r * (100 - (prec or 0)) / 100.0)
                tot = n_att_o + n_att_r
                entry[f"erreur_globale_si_{int(phi*100)}pct_orphelins"] = (
                    round(100.0 * n_err / tot, 2) if tot > 0.01 else None)
            grille.append(entry)

    rep = {
        "n_voix_testees": len(R),
        "n_tests_orphelins": len(O),
        "distance_au_plus_proche": {
            "orphelins": {f"p{q}": round(float(np.percentile(O[:, 0], q)), 4)
                          for q in (5, 25, 50, 75, 95)},
            "avec_reference": {f"p{q}": round(float(np.percentile(R[:, 0], q)), 4)
                               for q in (5, 25, 50, 75, 95)},
        },
        "marge_au_2e": {
            "orphelins": {f"p{q}": round(float(np.percentile(O[:, 1], q)), 4)
                          for q in (5, 25, 50, 75, 95)},
            "avec_reference": {f"p{q}": round(float(np.percentile(R[:, 1], q)), 4)
                               for q in (5, 25, 50, 75, 95)},
        },
        "grille": grille,
    }

    # fuite par tranche de duree, au reglage 0.50/0.08
    tr = [(0, 5), (5, 30), (30, 1e9)]
    lb = ["<5s", "5-30s", ">=30s"]
    rep["fuite_par_duree"] = []
    for (lo, hi), nom in zip(tr, lb):
        m = (O[:, 2] >= lo) & (O[:, 2] < hi)
        if m.sum() < 20:
            continue
        rep["fuite_par_duree"].append({
            "tranche": nom, "n": int(m.sum()),
            "fuite_050_008_pct": round(100.0 * ((O[m, 0] <= 0.50) & (O[m, 1] >= 0.08)).mean(), 2),
            "fuite_042_000_pct": round(100.0 * (O[m, 0] <= 0.42).mean(), 2),
            "fuite_025_000_pct": round(100.0 * (O[m, 0] <= 0.25).mean(), 2),
        })

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(rep, open(OUT, "w"), indent=1, ensure_ascii=False)
    print("ok", OUT, file=sys.stderr)


if __name__ == "__main__":
    main()
