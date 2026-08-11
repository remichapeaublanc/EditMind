#!/usr/bin/env python3
"""
Fiabilite des empreintes vocales en fonction de la duree de parole.

Hypothese testee : un segment long produit une empreinte plus fiable, donc la
separation "meme personne" / "personnes differentes" y est plus nette, et un seuil
plus permissif y devient acceptable.

Trois mesures, toutes sur la base complete, aucune ecriture :
  A. separation intra/inter restreinte aux paires dont LES DEUX voix depassent une duree
  B. simulation du rattachement au plus proche groupe valide, stratifiee par duree
     (protocole leave-one-file-out, identique a stats_grille.py)
  C. variante : ancres construites uniquement a partir des voix longues
  D. projection sur le stock inconnu, par tranche de duree
"""
import json
import os
import sys
from collections import defaultdict

import numpy as np
import psycopg2

DSN = dict(host=os.environ["PG_HOST"], port=5432, dbname=os.environ["PG_DB"],
           user=os.environ["PG_USER"], password=os.environ["PG_PASS"])
OUT = "/data/analysis/stats_duree.json"

BUCKETS = [(0, 2), (2, 5), (5, 10), (10, 30), (30, 60), (60, 1e9)]
BLAB = ["<2s", "2-5s", "5-10s", "10-30s", "30-60s", ">=60s"]
SEUILS = [0.30, 0.35, 0.40, 0.42, 0.45, 0.50, 0.55, 0.60, 0.65]
MARGES = [0.0, 0.03, 0.05, 0.08, 0.10]
MINDUR = [0, 2, 5, 10, 30, 60]


def parse_vec(t):
    return np.fromstring(t.strip()[1:-1], sep=",", dtype=np.float64)


def unit(v):
    n = np.linalg.norm(v)
    return v / n if n else None


def pct(a, qs=(5, 25, 50, 75, 95)):
    return {f"p{q}": round(float(np.percentile(a, q)), 4) for q in qs} if len(a) else {}


def bucket_of(d):
    for k, (lo, hi) in enumerate(BUCKETS):
        if lo <= d < hi:
            return k
    return len(BUCKETS) - 1


def main():
    conn = psycopg2.connect(**DSN)
    cur = conn.cursor()
    cur.execute("""
        SELECT id, person_id, file_id, COALESCE(total_speech_s, 0), acoustic_embedding::text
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

    lab = np.array([i for i in range(len(sid)) if per[i] != -1])
    unk = np.array([i for i in range(len(sid)) if per[i] == -1])
    rep = {"n_etiquetees": len(lab), "n_inconnues": len(unk),
           "duree_etiquetees": pct(dur[lab]), "duree_inconnues": pct(dur[unk])}

    # ================= A. separation intra/inter par duree minimale =================
    L = lab
    XL, pL, fL, dL = X[L], per[L], fil[L], dur[L]
    D = 1.0 - XL @ XL.T
    iu = np.triu_indices(len(L), 1)
    d_all, sp = D[iu], pL[iu[0]] == pL[iu[1]]
    dmin = np.minimum(dL[iu[0]], dL[iu[1]])
    xf = fL[iu[0]] != fL[iu[1]]

    secA = []
    for md in MINDUR:
        m = (dmin >= md) & xf
        intra, inter = d_all[m & sp], d_all[m & ~sp]
        if len(intra) < 50 or len(inter) < 50:
            secA.append({"duree_min_s": md, "note": "trop peu de paires"})
            continue
        best = None
        sweep = []
        for t in np.arange(0.15, 0.71, 0.01):
            tp, fp = int((intra <= t).sum()), int((inter <= t).sum())
            prec = 100.0 * tp / max(tp + fp, 1)
            rec = 100.0 * tp / len(intra)
            sweep.append({"seuil": round(float(t), 2), "rappel_pct": round(rec, 2),
                          "precision_pct": round(prec, 2)})
            if prec >= 99.0:
                best = {"seuil": round(float(t), 2), "rappel_pct": round(rec, 2),
                        "precision_pct": round(prec, 2)}
        secA.append({
            "duree_min_s": md,
            "n_paires_meme_personne": int(len(intra)),
            "n_paires_differentes": int(len(inter)),
            "mediane_intra": round(float(np.median(intra)), 4),
            "mediane_inter": round(float(np.median(inter)), 4),
            "p5_inter": round(float(np.percentile(inter, 5)), 4),
            "seuil_max_a_99pct_precision": best,
            "balayage": sweep[::5],
        })
    rep["A_separation_par_duree"] = secA

    # ================= B/C. simulation du rattachement =================
    cl_members, cl_person = defaultdict(list), {}
    for s, c, p in memb:
        if int(s) in pos:
            cl_members[c].append(pos[int(s)])
            cl_person[c] = int(p)

    def build(min_anchor_dur):
        """Ancres = centroides des clusters valides, membres filtres par duree minimale."""
        ids, own, vecs, mem2 = [], [], [], {}
        for c, mem in cl_members.items():
            keep = [j for j in mem if dur[j] >= min_anchor_dur]
            if not keep:
                continue
            v = unit(X[keep].mean(axis=0))
            if v is None:
                continue
            ids.append(c); own.append(cl_person[c]); vecs.append(v); mem2[c] = keep
        return ids, np.array(own), np.vstack(vecs), {c: k for k, c in enumerate(ids)}, mem2

    def run(min_anchor_dur, targets, exclude_file):
        ids, own, A, col, mem2 = build(min_anchor_dur)
        by_file = defaultdict(set)
        for c, mem in mem2.items():
            for j in mem:
                by_file[int(fil[j])].add(c)
        of_spk = {j: c for c, mem in mem2.items() for j in mem}
        cache, res = {}, []
        for i in targets:
            d = 1.0 - (A @ X[i])
            if exclude_file:
                for c in by_file.get(int(fil[i]), ()):
                    key = (c, int(fil[i]), min_anchor_dur)
                    if key not in cache:
                        k2 = [j for j in mem2[c] if fil[j] != fil[i]]
                        cache[key] = unit(X[k2].mean(axis=0)) if k2 else None
                    a = cache[key]
                    d[col[c]] = 2.0 if a is None else 1.0 - float(a @ X[i])
            else:
                c = of_spk.get(i)
                if c is not None:
                    k2 = [j for j in mem2[c] if j != i]
                    a = unit(X[k2].mean(axis=0)) if k2 else None
                    d[col[c]] = 2.0 if a is None else 1.0 - float(a @ X[i])
            j = int(np.argmin(d))
            bd, bp = float(d[j]), int(own[j])
            other = d[own != bp]
            res.append((bd, bp == per[i], (float(other.min()) - bd) if len(other) else 2.0,
                        float(dur[i])))
        return np.array(res)

    def grid(R, label):
        out = []
        for k, lb in enumerate(BLAB):
            m0 = np.array([bucket_of(x) == k for x in R[:, 3]])
            n0 = int(m0.sum())
            if n0 < 25:
                out.append({"tranche": lb, "n": n0, "note": "effectif trop faible"})
                continue
            cases = []
            for t in SEUILS:
                for mg in MARGES:
                    sel = m0 & (R[:, 0] <= t) & (R[:, 2] >= mg)
                    n = int(sel.sum())
                    if not n:
                        continue
                    ok = int(R[sel, 1].sum())
                    cases.append({"seuil": t, "marge": mg, "n": n,
                                  "couverture_pct": round(100.0 * n / n0, 1),
                                  "precision_pct": round(100.0 * ok / n, 2)})
            # meilleur reglage a >= 99 % de precision, couverture maximale
            elig = [c for c in cases if c["precision_pct"] >= 99.0]
            best = max(elig, key=lambda c: c["couverture_pct"]) if elig else None
            elig95 = [c for c in cases if c["precision_pct"] >= 95.0]
            best95 = max(elig95, key=lambda c: c["couverture_pct"]) if elig95 else None
            out.append({
                "tranche": lb, "n": n0,
                "distance_mediane": round(float(np.median(R[m0, 0])), 4),
                "marge_mediane": round(float(np.median(R[m0, 2])), 4),
                "precision_sans_contrainte_pct": round(100.0 * R[m0, 1].mean(), 2),
                "meilleur_a_99pct": best,
                "meilleur_a_95pct": best95,
                "cases": cases,
            })
        return {"label": label, "par_tranche": out}

    R0 = run(0, lab, True)
    rep["B_simulation_ancres_completes"] = grid(R0, "ancres = tous les membres")
    R5 = run(5, lab, True)
    rep["C_simulation_ancres_longues"] = grid(R5, "ancres = membres >= 5 s uniquement")

    # ================= D. projection sur le stock inconnu =================
    RU = run(0, unk, False)
    proj = []
    for k, lb in enumerate(BLAB):
        m0 = np.array([bucket_of(x) == k for x in RU[:, 3]])
        n0 = int(m0.sum())
        entry = {"tranche": lb, "n_voix_inconnues": n0,
                 "heures_de_parole": round(float(dur[unk][m0].sum() / 3600.0), 2)}
        src = next((x for x in rep["B_simulation_ancres_completes"]["par_tranche"]
                    if x["tranche"] == lb), None)
        for key, lbl in (("meilleur_a_99pct", "reglage_99"), ("meilleur_a_95pct", "reglage_95")):
            b = (src or {}).get(key)
            if b and n0:
                sel = m0 & (RU[:, 0] <= b["seuil"]) & (RU[:, 2] >= b["marge"])
                n = int(sel.sum())
                entry[lbl] = {"seuil": b["seuil"], "marge": b["marge"],
                              "precision_pct": b["precision_pct"],
                              "voix_rattachees": n,
                              "pct_tranche": round(100.0 * n / n0, 1),
                              "erreurs_attendues": round(n * (100 - b["precision_pct"]) / 100.0, 1)}
        proj.append(entry)
    rep["D_projection_par_tranche"] = proj

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    json.dump(rep, open(OUT, "w"), indent=1, ensure_ascii=False)
    print("ok", OUT, file=sys.stderr)


if __name__ == "__main__":
    main()
