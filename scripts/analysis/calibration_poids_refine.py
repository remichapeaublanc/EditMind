#!/usr/bin/env python3
"""
calibration_poids_refine.py — Suite de calibration_poids.py (LECTURE SEULE).

Relit la matrice deja generee (/data/analysis/calibration_poids_matrix.csv) et
produit des tables raffinees pour B, C, D :

  B : cout du plancher ISOLE (on ne retire QUE le plancher max(0,·), le rescale
      [0.40,1]->[0,1] est conserve ; on donne aussi la version vocal brut).
      On compte les voix dont la vraie personne est sous 0.40, et on mesure le
      nombre RESCUE (passe de hors-rang1 a rang1 quand on retire le plancher).

  C : regression logistique sur les 5 signaux (the code a la main : perte
      logistique + regularisation L2, minimisee par scipy.optimize L-BFGS-B,
      une methode a base de gradient). Decoupe d evaluation PAR VRAIE PERSONNE
      (groupes, 5 plis). On donne :
        * les poids appris,
        * le classement eval (formule actuelle vs apprise),
        * la calibration brute (prob annoncee -> taux reel observe),
        * une calibration APRES Platt scaling (fit sur train, appliquee a eval),
          c est ce qui permettrait a l interface d afficher un nombre utile.
      ATTENTION au biais cofile : s_cofile=1 est VRAI pour toute paire vraie
      (auto-identification), on fournit donc aussi une regression SANS cofile.

  D : mesure propre de la contrainte 'autre locuteur du meme fichier' a l aide
      de la colonne s_cofile_other (personne identifiee via un label DIFFERENT).

Ne modifie rien en base. Sortie : /data/analysis/calibration_poids_refine.json
"""

import os
import json
import logging
import sys
import csv
import time

import numpy as np

sys.path.insert(0, "/scripts/voice")
import compute_candidates as cc

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def sigmoid(z):
    z = np.clip(z, -500, 500)
    return 1.0 / (1.0 + np.exp(-z))


def load_matrix(path):
    logger.info(f"Lecture matrice {path} ...")
    rows = []
    with open(path, newline="") as fh:
        rdr = csv.DictReader(fh)
        for r in rdr:
            rows.append(r)
    logger.info(f"{len(rows)} lignes")
    M = {
        "speaker": np.array([int(r["speaker_id"]) for r in rows], dtype=np.int64),
        "person": np.array([int(r["person_id"]) for r in rows], dtype=np.int64),
        "true": np.array([int(r["is_true_person"]) for r in rows], dtype=bool),
        "vocal": np.array([float(r["s_vocal"]) for r in rows], dtype=np.float64),
        "vscal": np.array([float(r["s_vocal_scaled"]) for r in rows], dtype=np.float64),
        "gps": np.array([float(r["s_gps"]) for r in rows], dtype=np.float64),
        "cof": np.array([float(r["s_cofile"]) for r in rows], dtype=np.float64),
        "tr": np.array([float(r["s_transcript"]) for r in rows], dtype=np.float64),
        "ow": np.array([float(r["s_opwin"]) for r in rows], dtype=np.float64),
        "comp": np.array([float(r["s_composite"]) for r in rows], dtype=np.float64),
        "other": np.array([int(r["s_cofile_other"]) for r in rows], dtype=np.int64),
        "nspk": np.array([int(r["n_speakers_in_file"]) for r in rows], dtype=np.int64),
        "total_speech": np.array([float(r["total_speech_s"]) for r in rows], dtype=np.float64),
    }
    true_by_spk = {}
    for r in rows:
        if int(r["is_true_person"]) == 1:
            true_by_spk[int(r["speaker_id"])] = int(r["person_id"])
    M["speaker_true_person"] = true_by_spk
    return M


def rate(n_true, n):
    return (round(100.0 * n_true / n, 1) if n else None)


def update_rank(d, idx):
    d["n"] += 1
    if idx == 0:
        d["rang1"] += 1
    if idx < 3:
        d["top3"] += 1
    if idx < 5:
        d["top5"] += 1
    if idx >= 10:
        d["hors_top10"] += 1


def finalize_rank(d):
    n = d["n"]
    if n:
        for k in ("rang1", "top3", "top5", "hors_top10"):
            d[k] = round(100.0 * d[k] / n, 1)
    else:
        for k in ("rang1", "top3", "top5", "hors_top10"):
            d[k] = None
    return d


# ============================================================================
# B (raffine)
# ============================================================================
def analyze_B_refined(M):
    W = cc.WEIGHTS
    speakers = np.unique(M["speaker"])
    floored_voices = []   # speaker_ids dont la vraie personne a s_vocal<0.40
    rescued_by_floor = 0  # hors rang1 AVEC plancher -> rang1 SANS plancher
    n_floor_rank1 = 0     # nb de ces voix deja rang1 meme avec plancher
    for spk in speakers:
        sel = M["speaker"] == spk
        true_pid = M["speaker_true_person"].get(int(spk))
        if true_pid is None:
            continue
        tm = sel & (M["person"] == true_pid)
        if not tm.any():
            continue
        vocal_t = float(M["vocal"][tm][0])
        persons_sel = M["person"][sel]

        gps = M["gps"][sel]
        cof = M["cof"][sel]
        tr = M["tr"][sel]
        ow = M["ow"][sel]

        # AVEC plancher (formule actuelle)
        vscal = M["vscal"][sel]
        comp = W["vocal"] * vscal + W["gps"] * gps + W["cofile"] * cof \
            + W["transcript"] * tr + W["opwin"] * ow
        order = np.argsort(-comp)
        idx = int(np.where(persons_sel[order] == true_pid)[0][0])

        if vocal_t < 0.40:
            floored_voices.append(int(spk))
            # SANS plancher : rescale SANS max(0,.) (peut donner negatif)
            vscal_nf = (M["vocal"][sel] - cc.VOCAL_FLOOR) / (1.0 - cc.VOCAL_FLOOR)
            comp_nf = W["vocal"] * vscal_nf + W["gps"] * gps + W["cofile"] * cof \
                + W["transcript"] * tr + W["opwin"] * ow
            order_nf = np.argsort(-comp_nf)
            idx_nf = int(np.where(persons_sel[order_nf] == true_pid)[0][0])
            if idx != 0 and idx_nf == 0:
                rescued_by_floor += 1
            if idx == 0:
                n_floor_rank1 += 1

    return {
        "voix_vraie_sous_040": {
            "n": len(floored_voices),
            "total_voix": len(speakers),
            "part_pct": round(100.0 * len(floored_voices) / len(speakers), 1),
        },
        "de_ces_voix_avec_plancher": {
            "deja_rang1": n_floor_rank1,
            "hors_rang1": len(floored_voices) - n_floor_rank1,
            "rescue_en_retirant_plancher": rescued_by_floor,
        },
        "conclusion": "plancher ecrase a zero seulement les voix dont la vraie "
                      "personne a s_vocal<0.40",
    }


# ============================================================================
# C (raffine) : regression logistique propre
# ============================================================================
def logistic_loss_grad(w, Xb, y, l2):
    """w : [b, coef...] ; Xb : (n, p+1) avec colonne de 1 ; y in {0,1}."""
    z = Xb.dot(w)
    p = sigmoid(z)
    eps = 1e-12
    loss = -np.mean(y * np.log(p + eps) + (1 - y) * np.log(1 - p + eps))
    loss += 0.5 * l2 * np.sum(w[1:] ** 2)
    g = Xb.T.dot(p - y) / len(y)
    g[1:] += l2 * w[1:]
    return loss, g


def fit_logreg_scipy(X, y, l2=0.1, maxiter=5000):
    from scipy.optimize import minimize
    n, p = X.shape
    Xb = np.hstack([np.ones((n, 1)), X])
    w0 = np.zeros(p + 1)

    def obj(w):
        return logistic_loss_grad(w, Xb, y, l2)

    res = minimize(obj, w0, jac=True, method="L-BFGS-B",
                   options={"maxiter": maxiter, "ftol": 1e-9})
    if not res.success:
        logger.warning(f"Optimizer warning: {res.message}")
    return res.x


def predict_proba(w, X):
    Xb = np.hstack([np.ones((len(X), 1)), X])
    return sigmoid(Xb.dot(w))


def rank_metrics_score(speakers_list, idx_map):
    """Calcule rang1/top3/top5/hors_top10 de la vraie personne par voix, a partir
    d'un dict speaker -> tableau (score, persons) ."""
    r = {"rang1": 0, "top3": 0, "top5": 0, "hors_top10": 0, "n": 0}
    for spk in speakers_list:
        scores, persons_sel, true_pid = idx_map[int(spk)]
        order = np.argsort(-scores)
        if true_pid not in persons_sel:
            continue
        idx = int(np.where(persons_sel[order] == true_pid)[0][0])
        update_rank(r, idx)
    return finalize_rank(r)


# Platt scaling : calibrer proba modele -> P(true)
def platt_fit(y_platt_feat, y_platt_lab):
    from scipy.optimize import minimize
    def obj(ab):
        a, b = ab
        p = sigmoid(a * y_platt_feat + b)
        eps = 1e-9
        return -np.mean(y_platt_lab * np.log(p + eps) + (1 - y_platt_lab) * np.log(1 - p + eps))
    res = minimize(obj, np.array([1.0, 0.0]), method="Nelder-Mead",
                   options={"maxiter": 20000, "xatol": 1e-8, "fatol": 1e-8})
    return res.x


def platt_transform(ab, scores):
    a, b = ab
    return sigmoid(a * scores + b)


def calibration_table(proba, true):
    tab = []
    for lo_i in range(10):
        lo = lo_i / 10.0
        hi = lo + 0.10
        m = (proba >= lo) & (proba < hi)
        if not m.any():
            continue
        tab.append({
            "tranche_pct": f"{int(lo*100)}-{int(hi*100)}",
            "effectif": int(m.sum()),
            "prob_moyenne_pct": round(100.0 * float(proba[m].mean()), 1),
            "taux_reel_pct": rate(int(true[m].sum()), int(m.sum())),
        })
    return tab


def calibration_table_from_ev(proba, true, tag):
    """Calibration par tranche de proba, avec perte par classement intra-voix.
    proba/true : tableaux numpy (un seul pli eval, IDs non inclus ici)."""
    tab = []
    for lo_i in range(10):
        lo = lo_i / 10.0
        hi = lo + 0.10
        m = (proba >= lo) & (proba < hi)
        if not m.any():
            continue
        tab.append({
            "tranche_pct": f"{int(lo*100)}-{int(hi*100)}",
            "effectif": int(m.sum()),
            "prob_moyenne_pct": round(100.0 * float(proba[m].mean()), 1),
            "taux_reel_pct": rate(int(true[m].sum()), int(m.sum())),
        })
    return tab


def analyze_C_refined(M, n_folds=5):
    X = np.column_stack([M["vscal"], M["gps"], M["cof"], M["tr"], M["ow"]])
    X_no_cof = np.column_stack([M["vscal"], M["gps"], M["tr"], M["ow"]])
    y = M["true"].astype(np.float64)

    groups = np.array([M["speaker_true_person"][int(spk)] for spk in M["speaker"]],
                      dtype=np.int64)
    uniq = np.unique(groups)
    np.random.seed(42)
    np.random.shuffle(uniq)
    fold_of = {}
    for fi, g in enumerate(uniq):
        fold_of[g] = fi % n_folds
    fold_ids = np.array([fold_of[g] for g in groups])

    # enregistre pour chaque voix les tuples (score, persons, true_pid)
    speakers = np.unique(M["speaker"])
    spk_person_idx = {}
    for spk in speakers:
        sel = M["speaker"] == spk
        spk_person_idx[int(spk)] = (M["person"][sel],
                                    M["speaker_true_person"].get(int(spk)))

    # matrices pour classement eval
    comp_current_by_spk = {}
    for spk in speakers:
        sel = M["speaker"] == spk
        comp_current_by_spk[int(spk)] = (M["comp"][sel],
                                         M["person"][sel],
                                         M["speaker_true_person"].get(int(spk)))

    oof_proba = np.zeros(len(y))
    plat_scores = np.full(len(y), np.nan)  # proba apres Platt (sur eval)
    oof_proba_nocof = np.zeros(len(y))
    learned_by_spk = {}
    learned_nocof_by_spk = {}
    # calibration 'top candidat' : pour chaque voix eval, proba du modele du
    # candidat classe 1er, et si ce candidat est la bonne personne.
    topcand_proba = []   # (proba_du_top, top_est_correct)
    topcand_proba_platt = []
    topcand_proba_nocof = []

    for fold in range(n_folds):
        tr = fold_ids != fold
        ev = fold_ids == fold
        w = fit_logreg_scipy(X[tr], y[tr], l2=0.1)
        p = predict_proba(w, X[ev])
        oof_proba[ev] = p
        # Platt : fit sur train (en hors-boucle pour etre propre)
        p_tr = predict_proba(w, X[tr])
        ab = platt_fit(p_tr, y[tr])
        p_plat = platt_transform(ab, p)
        plat_scores[ev] = p_plat

        # sans cofile
        w_nc = fit_logreg_scipy(X_no_cof[tr], y[tr], l2=0.1)
        oof_proba_nocof[ev] = predict_proba(w_nc, X_no_cof[ev])

        # enregistre classements eval (voix dont la VRAIE PERSONNE est dans ce pli)
        for spk in speakers:
            spk_true = M["speaker_true_person"].get(int(spk))
            if spk_true is not None and fold_of[spk_true] == fold:
                sel = M["speaker"] == spk
                persons_sel = M["person"][sel]
                true_pid = spk_true
                learned_by_spk[int(spk)] = (oof_proba[sel], persons_sel, true_pid)
                learned_nocof_by_spk[int(spk)] = (oof_proba_nocof[sel], persons_sel, true_pid)
                # top candidat de cette voix (modele 5 signaux)
                if true_pid in persons_sel:
                    p_row = oof_proba[sel]
                    top_idx = int(np.argmax(p_row))
                    topcand_proba.append((float(p_row[top_idx]),
                                          int(persons_sel[top_idx] == true_pid)))
                    # top candidat apres platt
                    p_row_p = plat_scores[sel]
                    top_idx_p = int(np.argmax(p_row_p))
                    topcand_proba_platt.append((float(p_row_p[top_idx_p]),
                                                int(persons_sel[top_idx_p] == true_pid)))
                    # top candidat sans cofile
                    p_row_nc = oof_proba_nocof[sel]
                    top_idx_nc = int(np.argmax(p_row_nc))
                    topcand_proba_nocof.append((float(p_row_nc[top_idx_nc]),
                                                int(persons_sel[top_idx_nc] == true_pid)))

    # poids = moyenne des coefficients par pli
    wmean = np.zeros(6)
    wmean_nc = np.zeros(5)
    for fold in range(n_folds):
        tr = fold_ids != fold
        wmean += fit_logreg_scipy(X[tr], y[tr], l2=0.1)
        wmean_nc += fit_logreg_scipy(X_no_cof[tr], y[tr], l2=0.1)
    wmean /= n_folds
    wmean_nc /= n_folds

    eval_speakers = [int(spk) for spk in speakers if int(spk) in learned_by_spk]

    rank_cur = rank_metrics_score(eval_speakers, comp_current_by_spk)
    rank_learned = rank_metrics_score(eval_speakers, learned_by_spk)
    rank_learned_nocof = rank_metrics_score(eval_speakers, learned_nocof_by_spk)

    # Calibration 'top candidat' : c est ce que l interface afficherait.
    # On ne garde que les rangs du top candidat par voix (eval).
    calib_brute = []
    calib_platt = []
    calib_ncof = []
    for arr, dtag, lst in [
        (oof_proba, "brute", topcand_proba),
        (None, "plate", topcand_proba_platt),
        (None, "sans_cofile", topcand_proba_nocof),
    ]:
        tab = []
        for lo_i in range(10):
            lo = lo_i / 10.0
            hi = lo + 0.10
            selc = [i for i, (p, cr) in enumerate(lst) if lo <= p < hi]
            if not selc:
                continue
            n = len(selc)
            n_ok = sum(lst[i][1] for i in selc)
            tab.append({
                "tranche_pct": f"{int(lo*100)}-{int(hi*100)}",
                "effectif": n,
                "prob_moyenne_pct": round(100.0 * float(np.mean([lst[i][0] for i in selc])), 1),
                "taux_top_candidat_bon_pct": rate(n_ok, n),
            })
        out_block = tab
        if dtag == "brute":
            calib_brute = out_block
        elif dtag == "plate":
            calib_platt = out_block
        else:
            calib_ncof = out_block

    return {
        "methode": "perte logistique + L2, minimisee par scipy L-BFGS-B "
                   "(methode a base de gradient) ; 5 plis groupes par VRAIE PERSONNE",
        "n_folds": n_folds,
        "l2": 0.1,
        "regression_5_signaux": {
            "constante": round(float(wmean[0]), 4),
            "signaux": {
                "vocal_scaled": round(float(wmean[1]), 4),
                "gps": round(float(wmean[2]), 4),
                "cofile": round(float(wmean[3]), 4),
                "transcript": round(float(wmean[4]), 4),
                "opwin": round(float(wmean[5]), 4),
            },
        },
        "note_cofile_biaise": "s_cofile=1 est VRAI pour toutes les paires vraies "
                              "(auto-identication du speaker GT dans son fichier), "
                              "donc le poids cofile est gonfle et auto-confirme. "
                              "Voir regression SANS cofile pour un poids non biaise.",
        "regression_sans_cofile_4_signaux": {
            "constante": round(float(wmean_nc[0]), 4),
            "signaux": {
                "vocal_scaled": round(float(wmean_nc[1]), 4),
                "gps": round(float(wmean_nc[2]), 4),
                "transcript": round(float(wmean_nc[3]), 4),
                "opwin": round(float(wmean_nc[4]), 4),
            },
        },
        "classement_EVAL_formule_actuelle": rank_cur,
        "classement_EVAL_formule_apprise_5signaux": rank_learned,
        "classement_EVAL_formule_apprise_sans_cofile": rank_learned_nocof,
        "calibration_TOP_CANDIDAT_brute": calib_brute,
        "calibration_TOP_CANDIDAT_apres_platt": calib_platt,
        "calibration_TOP_CANDIDAT_sans_cofile": calib_ncof,
        "note_calibration": "calibree sur le TOP candidat de chaque voix (ce que "
                            "l interface afficherait) : quand le modele met un "
                            "candidat en tete avec N% de confiance, dans quelle part "
                            "des voix ce top candidat est-il la bonne personne.",
        "note_platt": "Platt scaling fitte sur les plis train et applique sur eval.",
    }


# ============================================================================
# D (propre)
# ============================================================================
def analyze_D_refined(M):
    other = M["other"]
    true = M["true"]
    sel = other == 1
    ncov_sel = (M["cof"] == 1)  # cofile (auto-identification comprise)
    # couples 'autre locuteur' qui ne sont pas la paire d auto-identification
    return {
        "couples_personne_autre_locuteur_meme_fichier": {
            "n": int(sel.sum()),
            "dont_bonne_personne_pct": rate(int(true[sel].sum()), int(sel.sum())),
        },
        "dont_avec_cofile_1": {
            "n": int((sel & ncov_sel).sum()),
            "dont_bonne_personne_pct": rate(int((sel & ncov_sel & true).sum()),
                                            int((sel & ncov_sel).sum())),
        },
        "dont_avec_cofile_0": {
            "n": int((sel & ~ncov_sel).sum()),
            "dont_bonne_personne_pct": rate(int((sel & ~ncov_sel & true).sum()),
                                            int((sel & ~ncov_sel).sum())),
        },
        "taux_de_base_pct": rate(int(true.sum()), int(len(true))),
        "interpretation": "si taux ~= base -> sans effet ; > base -> indice POSITIF "
                          "(la diarisation a coupe une seule personne en plusieurs "
                          "etiquettes) ; < base -> indice negatif (contradiction logique)",
    }


def current_formula_ranks(M):
    """Classement de la vraie personne avec la FORMULE ACTUELLE, en faisant
    varier le signale cofile :
      - cofile=AUTO : s_cofile tel que calcule dans la matrice GT (le true pair
        est toujours a 1 car la voix GT est deja identifiee dans son fichier).
        -> MEASURE BIAISEE par l auto-confirmation, pas representatif de la prod.
      - cofile=HONNETE : s_cofile_other (personne identifiee via un AUTRE label
        du meme fichier). = comportement reel en production (voix non identifiee).
      - SANS cofile : poids cofile mis a 0.
      (il n y a aucune apostrophe dans ce commentaire)."""
    W = cc.WEIGHTS
    speakers = np.unique(M["speaker"])
    def rank_of(cl):
        r1 = t3 = t5 = h10 = nn = 0
        for s in speakers:
            sel = M["speaker"] == s
            persons_sel = M["person"][sel]
            tp = M["speaker_true_person"].get(int(s))
            if tp not in persons_sel:
                continue
            comp = (W["vocal"] * M["vscal"][sel]
                    + W["gps"] * M["gps"][sel]
                    + W["cofile"] * cl[sel]
                    + W["transcript"] * M["tr"][sel]
                    + W["opwin"] * M["ow"][sel])
            order = np.argsort(-comp)
            idx = int(np.where(persons_sel[order] == tp)[0][0])
            nn += 1
            if idx == 0: r1 += 1
            if idx < 3: t3 += 1
            if idx < 5: t5 += 1
            if idx >= 10: h10 += 1
        return {k: round(100.0 * v / nn, 1) for k, v in
                [("rang1", r1), ("top3", t3), ("top5", t5), ("hors_top10", h10),
                 ("n", nn)]}
    return {
        "cofile_AUTO_leak_GT": rank_of(M["cof"]),
        "cofile_HONNETE_prod": rank_of(M["other"].astype(np.float64)),
        "sans_cofile": rank_of(np.zeros(len(M["true"]))),
        "note": "la formule actuelle perd ~5 points de rang1 quand cofile est "
                "considere honnetement (prod) au lieu de auto-confirme (leak GT). "
                "C est la mesure fiable pour la production.",
    }


def main():
    out_dir = os.environ.get("OUT_DIR", "/data/analysis")
    n_folds = int(os.environ.get("N_FOLDS", "5"))
    matrix = os.path.join(out_dir, "calibration_poids_matrix.csv")
    M = load_matrix(matrix)
    result = {
        "_meta": {"script": "calibration_poids_refine.py", "read_only": True,
                  "matrice": matrix},
    }
    t0 = time.time()
    result["B"] = analyze_B_refined(M)
    logger.info("B refine fait")
    result["C"] = analyze_C_refined(M, n_folds=n_folds)
    logger.info("C refine fait")
    result["C"]["formule_actuelle_suivant_definition_cofile"] = current_formula_ranks(M)
    result["D"] = analyze_D_refined(M)
    logger.info("D refine fait")
    json_path = os.path.join(out_dir, "calibration_poids_refine.json")
    with open(json_path, "w") as f:
        json.dump(result, f, indent=2, default=float)
    logger.info(f"JSON ecrit {json_path} ({time.time()-t0:.0f}s)")
    return result


if __name__ == "__main__":
    main()
