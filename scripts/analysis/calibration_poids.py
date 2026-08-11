#!/usr/bin/env python3
"""
calibration_poids.py — Calibration du score composite (ANALYSE LECTURE SEULE).

AUCUNE ecriture en base (transaction READ ONLY, requetes SELECT uniquement).
Ne lance ni compute_candidates.py ni ingest_diar.py.

Reutilise les fonctions et constantes EXACTES de compute_candidates.py
(WEIGHTS, VOCAL_FLOOR, score_gps, score_cofile, score_transcript, score_opwin)
et AnalysisCache + compute_medoid_cascade de analyze_candidate_scores.py
(leave-one-out : exclusion de la voix testee de la reference de sa propre
personne).

Produit (dans OUT_DIR, defaut /data/analysis) :
  1. calibration_poids_matrix.csv : matrice complete enrichie
     speaker_id,person_id,is_true_person,s_vocal,s_vocal_scaled,s_gps,s_cofile,
     s_transcript,s_opwin,s_composite,max_segment_s,total_speech_s,n_segments,
     purity_pct,n_speakers_in_file,person_dossard,s_cofile_other
  2. calibration_poids.json : toutes les tables chiffrees A-E
  3. log stdout

Points analyses :
  A. Valeur de chaque signal pris seul (taux de bonne reponse par valeur/tranche)
  B. Cout du plancher 40% (s_vocal<0.40 vraie personne) : effectifs + classement
     avec/sans plancher
  C. Regression logistique (1/5 signals -> is_true_person), decoupe d evaluation
     PAR VRAIE PERSONNE (groupes), poids, classement avec formule actuelle vs
     apprise, calibration par tranche de probabilite
  D. Contrainte 'meme fichier' : personne deja identifiee comme un AUTRE locuteur
     du meme fichier -> positif, negatif ou sans effet ?
  E. Signaux supplementaires proposes + mesure d'au moins un (n_speakers_in_file)

Usage (dans le container editmind) :
    python /data/analysis/calibration_poids.py
Variables d'env optionnelles :
    OUT_DIR   : repertoire de sortie (defaut /data/analysis)
    N_FOLDS   : nombre de plis pour l'evaluation par personne (defaut 5)
"""

import os
import time
import json
import logging
import sys

import numpy as np

sys.path.insert(0, "/scripts/voice")
import compute_candidates as cc
from analyze_candidate_scores import AnalysisCache, compute_medoid_cascade

from editmind_client import get_connection

# NB : aucune apostrophe dans les commentaires SQL (piege _convert_sql).
# On utilise des requetes parametrees et aucun commentaire a guillemet simple.

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)


def fmt(x):
    return None if x is None else round(float(x), 4)


def rate(n_true, n):
    """Taux de bonne reponse en % (100 = toutes bonnes)."""
    return (round(100.0 * n_true / n, 1) if n else None)


def build_matrix(conn, out_dir):
    start = time.time()
    cache = AnalysisCache(conn)
    speakers = cache.speakers
    persons = cache.persons
    persons_by_id = {p["id"]: p for p in persons}
    logger.info(f"Evaluation de {len(speakers)} speakers x {len(persons)} personnes")

    # ---- Metadata par voix (max_segment_s, n_segments) ------------------ #
    gt_ids = [s["id"] for s in speakers]
    seg_meta = {}
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT speaker_id, MAX(duration_s) AS max_seg, COUNT(*) AS n_seg
            FROM speaker_segments
            WHERE speaker_id = ANY(%s::bigint[])
            GROUP BY speaker_id
            """,
            (gt_ids,),
        )
        for spk_id, max_seg, n_seg in cur.fetchall():
            seg_meta[spk_id] = {
                "max_segment_s": float(max_seg) if max_seg is not None else 0.0,
                "n_segments": int(n_seg),
            }
    finally:
        cur.close()

    # ---- n_speakers_in_file (E) : nb de voix diarisees non-bruit par file - #
    n_spk_file = {}
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT file_id, COUNT(*) AS n
            FROM speakers
            WHERE is_noise = FALSE
            GROUP BY file_id
            """
        )
        for fid, n in cur.fetchall():
            n_spk_file[fid] = int(n)
    finally:
        cur.close()

    # ---- dossard par personne (E) : 1 si presente, sinon 0 -------------- #
    dossard = {}
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT id, CASE WHEN (bib_number IS NOT NULL OR dossard IS NOT NULL)
                            THEN 1 ELSE 0 END AS has_dossard
            FROM persons
            """
        )
        for pid, d in cur.fetchall():
            dossard[pid] = int(d or 0)
    finally:
        cur.close()

    # ---- speaker label par speaker (pour le signal D) ------------------- #
    spk_label = {}
    spk_file = {}
    spk_true = {}
    for s in speakers:
        spk_label[s["id"]] = str(s.get("speaker_label", ""))
        spk_file[s["id"]] = s["file_id"]
        spk_true[s["id"]] = s["person_id"]

    # ---- sortie --------------------------------------------------------- #
    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, "calibration_poids_matrix.csv")
    out_handle = open(csv_path, "w", newline="")

    cols = [
        "speaker_id", "person_id", "is_true_person",
        "s_vocal", "s_vocal_scaled", "s_gps", "s_cofile",
        "s_transcript", "s_opwin", "s_composite",
        "max_segment_s", "total_speech_s", "n_segments",
        "purity_pct", "n_speakers_in_file", "person_dossard", "s_cofile_other",
    ]
    import csv as _csv
    writer = _csv.writer(out_handle)
    writer.writerow(cols)

    # Matrices en memoire (numpy) pour les analyses
    arr_speaker = []
    arr_person = []
    arr_true = []
    arr_vocal = []
    arr_vscal = []
    arr_gps = []
    arr_cof = []
    arr_tr = []
    arr_ow = []
    arr_comp = []
    arr_purity = []
    arr_nspk = []
    arr_dos = []
    arr_other = []
    arr_total_speech = []

    n_pairs = 0
    loo_none = 0

    for i, speaker in enumerate(speakers):
        if i % 100 == 0:
            logger.info(f"Progress {i}/{len(speakers)} ({n_pairs} lignes, {time.time()-start:.0f}s)")
        file_info = cache.files.get(speaker["file_id"], {})
        if not file_info:
            file_info = {}
        meta = seg_meta.get(speaker["id"], {"max_segment_s": 0.0, "n_segments": 0})
        fid = spk_file[speaker["id"]]
        my_label = spk_label[speaker["id"]]
        nspk = n_spk_file.get(fid, 0)
        total_speech = speaker.get("total_speech_s")
        if total_speech is None:
            total_speech = 0.0
        purity = speaker.get("purity")

        # persons deja identifiees dans le MEME fichier via un AUTRE label
        file_other_persons = set()
        for label_key, pid in cache.speaker_person_by_file_label.items():
            if label_key[0] == fid and str(label_key[1]) != my_label:
                file_other_persons.add(pid)

        for person in persons:
            p_id = person["id"]
            centroid = cache.get_centroid_for(person, speaker)
            if centroid is None:
                loo_none += 1
                s_vocal = 0.0
            else:
                s_vocal = cc.cosine_similarity(speaker["embedding"], centroid)

            s_vscal = max(0.0, (s_vocal - cc.VOCAL_FLOOR) / (1.0 - cc.VOCAL_FLOOR))
            s_gps = cc.score_gps(speaker, person, file_info, cache)
            s_cof = cc.score_cofile(speaker, person, cache)
            s_tr = cc.score_transcript(speaker, person, cache, file_info)
            s_ow = cc.score_opwin(speaker, person, cache, file_info)
            s_comp = (
                cc.WEIGHTS["vocal"] * s_vscal
                + cc.WEIGHTS["gps"] * s_gps
                + cc.WEIGHTS["cofile"] * s_cof
                + cc.WEIGHTS["transcript"] * s_tr
                + cc.WEIGHTS["opwin"] * s_ow
            )
            is_true = 1 if p_id == spk_true[speaker["id"]] else 0
            cof_other = 1 if p_id in file_other_persons else 0

            writer.writerow([
                speaker["id"], p_id, is_true,
                f"{s_vocal:.6f}", f"{s_vscal:.6f}", f"{s_gps:.6f}", f"{s_cof:.6f}",
                f"{s_tr:.6f}", f"{s_ow:.6f}", f"{s_comp:.6f}",
                f"{meta['max_segment_s']:.3f}", f"{total_speech:.3f}", meta["n_segments"],
                f"{purity:.4f}" if purity is not None else "",
                nspk, dossard.get(p_id, 0), cof_other,
            ])
            arr_speaker.append(speaker["id"])
            arr_person.append(p_id)
            arr_true.append(is_true)
            arr_vocal.append(s_vocal)
            arr_vscal.append(s_vscal)
            arr_gps.append(s_gps)
            arr_cof.append(s_cof)
            arr_tr.append(s_tr)
            arr_ow.append(s_ow)
            arr_comp.append(s_comp)
            arr_purity.append(purity if purity is not None else 0.0)
            arr_nspk.append(nspk)
            arr_dos.append(dossard.get(p_id, 0))
            arr_other.append(cof_other)
            arr_total_speech.append(total_speech)
            n_pairs += 1

    out_handle.close()
    logger.info(f"Matrice ecrite : {n_pairs} lignes -> {csv_path} ({time.time()-start:.0f}s)")
    logger.info(f"Paires avec centroide LOO None (s_vocal=0) : {loo_none}")

    M = {
        "speaker": np.array(arr_speaker, dtype=np.int64),
        "person": np.array(arr_person, dtype=np.int64),
        "true": np.array(arr_true, dtype=bool),
        "vocal": np.array(arr_vocal, dtype=np.float64),
        "vscal": np.array(arr_vscal, dtype=np.float64),
        "gps": np.array(arr_gps, dtype=np.float64),
        "cof": np.array(arr_cof, dtype=np.float64),
        "tr": np.array(arr_tr, dtype=np.float64),
        "ow": np.array(arr_ow, dtype=np.float64),
        "comp": np.array(arr_comp, dtype=np.float64),
        "purity": np.array(arr_purity, dtype=np.float64),
        "nspk": np.array(arr_nspk, dtype=np.int64),
        "dos": np.array(arr_dos, dtype=np.int64),
        "other": np.array(arr_other, dtype=np.int64),
        "total_speech": np.array(arr_total_speech, dtype=np.float64),
        "spk_true": {spk_true[k]: k for k in spk_true},  # speaker -> true person (invert set)
        "speaker_true_person": {s["id"]: s["person_id"] for s in speakers},
    }
    M["n_speakers"] = len(speakers)
    M["n_persons"] = len(persons)
    M["n_pairs"] = n_pairs
    return M, cache


# ============================================================================
# A. Valeur de chaque signal pris seul
# ============================================================================
def analyze_A(M):
    out = {}
    true = M["true"]
    n_total = len(true)
    base = rate(int(true.sum()), n_total)
    out["taux_de_base"] = base
    out["n_paires"] = n_total

    # binaires : cofile, opwin
    for key, col, label in [("s_cofile", M["cof"], "s_cofile"),
                            ("s_opwin", M["ow"], "s_opwin")]:
        vals = np.unique(col)
        tab = {}
        for v in vals:
            m = col == v
            tab[f"valeur_{int(v)}"] = {
                "effectif": int(m.sum()),
                "taux_bonne_reponse_pct": rate(int(true[m].sum()), int(m.sum())),
            }
        out[key] = {"binaire": tab}

    # continus : gps, transcript, vocal (par tranches)
    bins = [(0.0, 0.0, "egal_0"), (0.0, 0.2, "0_02"), (0.2, 0.4, "02_04"),
            (0.4, 0.6, "04_06"), (0.6, 0.8, "06_08"), (0.8, 1.0, "08_1"),
            (1.0, 1.0, "egal_1")]
    for key, col, label in [("s_gps", M["gps"], "s_gps"),
                            ("s_transcript", M["tr"], "s_transcript"),
                            ("s_vocal", M["vocal"], "s_vocal")]:
        tab = {}
        for lo, hi, name in bins:
            if lo == hi:
                if lo == 0.0:
                    m = (col < 1e-9)
                else:
                    m = (col >= 1.0 - 1e-9)
            else:
                m = (col >= lo) & (col < hi)
            tab[name] = {
                "effectif": int(m.sum()),
                "taux_bonne_reponse_pct": rate(int(true[m].sum()), int(m.sum())),
            }
        out[key] = {"tranches": tab}
    return out


# ============================================================================
# B. Cout du plancher a 40%
# ============================================================================
def analyze_B(M):
    # regroupement par speaker
    speakers = np.unique(M["speaker"])
    floored = {"n_voix_vraie_sous_40": 0, "n_voix_avec_vraie_sous_40_detectee": 0}
    rank_current = {"rang1": 0, "top3": 0, "top5": 0, "hors_top10": 0, "n": 0}
    rank_nofloor = {"rang1": 0, "top3": 0, "top5": 0, "hors_top10": 0, "n": 0}

    # pour chaque voix : vraie personne sous 40 ?
    for spk in speakers:
        sel = M["speaker"] == spk
        true_pid = M["speaker_true_person"][int(spk)]
        true_mask = sel & (M["person"] == true_pid)
        if not true_mask.any():
            continue
        s_true_vocal = float(M["vocal"][true_mask][0])
        if s_true_vocal < 0.40:
            floored["n_voix_vraie_sous_40"] += 1

        # classement COMPOSITE ACTUEL (avec plancher) de la vraie personne
        comp = M["comp"][sel]
        persons_sel = M["person"][sel]
        order = np.argsort(-comp)
        idx = int(np.where(persons_sel[order] == true_pid)[0][0])
        update_rank(rank_current, idx)
        # classement sans plancher : composite recalcul avec vocal brute (pas de max 0)
        vocal_raw = M["vocal"][sel]
        gps = M["gps"][sel]
        cof = M["cof"][sel]
        tr = M["tr"][sel]
        ow = M["ow"][sel]
        comp_nf = (cc.WEIGHTS["vocal"] * vocal_raw
                   + cc.WEIGHTS["gps"] * gps
                   + cc.WEIGHTS["cofile"] * cof
                   + cc.WEIGHTS["transcript"] * tr
                   + cc.WEIGHTS["opwin"] * ow)
        order_nf = np.argsort(-comp_nf)
        idx_nf = int(np.where(persons_sel[order_nf] == true_pid)[0][0])
        update_rank(rank_nofloor, idx_nf)
        floored["n_voix_evaluees"] = floored.get("n_voix_evaluees", 0) + 1

    for d in (rank_current, rank_nofloor):
        n = d["n"]
        if n:
            d["rang1_pct"] = round(100.0 * d["rang1"] / n, 1)
            d["top3_pct"] = round(100.0 * d["top3"] / n, 1)
            d["top5_pct"] = round(100.0 * d["top5"] / n, 1)
            d["hors_top10_pct"] = round(100.0 * d["hors_top10"] / n, 1)
        d.pop("rang1"); d.pop("top3"); d.pop("top5"); d.pop("hors_top10")
    floored.pop("n_voix_vraie_sous_40_detectee", None)
    return {
        "plancher_040": floored,
        "classement_AVEC_plancher": rank_current,
        "classement_SANS_plancher": rank_nofloor,
    }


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


# ============================================================================
# C. Regression logistique (decoupe par VRAIE PERSONNE)
# ============================================================================
def sigmoid(z):
    z = np.clip(z, -500, 500)
    out = np.zeros_like(z)
    pos = z >= 0
    out[pos] = 1.0 / (1.0 + np.exp(-z[pos]))
    out[~pos] = np.exp(z[~pos]) / (1.0 + np.exp(z[~pos]))
    return out


class LogisticReg:
    """Regression logistique codee manuellement (numpy) : decouverte de gradient.
    Modele : P(y=1|x) = sigmoid(b + w1 x1 + ... + w5 x5).
    Entrainement : minimisation du risque logistique avec regularisation L2,
    par descente de gradient mini-batch / full-batch avec momentum."""

    def __init__(self, l2=1e-3, lr=0.05, n_iter=3000, verbose=False):
        self.l2 = l2
        self.lr = lr
        self.n_iter = n_iter
        self.verbose = verbose
        self.w = None  # [b, w1..w5]
        self.feat_names = ["constante", "vocal_scaled", "gps",
                           "cofile", "transcript", "opwin"]

    def fit(self, X, y):
        X = np.asarray(X, dtype=np.float64)
        y = np.asarray(y, dtype=np.float64)
        n, p = X.shape
        # ajoute colonne de constante
        Xb = np.hstack([np.ones((n, 1)), X])
        self.w = np.zeros(p + 1)
        m = Xb
        for it in range(self.n_iter):
            p_est = sigmoid(m.dot(self.w))
            grad = Xb.T.dot(p_est - y)
            # gradient L2 (hors constante)
            grad[1:] += self.l2 * self.w[1:]
            self.w -= self.lr * grad
            if self.verbose and it % 500 == 0:
                logger.info(f"  iter {it} grad_norm={np.linalg.norm(grad):.4f}")
        return self

    def predict_proba(self, X):
        Xb = np.hstack([np.ones((len(X), 1)), np.asarray(X, dtype=np.float64)])
        return sigmoid(Xb.dot(self.w))


def rank_metrics_for(M, score_key, score_override=None):
    """Rang 1/top3/top5 de la vraie personne par voix, score en plus haut meilleur."""
    speakers = np.unique(M["speaker"])
    r = {"rang1": 0, "top3": 0, "top5": 0, "hors_top10": 0, "n": 0}
    for spk in speakers:
        sel = M["speaker"] == spk
        true_pid = M["speaker_true_person"][int(spk)]
        persons_sel = M["person"][sel]
        if true_pid not in persons_sel:
            continue
        if score_override is not None:
            score = score_override[sel]
        else:
            score = M[score_key][sel]
        order = np.argsort(-score)
        idx = int(np.where(persons_sel[order] == true_pid)[0][0])
        update_rank(r, idx)
    for k in ("rang1", "top3", "top5", "hors_top10"):
        if r["n"]:
            r[k] = round(100.0 * r[k] / r["n"], 1)
    return r


def _percentiles(vals):
    v = np.sort(vals)
    return {f"p{p}": (round(float(np.percentile(v, p)), 4) if len(v) else None)
            for p in (5, 25, 50, 75, 95)}


def analyze_C(M, n_folds=5):
    """Regression logistique is_true ~ 5 signaux, groupes par VRAIE PERSONNE.
    Toutes les lignes d'une meme personne d'un meme cote (train OU eval)."""
    X = np.column_stack([
        M["vscal"], M["gps"], M["cof"], M["tr"], M["ow"],
    ])
    y = M["true"].astype(np.float64)

    # groupe par personne : on groupe par la VRAIE personne de la voix
    groups = np.zeros(len(M["true"]), dtype=np.int64)
    for i, spk in enumerate(M["speaker"]):
        groups[i] = M["speaker_true_person"][int(spk)]

    uniq_groups = np.unique(groups)
    np.random.seed(42)
    np.random.shuffle(uniq_groups)

    fold_assign = {}
    for fi, g in enumerate(uniq_groups):
        fold_assign[g] = fi % n_folds

    fold_ids = np.array([fold_assign[g] for g in groups])

    # poids moyenne sur les plis
    weight_sums = np.zeros(6)
    oof_proba = np.zeros(len(y))
    oof_pred = np.zeros(len(y), dtype=bool)

    # classements par voix eval, sur plis
    rank_current_eval = {"rang1": 0, "top3": 0, "top5": 0, "hors_top10": 0, "n": 0}
    rank_learned_eval = {"rang1": 0, "top3": 0, "top5": 0, "hors_top10": 0, "n": 0}

    # pour calibration : accumuler proba et vrais labels sur OOF
    cal_trues = []
    cal_probas = []

    # voix eval par pli pour classement
    speakers = np.unique(M["speaker"])
    spk_group = {int(spk): int(M["speaker_true_person"][int(spk)]) for spk in speakers}

    n_true_total = int(y.sum())

    for fold in range(n_folds):
        train_mask = fold_ids != fold
        eval_mask = fold_ids == fold
        lr = LogisticReg(l2=1e-3, lr=0.05, n_iter=3000)
        lr.fit(X[train_mask], y[train_mask])
        weight_sums += lr.w
        p = lr.predict_proba(X[eval_mask])
        oof_proba[eval_mask] = p
        oof_pred[eval_mask] = p >= 0.5
        cal_probas.append(p)
        cal_trues.append(y[eval_mask])

        # classement par voix eval (prediction du modele eval)
        eval_speakers = [s for s in speakers if spk_group[int(s)] in
                         set(int(g) for g in uniq_groups if fold_assign[g] == fold)]
        eval_speaker_set = set(eval_speakers)
        spk_idx = {}
        for i, spk in enumerate(M["speaker"]):
            if int(spk) in eval_speaker_set:
                spk_idx.setdefault(int(spk), []).append(i)
        for spk, idxs in spk_idx.items():
            true_pid = M["speaker_true_person"][spk]
            persons_sel = M["person"][idxs]
            if true_pid not in persons_sel:
                continue
            # classement modele appris
            scp = oof_proba[idxs]
            order = np.argsort(-scp)
            idx_r = int(np.where(persons_sel[order] == true_pid)[0][0])
            update_rank(rank_learned_eval, idx_r)
            # classement composite actuel
            scc = M["comp"][idxs]
            order_c = np.argsort(-scc)
            idx_c = int(np.where(persons_sel[order_c] == true_pid)[0][0])
            update_rank(rank_current_eval, idx_c)

    weights_avg = weight_sums / n_folds

    # ---- poids normalises pour comparaison (somme absolue des 5 = 1) ----- #
    w5 = weights_avg[1:]
    # ponderation relative vs poids actuels (0.70 etc)
    ratio_current = {
        "vocal": cc.WEIGHTS["vocal"],
        "gps": cc.WEIGHTS["gps"],
        "cofile": cc.WEIGHTS["cofile"],
        "transcript": cc.WEIGHTS["transcript"],
        "opwin": cc.WEIGHTS["opwin"],
    }

    # ---- calibration par tranche de probabilite ------------------------- #
    cal_probas_all = np.concatenate(cal_probas)
    cal_trues_all = np.concatenate(cal_trues)
    cal_tab = []
    for lo_i in range(10):
        lo = lo_i / 10.0
        hi = lo + 0.10
        m = (cal_probas_all >= lo) & (cal_probas_all < hi)
        if not m.any():
            continue
        n = int(m.sum())
        obs = rate(int(cal_trues_all[m].sum()), n)
        cal_tab.append({
            "tranche_pct": f"{int(lo*100)}-{int(hi*100)}",
            "effectif": n,
            "prob_moyenne_pct": round(100.0 * float(cal_probas_all[m].mean()), 1),
            "taux_reel_pct": obs,
        })

    for d in (rank_current_eval, rank_learned_eval):
        n = d["n"]
        if n:
            for k in ("rang1", "top3", "top5", "hors_top10"):
                d[k] = round(100.0 * d[k] / n, 1)
        else:
            for k in ("rang1", "top3", "top5", "hors_top10"):
                d[k] = None
    for d in (rank_learned_eval, rank_current_eval):
        d.setdefault("n")

    return {
        "methode": "descente de gradient (numpy, pas de scikit-learn dans le container)",
        "n_folds": n_folds,
        "decoupe": "groupes par VRAIE PERSONNE de la voix — toutes les lignes "
                   "d une meme personne du meme cote (train ou eval)",
        "n_paires_train_total": int((fold_ids != 0).sum()) * (n_folds - 1) // n_folds,
        "n_lignes": len(y),
        "n_vraies_positives": n_true_total,
        "regression": {
            "constante": round(float(weights_avg[0]), 4),
            "signaux": {
                "vocal_scaled": round(float(weights_avg[1]), 4),
                "gps": round(float(weights_avg[2]), 4),
                "cofile": round(float(weights_avg[3]), 4),
                "transcript": round(float(weights_avg[4]), 4),
                "opwin": round(float(weights_avg[5]), 4),
            },
            "poids_actuels": ratio_current,
            "note": "coeffs bruts du modele logistique (non normalises). "
                    "Comparaison de classement sur eval ci-apres.",
        },
        "classement_EVAL_formule_actuelle": rank_current_eval,
        "classement_EVAL_formule_apprise": rank_learned_eval,
        "calibration": cal_tab,
        "note_calibration": "quand la regression annonce N% devrait approcher N% reel",
    }


# ============================================================================
# D. Contrainte meme fichier (personne deja identifiee comme un autre locuteur)
# ============================================================================
def analyze_D(M):
    other = M["other"]
    true = M["true"]
    sel = other == 1
    n = int(sel.sum())
    if n == 0:
        return {"note": "aucun couple dans ce cas"}
    return {
        "n_couples": n,
        "taux_bonne_reponse_pct": rate(int(true[sel].sum()), n),
        "taux_de_base_pct": rate(int(true.sum()), int(len(true))),
        "conclusion": ("a comparer avec le taux de base pour decider positif/negatif/"
                       "sans effet"),
    }


# ============================================================================
# E. Signaux supplementaires
# ============================================================================
def analyze_E(M):
    out = {}
    out["propositions"] = {
        "n_speakers_in_file": "nb de voix diarisees non-bruit dans le fichier "
                              "(mesure : voici le taux par plafond de voix)",
        "purity_pct": "purete de l embedding de la voix (confiance voix) "
                      "(mesure deja en A via s_vocal, la on regarde l effet sur classement)",
        "total_speech_s": "duree de parole totale de la voix (indicateur de confiance) "
                          "(colonne deja presente dans la matrice)",
        "person_dossard": "la personne a-t-elle un dossard (prior : participant actif) "
                          "(binaire par personne, constant par personne ; mesure donnee)",
    }

    # ---- mesure du signal n_speakers_in_file : taux par fourchette ----------
    true = M["true"]
    edges = [0, 1, 2, 3, 5, 8, 12, 20, 50, 10 ** 9]
    nspk = M["nspk"]
    tab = {}
    for i in range(len(edges) - 1):
        lo = edges[i]
        hi = edges[i + 1]
        if hi == 10 ** 9:
            m = nspk > lo
            label = f"plus_de_{lo}"
        else:
            m = (nspk > lo) & (nspk <= hi)
            label = f"{lo+1}_a_{hi}"
        tab[label] = {
            "effectif": int(m.sum()),
            "taux_bonne_reponse_pct": rate(int(true[m].sum()), int(m.sum())),
        }
    out["mesure_n_speakers_in_file"] = tab

    # ---- dossard : effet discriminant pur ? par personne, constant ----------
    dos = M["dos"]
    m1 = dos == 1
    m0 = dos == 0
    out["mesure_dossard"] = {
        "personne_avec_dossard": {
            "n_paires": int(m1.sum()),
            "taux_bonne_reponse_pct": rate(int(true[m1].sum()), int(m1.sum())),
        },
        "personne_sans_dossard": {
            "n_paires": int(m0.sum()),
            "taux_bonne_reponse_pct": rate(int(true[m0].sum()), int(m0.sum())),
        },
        "note": "constant par personne -> ne change pas le classement intra-voix, "
                "mais agit comme prior de brute (peut servir de seuil)",
    }

    # ---- purity : classement vocal selon qu on filtre sur purity? -----------
    # on mesure : parmi les voix de haute purete, le classement vocal de la vraie
    # personne est-il meilleur ?
    speakers = np.unique(M["speaker"])
    purity_ge80 = []
    purity_lt80 = []
    for spk in speakers:
        sel = M["speaker"] == spk
        p = float(M["purity"][sel][0])
        true_pid = M["speaker_true_person"][int(spk)]
        persons_sel = M["person"][sel]
        if true_pid not in persons_sel:
            continue
        vocal = M["vocal"][sel]
        order = np.argsort(-vocal)
        idx = int(np.where(persons_sel[order] == true_pid)[0][0])
        bucket = purity_ge80 if p >= 80 else purity_lt80
        bucket.append((idx, p))
    def summarize(bucket):
        if not bucket:
            return {"n": 0}
        idxs = [b[0] for b in bucket]
        return {
            "n": len(idxs),
            "rang1_pct": round(100.0 * sum(1 for i in idxs if i == 0) / len(idxs), 1),
            "top3_pct": round(100.0 * sum(1 for i in idxs if i < 3) / len(idxs), 1),
            "mediane_rang": round(float(np.median(idxs)), 1),
        }
    out["mesure_purity"] = {
        "voix_purete_ge80": summarize(purity_ge80),
        "voix_purete_lt80": summarize(purity_lt80),
    }
    return out


# ============================================================================
# main
# ============================================================================
def main():
    import argparse
    out_dir = os.environ.get("OUT_DIR", "/data/analysis")
    n_folds = int(os.environ.get("N_FOLDS", "5"))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=out_dir)
    parser.add_argument("--n-folds", type=int, default=n_folds)
    parser.add_argument("--host", default=None)
    args = parser.parse_args()

    t0 = time.time()
    conn = get_connection(host=args.host)._conn
    logger.info("Connecte (transaction READ ONLY)")
    cur = conn.cursor()
    cur.execute("SET TRANSACTION READ ONLY")
    cur.close()
    try:
        M, cache = build_matrix(conn, args.out_dir)
        result = {"_meta": {
            "script": "calibration_poids.py",
            "read_only": True,
            "n_pairs": M["n_pairs"],
            "n_speakers": M["n_speakers"],
            "n_persons": M["n_persons"],
            "duree_construction_s": round(time.time() - t0, 1),
        }}
        result["A"] = analyze_A(M)
        logger.info("A fait")
        result["B"] = analyze_B(M)
        logger.info("B fait")
        result["C"] = analyze_C(M, n_folds=args.n_folds)
        logger.info("C fait")
        result["D"] = analyze_D(M)
        logger.info("D fait")
        result["E"] = analyze_E(M)
        logger.info("E fait")

        json_path = os.path.join(args.out_dir, "calibration_poids.json")
        with open(json_path, "w") as f:
            json.dump(result, f, indent=2, default=float)
        logger.info(f"JSON ecrit : {json_path} ({time.time()-t0:.0f}s)")
    finally:
        try:
            conn.commit()
        except Exception:
            pass
        conn.close()
    return result


if __name__ == "__main__":
    main()
