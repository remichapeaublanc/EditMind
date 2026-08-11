#!/usr/bin/env python3
"""
calibration_poids_final.py — Consolidation finale (LECTURE SEULE).

Relit calibration_poids_matrix.csv et produit calibration_poids_final.json
avec les chiffres definitifs et non fuitants :

  - Formule ACTUELLE : classement de la vraie personne, pour 3 definitions
    du signale cofile (AUTO=leak GT, HONNETE=prod via autre label, SANS).
  - Regression logistique apprise, OOF (5 plis groupes par vraie personne) :
      * avec cofile AUTO,   * avec cofile HONNETE (prod),   * sans cofile.
    Classement eval + calibration du TOP candidat (ce que l interface affiche).
  - Le choix de regularisation et les poids moyens par configuration.

La point cle : l evaluation se fait PAR VRAIE PERSONNE (toutes les lignes d une
meme personne du meme cote train/eval), sinon le modele apprend par coeur.

Aucune ecriture en base. Sortie : /data/analysis/calibration_poids_final.json
"""

import os
import json
import csv
import time
import logging

import numpy as np

from scipy.optimize import minimize

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def sigmoid(z):
    z = np.clip(z, -500.0, 500.0)
    o = np.zeros_like(z)
    p = z >= 0
    o[p] = 1.0 / (1.0 + np.exp(-z[p]))
    o[~p] = np.exp(z[~p]) / (1.0 + np.exp(z[~p]))
    return o


def load_matrix(path):
    rows = []
    with open(path, newline="") as fh:
        for r in csv.DictReader(fh):
            rows.append(r)
    M = {
        "speaker": np.array([int(r["speaker_id"]) for r in rows], dtype=np.int64),
        "person": np.array([int(r["person_id"]) for r in rows], dtype=np.int64),
        "true": np.array([int(r["is_true_person"]) for r in rows], dtype=bool),
        "vscal": np.array([float(r["s_vocal_scaled"]) for r in rows], dtype=np.float64),
        "gps": np.array([float(r["s_gps"]) for r in rows], dtype=np.float64),
        "cof": np.array([float(r["s_cofile"]) for r in rows], dtype=np.float64),
        "other": np.array([int(r["s_cofile_other"]) for r in rows], dtype=np.float64),
        "tr": np.array([float(r["s_transcript"]) for r in rows], dtype=np.float64),
        "ow": np.array([float(r["s_opwin"]) for r in rows], dtype=np.float64),
        "comp": np.array([float(r["s_composite"]) for r in rows], dtype=np.float64),
    }
    st = {}
    for r in rows:
        if int(r["is_true_person"]) == 1:
            st[int(r["speaker_id"])] = int(r["person_id"])
    M["speaker_true_person"] = st
    return M, rows


def fit_logreg(X, y, l2):
    Xb = np.hstack([np.ones((len(X), 1)), X])
    def obj(w):
        pr = sigmoid(Xb.dot(w))
        eps = 1e-12
        loss = -np.mean(y * np.log(pr + eps) + (1 - y) * np.log(1 - pr + eps))
        loss += 0.5 * l2 * np.sum(w[1:] ** 2)
        g = Xb.T.dot(pr - y) / len(X)
        g[1:] += l2 * w[1:]
        return loss, g
    r = minimize(obj, np.zeros(Xb.shape[1]), jac=True, method="L-BFGS-B",
                 options={"maxiter": 20000, "ftol": 1e-12})
    return r.x


def current_formula_ranks(M):
    spk = np.unique(M["speaker"])
    vv = M["vscal"]; gg = M["gps"]; tt = M["tr"]; oo = M["ow"]
    def rankof(cl):
        r1 = t3 = t5 = h = n = 0
        for s in spk:
            m = M["speaker"] == s
            psel = M["person"][m]
            tp = M["speaker_true_person"].get(int(s))
            if tp not in psel:
                continue
            comp = (0.70 * vv[m] + 0.10 * gg[m] + 0.10 * cl[m]
                    + 0.05 * tt[m] + 0.05 * oo[m])
            o = np.argsort(-comp)
            idx = int(np.where(psel[o] == tp)[0][0])
            n += 1
            if idx == 0: r1 += 1
            if idx < 3: t3 += 1
            if idx < 5: t5 += 1
            if idx >= 10: h += 1
        return {"rang1": round(100 * r1 / n, 1), "top3": round(100 * t3 / n, 1),
                "top5": round(100 * t5 / n, 1), "hors_top10": round(100 * h / n, 1)}
    return {
        "cofile_AUTO_leak_GT": rankof(M["cof"]),
        "cofile_HONNETE_prod": rankof(M["other"]),
        "sans_cofile": rankof(np.zeros(len(M["true"]))),
    }


def oof_learned(M, X, y, l2, n_folds=5, seed=42):
    groups = np.array([M["speaker_true_person"][int(s)] for s in M["speaker"]],
                      dtype=np.int64)
    gu = np.unique(groups)
    rng = np.random.RandomState(seed)
    rng.shuffle(gu)
    fold_of = {int(g): i % n_folds for i, g in enumerate(gu)}
    fid = np.array([fold_of[int(g)] for g in groups])

    wsum = np.zeros(X.shape[1] + 1)
    oof = np.zeros(len(y))
    # classements par voix eval
    spk = np.unique(M["speaker"])
    rank_r1 = rank_t3 = rank_t5 = rank_h = nn = 0
    topc = []
    for fold in range(n_folds):
        tr = fid != fold
        ev = fid == fold
        w = fit_logreg(X[tr], y[tr], l2)
        wsum += w
        Xb = np.hstack([np.ones((len(X), 1)), X])
        sc = np.full(len(X), -1e18)
        sc[ev] = Xb[ev].dot(w)
        for s in spk:
            if fold_of[int(M["speaker_true_person"][int(s)])] != fold:
                continue
            m = M["speaker"] == s
            ssel = sc[m]
            psel = M["person"][m]
            tp = M["speaker_true_person"][int(s)]
            if tp not in psel:
                continue
            o = np.argsort(-ssel)
            idx = int(np.where(psel[o] == tp)[0][0])
            nn += 1
            if idx == 0: rank_r1 += 1
            if idx < 3: rank_t3 += 1
            if idx < 5: rank_t5 += 1
            if idx >= 10: rank_h += 1
            topc.append((float(ssel[idx]), int(psel[idx] == tp)))
    # calibration top candidat
    cal = []
    for lo_i in range(10):
        lo = lo_i / 10.0
        hi = lo + 0.10
        selc = [i for i, (p, c) in enumerate(topc) if lo <= p < hi]
        if not selc:
            continue
        nz = len(selc)
        ok = sum(topc[i][1] for i in selc)
        cal.append({"tranche_pct": f"{int(lo*100)}-{int(hi*100)}",
                    "effectif": nz,
                    "confiance_moyenne_pct": round(100.0 * np.mean([topc[i][0] for i in selc]), 1),
                    "top_candidat_bon_pct": round(100.0 * ok / nz, 1)})
    return {
        "classement_EVAL": {"rang1": round(100 * rank_r1 / nn, 1),
                            "top3": round(100 * rank_t3 / nn, 1),
                            "top5": round(100 * rank_t5 / nn, 1),
                            "hors_top10": round(100 * rank_h / nn, 1),
                            "n_voix": nn},
        "calibration_top_candidat": cal,
        "poids_moyens": np.round(wsum / n_folds, 3).tolist(),
    }


def main():
    import argparse
    out_dir = os.environ.get("OUT_DIR", "/data/analysis")
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=out_dir)
    parser.add_argument("--n-folds", type=int, default=5)
    parser.add_argument("--l2", type=float, default=1e-4)
    args = parser.parse_args()

    t0 = time.time()
    M, _ = load_matrix(os.path.join(args.out_dir, "calibration_poids_matrix.csv"))
    y = M["true"].astype(np.float64)

    voc = M["vscal"]; gps = M["gps"]; tr = M["tr"]; ow = M["ow"]; cof = M["cof"]; oth = M["other"]
    feats = {
        "5signaux_cofile_AUTO": np.column_stack([voc, gps, cof, tr, ow]),
        "5signaux_cofile_HONNETE_PROD": np.column_stack([voc, gps, oth, tr, ow]),
        "4signaux_sans_cofile": np.column_stack([voc, gps, tr, ow]),
    }
    result = {
        "_meta": {"script": "calibration_poids_final.py", "read_only": True,
                  "n_folds": args.n_folds, "l2": args.l2,
                  "n_pairs": len(M["true"])},
        "formule_actuelle_par_cofile": current_formula_ranks(M),
        "appris_OOF": {},
    }
    for name, X in feats.items():
        logger.info(f"OOF {name} ...")
        result["appris_OOF"][name] = oof_learned(M, X, y, args.l2,
                                                 n_folds=args.n_folds)
        logger.info(f"  rang1={result['appris_OOF'][name]['classement_EVAL']['rang1']}")

    json_path = os.path.join(args.out_dir, "calibration_poids_final.json")
    with open(json_path, "w") as f:
        json.dump(result, f, indent=2, default=float)
    logger.info(f"JSON ecrit {json_path} ({time.time()-t0:.0f}s)")
    return result


if __name__ == "__main__":
    main()
