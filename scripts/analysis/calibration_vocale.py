#!/usr/bin/env python3
"""
calibration_vocale.py — Calibration statistique des seuils de ressemblance vocale.

LECTURE SEULE. AUCUNE écriture en base (aucun UPDATE/INSERT/DELETE/TRUNCATE).
Produit deux fichiers :
  1. calibration_vocale.json   : toutes les tables chiffrées (livrable principal)
  2. calibration_vocale.csv    : la matrice complète paire voix x personne

Toutes les requêtes SQL sont des SELECT ; la connexion est fermée en fin de
script. Le score composite reproduit fidèlement la FORMULE DE PRODUCTION
(WEIGHTS de compute_candidates.py), les 5 signaux inclus.

Méthodologie (résumée, cf. rapport) :
  - Vérité terrain : speakers avec person_id NOT NULL, NOT is_noise,
    acoustic_embedding NOT NULL (≈ 2738 voix / 88 personnes).
  - Personnes de référence : persons.voice_centroid NOT NULL (≈ 92).
  - Pour chaque paire (voix S, personne P) :
       * si P est la vraie personne de S -> similarité au centroïde
         leave-one-out (médoid + cascade de pureté, excluant S) ;
       * sinon -> similarité au voice_centroid stocké.
  - s_vocal = similarité cosinus ; s_composite = formule de production
    calquée sur compute_candidates (0.70*vocal_scaled + 0.10*gps +
    0.10*cofile + 0.05*transcript + 0.05*opwin, vocal_scaled à partir du
    floor 0.40).
  - 5 populations : toutes les voix, plus longue prise >= 5 s, >= 10 s,
    >= 20 s, >= 30 s. "Plus longue prise" = MAX(speaker_segments.duration_s)
    de la voix (empreinte agrégée, pas d'empreinte par prise individuelle).

Anti-fuite (leave-one-out) : reproduction fidèle de compute_person_medoid_centroid
(medoid + cascade 70/50/0 target 3, selfie inclus, purity du selfie = 100),
SANS la requête UPDATE — même logique que scripts/voice/analyze_candidate_scores.py.

Usage (dans le container editmind) :
    python /data/analysis/calibration_vocale.py
Variables d'env optionnelles :
    OUT_DIR   : répertoire de sortie (défaut /data/analysis)
    MAX_SPKR  : limite speakers (débogage)
"""

import os
import sys
import time
import json
import logging
import statistics

import numpy as np

sys.path.insert(0, "/scripts/voice")
import compute_candidates as cc
from analyze_candidate_scores import AnalysisCache, compute_medoid_cascade

from editmind_client import get_connection

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

CASCADE_SEUILS = (70.0, 50.0, 0.0)
TARGET = 3

POPULATIONS = [
    {"key": "toutes", "label": "toutes les voix", "min_seg_s": 0.0},
    {"key": "ge5s", "label": "plus longue prise >= 5 s", "min_seg_s": 5.0},
    {"key": "ge10s", "label": "plus longue prise >= 10 s", "min_seg_s": 10.0},
    {"key": "ge20s", "label": "plus longue prise >= 20 s", "min_seg_s": 20.0},
    {"key": "ge30s", "label": "plus longue prise >= 30 s", "min_seg_s": 30.0},
]

BIN_START = 0.30
BIN_END = 1.00
BIN_WIDTH = 0.02


def percentile_sorted(sorted_arr, p):
    """Percentile (0-100) d'un tableau numpy trié. Retourne None si vide."""
    n = len(sorted_arr)
    if n == 0:
        return None
    k = (n - 1) * (p / 100.0)
    lo = int(np.floor(k))
    hi = int(np.ceil(k))
    if lo == hi:
        return float(sorted_arr[lo])
    return float(sorted_arr[lo] * (hi - k) + sorted_arr[hi] * (k - lo))


def run(conn, out_dir):
    start = time.time()

    # ------------------------------------------------------------------ #
    # 0. Cache (réutilise AnalysisCache de analyze_candidate_scores :     #
    #    charge vérité terrain, personnes, fichiers, GPS, transcript,     #
    #    et construit person_refs pour le leave-one-out).                 #
    # ------------------------------------------------------------------ #
    cache = AnalysisCache(conn)
    speakers = cache.speakers
    logger.info(f"Speakers vérité terrain: {len(speakers)}")
    persons = cache.persons
    logger.info(f"Personnes avec voice_centroid: {len(persons)}")

    max_speakers = os.environ.get("MAX_SPKR")
    if max_speakers:
        speakers = speakers[: int(max_speakers)]
        logger.info(f"MAX_SPKR={max_speakers}")

    # ------------------------------------------------------------------ #
    # 1. Métadonnées segments par voix (lecture seule)                    #
    #    max_segment_s + n_segments pour CHAQUE voix de la vérité terrain #
    # ------------------------------------------------------------------ #
    gt_ids = [s["id"] for s in speakers]
    seg_meta = {}
    cur = conn.cursor()
    try:
        # GROUP BY sur la table segmentée ; aucune apostrophe dans le SQL
        # (evite le bug _convert_sql sur les commentaires --)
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
    logger.info(f"Métadonnées segments chargées pour {len(seg_meta)} voix")

    persons_by_id = {p["id"]: p for p in persons}
    logger.info(f"Évaluation de {len(speakers)} voices x {len(persons)} personnes")

    os.makedirs(out_dir, exist_ok=True)
    csv_path = os.path.join(out_dir, "calibration_vocale.csv")
    out_handle = open(csv_path, "w", newline="")
    writer = None
    import csv as _csv
    writer = _csv.writer(out_handle)
    writer.writerow([
        "speaker_id", "person_id", "is_true_person",
        "s_vocal", "s_composite", "max_segment_s", "total_speech_s", "n_segments",
    ])

    # Matrice en mémoire pour l'analyse
    rows = []
    n_pairs = 0
    loo_none_count = 0

    for i, speaker in enumerate(speakers):
        if i % 100 == 0:
            logger.info(
                f"Progress {i}/{len(speakers)} speakers "
                f"({n_pairs} lignes, {time.time()-start:.0f}s)"
            )
        file_info = cache.files.get(speaker["file_id"], {})
        if not file_info:
            file_info = {}
        meta = seg_meta.get(speaker["id"], {"max_segment_s": 0.0, "n_segments": 0})

        for person in persons:
            p_id = person["id"]
            centroid = cache.get_centroid_for(person, speaker)
            if centroid is None:
                loo_none_count += 1
                s_vocal = 0.0
            else:
                s_vocal = cc.cosine_similarity(speaker["embedding"], centroid)

            # Formule de production (fidèle compute_candidates)
            s_vocal_scaled = max(0.0, (s_vocal - cc.VOCAL_FLOOR) / (1.0 - cc.VOCAL_FLOOR))
            s_gps = cc.score_gps(speaker, person, file_info, cache)
            s_cofile = cc.score_cofile(speaker, person, cache)
            s_transcript = cc.score_transcript(speaker, person, cache, file_info)
            s_opwin = cc.score_opwin(speaker, person, cache, file_info)
            s_composite = (
                cc.WEIGHTS["vocal"] * s_vocal_scaled
                + cc.WEIGHTS["gps"] * s_gps
                + cc.WEIGHTS["cofile"] * s_cofile
                + cc.WEIGHTS["transcript"] * s_transcript
                + cc.WEIGHTS["opwin"] * s_opwin
            )

            is_true = 1 if p_id == speaker["person_id"] else 0
            writer.writerow([
                speaker["id"], p_id, is_true,
                f"{s_vocal:.6f}", f"{s_composite:.6f}",
                f"{meta['max_segment_s']:.3f}",
                f"{speaker['total_speech_s'] if speaker.get('total_speech_s') is not None else 0.0:.3f}",
                meta["n_segments"],
            ])
            rows.append({
                "speaker_id": speaker["id"],
                "person_id": p_id,
                "person_true": speaker["person_id"],
                "is_true": is_true,
                "s_vocal": s_vocal,
                "s_composite": s_composite,
                "max_segment_s": meta["max_segment_s"],
            })
            n_pairs += 1

    out_handle.close()
    logger.info(f"Matrice écrite: {n_pairs} lignes -> {csv_path} ({time.time()-start:.0f}s)")
    logger.info(f"Paires dont le centroïde LOO était None (s_vocal=0): {loo_none_count}")

    # ---------------------------------------------------------------- #
    # Analyse hors matrice                                             #
    # ---------------------------------------------------------------- #
    result = analyze_matrix(rows, persons)
    result["_meta"] = {
        "n_gt_speakers": len(speakers),
        "n_persons": len(persons),
        "n_pairs_total": n_pairs,
        "loo_none_pairs": loo_none_count,
        "n_gt_voices_with_segments": len(seg_meta),
        "script": "calibration_vocale.py",
        "read_only": True,
    }

    # ------------------------------------------------------------------ #
    # E. Charge de travail sur les voix ENCORE NON IDENTIFIÉES           #
    # ------------------------------------------------------------------ #
    load = compute_unidentified_load(conn, result["B"])
    result["E"] = load

    json_path = os.path.join(out_dir, "calibration_vocale.json")
    with open(json_path, "w") as f:
        json.dump(result, f, indent=2, default=float)
    logger.info(f"JSON écrit: {json_path}")
    return result


def analyze_matrix(rows, persons):
    s_vocal = np.array([r["s_vocal"] for r in rows], dtype=np.float64)
    is_true = np.array([r["is_true"] for r in rows], dtype=bool)
    max_seg = np.array([r["max_segment_s"] for r in rows], dtype=np.float64)
    s_composite = np.array([r["s_composite"] for r in rows], dtype=np.float64)
    speaker_ids = np.array([r["speaker_id"] for r in rows])
    person_ids = np.array([r["person_id"] for r in rows])

    result = {}
    result["B"] = {}
    result["C"] = {}
    result["D"] = {}

    for pop in POPULATIONS:
        key = pop["key"]
        mask = max_seg >= pop["min_seg_s"]
        n_voices = len(np.unique(speaker_ids[mask]))
        n_pairs_pop = int(mask.sum())
        n_true_pop = int(is_true[mask].sum())
        logger.info(
            f"[{pop['label']}] voix={n_voices} paires={n_pairs_pop} "
            f"paires 'même personne'={n_true_pop}"
        )

        sub_vocal = s_vocal[mask]
        sub_true = is_true[mask]

        # ------------------------- B ------------------------- #
        b = build_calibration(sub_vocal, sub_true)
        b["effectif_paires"] = n_pairs_pop
        b["n_voices"] = n_voices
        b["n_paires_meme_personne"] = n_true_pop
        result["B"][key] = b

        # ------------------------- C ------------------------- #
        true_scores = sub_vocal[sub_true]
        diff_scores = sub_vocal[~sub_true]
        true_sort = np.sort(true_scores) if len(true_scores) else np.array([])
        diff_sort = np.sort(diff_scores) if len(diff_scores) else np.array([])
        c = {
            "meme_personne": {
                "n": int(len(true_sort)),
                "percentiles": {
                    f"p{p}": percentile_sorted(true_sort, p)
                    for p in (5, 25, 50, 75, 95)
                },
            },
            "personnes_differentes": {
                "n": int(len(diff_sort)),
                "percentiles": {
                    f"p{p}": percentile_sorted(diff_sort, p)
                    for p in (5, 25, 50, 75, 95)
                },
            },
        }
        p5_true = c["meme_personne"]["percentiles"]["p5"]
        p95_diff = c["personnes_differentes"]["percentiles"]["p95"]
        c["zone_recouvrement"] = {
            "debut_5eme_centile_meme_personne": p5_true,
            "fin_95eme_centile_differentes": p95_diff,
            "largeur": (p95_diff - p5_true) if (p95_diff is not None and p5_true is not None) else None,
        }
        result["C"][key] = c

        # ------------------------- D ------------------------- #
        d = build_ranking_comparison(rows, mask, n_voices)
        result["D"][key] = d

    # Nombre de paires 'absurdes' : s_vocal<=0 mais s_composite>0.10
    absurd = int(((s_vocal <= 0.0) & (s_composite > 0.10)).sum())
    result["D"]["paires_s_vocal_le_0_s_composite_gt_10"] = absurd
    return result


def build_calibration(sub_vocal, sub_true):
    """Tableau par tranches de 0.02 de [0.30, 1.00] + cumulés 'au-dessus'."""
    n = len(sub_vocal)
    if n == 0:
        return {"nbins": [], "cumul_above": [], "seuil_haut_98": None, "seuil_bas_25": None}

    bins = []
    t = BIN_START
    while t < BIN_END:
        lo = t
        hi = t + BIN_WIDTH
        in_bin = (sub_vocal >= lo) & (sub_vocal < hi)
        c = int(in_bin.sum())
        c_true = int((in_bin & sub_true).sum())
        bins.append({
            "debut": round(lo, 2),
            "fin": round(hi, 2),
            "paires": c,
            "meme_personne": c_true,
            "taux_bonne_reponse": (c_true / c) if c else None,
        })
        t += BIN_WIDTH
    # dernière tranche incluant 1.00 exact
    in_bin = (sub_vocal >= BIN_END)
    c = int(in_bin.sum())
    c_true = int((in_bin & sub_true).sum())
    bins.append({
        "debut": round(BIN_END, 2),
        "fin": round(BIN_END, 2),
        "paires": c,
        "meme_personne": c_true,
        "taux_bonne_reponse": (c_true / c) if c else None,
    })

    # Cumulé 'au-dessus de ce seuil' : seuils décroissants de 1.00 à 0.30
    cumul = []
    t = 1.00
    while t >= BIN_START - 1e-9:
        above = sub_vocal >= (t - 1e-9)
        c = int(above.sum())
        c_true = int((above & sub_true).sum())
        cumul.append({
            "seuil": round(t, 2),
            "paires": c,
            "meme_personne": c_true,
            "taux_bonne_reponse": (c_true / c) if c else None,
        })
        t -= BIN_WIDTH

    # Les DEUX seuils se lisent sur le cumulé "au-dessus de ce seuil"
    # (la mission le précise : "même chose en cumulé au-dessus de ce seuil,
    # c'est ce qui donne les deux seuils demandés").
    #
    # Seuil haut : PLUS BAS seuil tel que le taux cumulé "au-dessus" >= 0.98.
    # cumul est trié par seuil DÉCROISSANT (1.00 -> 0.30). En ordre croissant,
    # le premier seuil qui atteint 98% est le plus bas qui satisfait la règle.
    seuil_haut = None
    for row in cumul[::-1]:  # seuil croissant
        if row["taux_bonne_reponse"] is not None and row["taux_bonne_reponse"] >= 0.98:
            seuil_haut = row["seuil"]
            break

    # Seuil bas : seuil tel qu'EN DESSOUS de lui le taux tombe sous 0.25.
    # Soit le plus hAUT seuil dont le taux cumulé "au-dessus" reste >= 0.25 :
    # en dessous de ce seuil, proposer une voix a >75% de chances d'être
    # quelqu'un d'autre -> inutile. cumul décroissant : parcourir du haut vers
    # le bas, retenir le dernier seuil encore >= 0.25.
    seuil_bas = None
    for row in cumul:  # seuil décroissant (1.00 -> 0.30)
        t = row["taux_bonne_reponse"]
        if t is None:  # tranche vide en haut (0 paires) : on continue
            continue
        if t >= 0.25:
            seuil_bas = row["seuil"]
        else:
            break

    return {
        "nbins": bins,
        "cumul_above": cumul,
        "seuil_haut_98": seuil_haut,
        "seuil_bas_25": seuil_bas,
    }


def build_ranking_comparison(rows, mask, n_voices):
    """Ranking par s_composite vs s_vocal de la vraie personne, pour chaque voix."""
    # Grouper par speaker
    by_speaker = {}
    for idx in np.where(mask)[0]:
        r = rows[idx]
        by_speaker.setdefault(r["speaker_id"], []).append(r)

    comp_rank1 = comp_top3 = comp_top5 = comp_out10 = 0
    vocal_rank1 = vocal_top3 = vocal_top5 = vocal_out10 = 0
    n_voices_eval = 0
    n_missing_true = 0

    for spk_id, pairs in by_speaker.items():
        true_pid = pairs[0]["person_true"]
        # La voix "vraie" doit être parmi les paires évaluées (sa personne a un centroïde)
        true_pair = [p for p in pairs if p["person_id"] == true_pid]
        if not true_pair:
            n_missing_true += 1
            continue
        # Classement composite (décroissant)
        by_comp = sorted(pairs, key=lambda p: p["s_composite"], reverse=True)
        # Classement vocal (décroissant)
        by_vocal = sorted(pairs, key=lambda p: p["s_vocal"], reverse=True)
        idx_comp = next(i for i, p in enumerate(by_comp) if p["person_id"] == true_pid)
        idx_vocal = next(i for i, p in enumerate(by_vocal) if p["person_id"] == true_pid)
        n_voices_eval += 1

        if idx_comp == 0:
            comp_rank1 += 1
        if idx_comp < 3:
            comp_top3 += 1
        if idx_comp < 5:
            comp_top5 += 1
        if idx_comp >= 10:
            comp_out10 += 1

        if idx_vocal == 0:
            vocal_rank1 += 1
        if idx_vocal < 3:
            vocal_top3 += 1
        if idx_vocal < 5:
            vocal_top5 += 1
        if idx_vocal >= 10:
            vocal_out10 += 1

    return {
        "n_voix_evaluees": n_voices_eval,
        "composite": {
            "rang1": round(comp_rank1 / n_voices_eval, 4),
            "top3": round(comp_top3 / n_voices_eval, 4),
            "top5": round(comp_top5 / n_voices_eval, 4),
            "hors_top10": round(comp_out10 / n_voices_eval, 4),
        },
        "vocal_seul": {
            "rang1": round(vocal_rank1 / n_voices_eval, 4),
            "top3": round(vocal_top3 / n_voices_eval, 4),
            "top5": round(vocal_top5 / n_voices_eval, 4),
            "hors_top10": round(vocal_out10 / n_voices_eval, 4),
        },
    }


def compute_unidentified_load(conn, result_B):
    """E. Charge de travail : voix person_id IS NULL, contre les centroïdes stockés
    (sans leave-one-out : ces voix n'appartiennent à aucune personne de référence).
    Applique les seuils haut/bas trouvés en B pour les populations 'toutes' et
    'ge10s'."""
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, file_id, acoustic_embedding::text AS emb_text, total_speech_s
        FROM speakers
        WHERE person_id IS NULL AND is_noise = FALSE AND acoustic_embedding IS NOT NULL
        ORDER BY id
        """
    )
    unid = cur.fetchall()
    cur.close()
    if not unid:
        return {"n_unidentified": 0, "note": "aucune voix non identifiée"}

    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, voice_centroid::text AS cent
        FROM persons
        WHERE voice_centroid IS NOT NULL
        ORDER BY id
        """
    )
    person_cent = cur.fetchall()
    cur.close()
    centroids = [(pid, cc.parse_vector(c)) for (pid, c) in person_cent]
    centroids = [(pid, c) for (pid, c) in centroids if c is not None]

    result_rows = []
    for spk_id, file_id, emb_str, total_s in unid:
        emb = cc.parse_vector(emb_str)
        if emb is None:
            continue
        best = 0.0
        for pid, c in centroids:
            s = cc.cosine_similarity(emb, c)
            if s > best:
                best = s
        result_rows.append((spk_id, best))

    best_scores = np.array([r[1] for r in result_rows], dtype=np.float64)

    def summarize(pop_key):
        high = result_B[pop_key]["seuil_haut_98"]
        low = result_B[pop_key]["seuil_bas_25"]
        out = {"seuil_haut": high, "seuil_bas": low}
        if high is None or low is None:
            out.update({
                "auto_au_dessus_du_seuil_haut": None,
                "entre_bas_et_haut": None,
                "note": "seuils non conclusifs pour cette population",
            })
            return out
        auto = int((best_scores >= high).sum())
        between = int(((best_scores >= low) & (best_scores < high)).sum())
        out.update({
            "auto_au_dessus_du_seuil_haut": auto,
            "entre_bas_et_haut": between,
            "sans_candidate_au_dessus_du_bas": int((best_scores < low).sum()),
        })
        return out

    return {
        "n_unidentified": len(unid),
        "n_computed": len(result_rows),
        "pop_toutes": summarize("toutes"),
        "pop_ge10s": summarize("ge10s"),
        "rows": [{"speaker_id": r[0], "max_s_vocal": r[1]} for r in result_rows],
    }


def main():
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out-dir", default=os.environ.get("OUT_DIR", "/data/analysis"))
    parser.add_argument("--host", default=None)
    args = parser.parse_args()

    conn = get_connection(host=args.host)._conn
    logger.info("Connexion à la base OK (lecture seule)")
    # Active la transaction READ ONLY dès la première requête, puis la COMMIT
    # seulement à la toute fin. Garantie renforcée : toute tentative d'écriture
    # (UPDATE/INSERT/DELETE/TRUNCATE) échouerait avec "cannot execute ... in a
    # read-only transaction". Les requêtes ne sont que des SELECT.
    cur = conn.cursor()
    cur.execute("SET TRANSACTION READ ONLY")
    cur.close()
    try:
        run(conn, args.out_dir)
        conn.commit()
    finally:
        conn.close()
        logger.info("Done")


if __name__ == "__main__":
    main()
