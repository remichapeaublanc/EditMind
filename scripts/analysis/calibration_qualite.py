#!/usr/bin/env python3
"""
calibration_qualite.py — Effet du nettoyage de la référence sur la séparation vocale.

LECTURE SEULE. AUCUNE écriture en base (aucun UPDATE/INSERT/DELETE/TRUNCATE).
Produit un seul fichier : calibration_qualite.json

Question : la séparation s'améliore-t-elle quand on filtre AUSSI les voix de
RÉFÉRENCE (pas seulement les voix testées) ?

Grille : duree_unitaire (plus longue prise, MAX(speaker_segments.duration_s))
      >= {0, 5, 10, 20}  croisé avec  duree_cumulee (speakers.total_speech_s)
      >= {0, 10, 30, 60}   ->  16 combinaisons.

Pour CHAQUE combinaison, le filtre de qualité est appliqué AUX DEUX CÔTÉS :
  - voix testées = celles qui passent le filtre ;
  - référence de chaque personne = construite uniquement sur SES voix qui
    passent le filtre (le leave-one-out est toujours appliqué en plus quand la
    voix testée appartient à la personne : on exclut la voix testée de la
    référence de sa propre personne, comme compute_person_medoid_centroid).

Trois mesures par combinaison :
  1. Effectifs : voix testées, personnes ayant encore une référence,
     comparaisons, comparaisons même-personne.
  2. Séparation : percentiles 5/25/50/75/95 de s_vocal, séparément pour les
     paires même-personne et personnes-différentes, plus la largeur du
     recouvrement = p95(différentes) - p5(mêmes). (Négatif = plus de recouvrement.)
  3. Les deux seuils sur le cumulé au-dessus (tranches 0.02) : le plus bas
     seuil où le taux de bonne réponse atteint 98 %, et celui sous lequel il
     tombe sous 25 %. Même méthode que calibration_vocale.py.

Combinaison marquée NON CONCLUSIVE si < 200 comparaisons même-personne ou
< 20 personnes avec référence (seuil non fourni dans ce cas).

Comparaison décisive (nettoyage de la référence isolé) pour DEUX combinaisons
(U>=10 & C>=30, et U>=5 & C>=10) :
  (a) référence sur TOUTES les voix de la personne ;
  (b) référence sur SEULES les voix qui passent le filtre.
  Dans les deux cas on teste EXACTEMENT les mêmes voix (celles qui passent le
  filtre). La différence (a)-(b) isole l'effet du nettoyage de la référence.

Coût de couverture : pour chaque combinaison, nombre de personnes qui perdent
toute voix de référence, et nombre qui n'en gardent qu'une seule.

Toutes les requêtes SQL sont des SELECT. Anti-piège _convert_sql : AUCUNE
apostrophe dans les commentaires SQL.
"""

import os
import sys
import time
import json
import logging

import numpy as np

sys.path.insert(0, "/scripts/voice")
import compute_candidates as cc
from analyze_candidate_scores import compute_medoid_cascade

from editmind_client import get_connection

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger(__name__)

GRID_UNIT = [0, 5, 10, 20]
GRID_CUM = [0, 10, 30, 60]

CASCADE_SEUILS = (70.0, 50.0, 0.0)
TARGET = 3

BIN_START = 0.30
BIN_END = 1.00
BIN_WIDTH = 0.02

# Seuils de conclusivité
MIN_SAME_COMP = 200
MIN_PERSONS_WITH_REF = 20


def percentile_sorted(sorted_arr, p):
    """Percentile (0-100) d'un tableau numpy trié. None si vide."""
    n = len(sorted_arr)
    if n == 0:
        return None
    k = (n - 1) * (p / 100.0)
    lo = int(np.floor(k))
    hi = int(np.ceil(k))
    if lo == hi:
        return float(sorted_arr[lo])
    return float(sorted_arr[lo] * (hi - k) + sorted_arr[hi] * (k - lo))


def load_ground_truth(conn):
    """Speakers identifiés (vérité terrain) avec durée et pureté."""
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, file_id, person_id, total_speech_s, purity_pct,
               acoustic_embedding::text AS emb
        FROM speakers
        WHERE person_id IS NOT NULL AND is_noise = FALSE
              AND acoustic_embedding IS NOT NULL
        ORDER BY id
        """
    )
    rows = cur.fetchall()
    cur.close()
    speakers = []
    for (spk_id, file_id, person_id, total_s, purity, emb_str) in rows:
        emb = cc.parse_vector(emb_str)
        if emb is None:
            continue
        speakers.append({
            "id": spk_id,
            "file_id": file_id,
            "person_id": person_id,
            "total_speech_s": total_s if total_s is not None else 0.0,
            "purity": purity if purity is not None else 0.0,
            "emb": emb.astype(np.float64),
        })
    return speakers


def load_segment_meta(conn, speaker_ids):
    """max_segment_s (plus longue prise) et n_segments pour chaque voix."""
    if not speaker_ids:
        return {}
    cur = conn.cursor()
    # aucune apostrophe dans le SQL (piege _convert_sql)
    cur.execute(
        """
        SELECT speaker_id, MAX(duration_s) AS max_seg, COUNT(*) AS n_seg
        FROM speaker_segments
        WHERE speaker_id = ANY(%s::bigint[])
        GROUP BY speaker_id
        """,
        (list(speaker_ids),),
    )
    meta = {}
    for spk_id, max_seg, n_seg in cur.fetchall():
        meta[spk_id] = {
            "max_segment_s": float(max_seg) if max_seg is not None else 0.0,
            "n_segments": int(n_seg),
        }
    cur.close()
    return meta


def load_persons(conn):
    """Personnes avec voice_centroid, et leur selfie éventuelle (référence propre)."""
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, voice_centroid::text AS cent,
               voice_embedding::text AS selfie
        FROM persons
        WHERE voice_centroid IS NOT NULL
        ORDER BY id
        """
    )
    persons = []
    for p_id, cent_str, selfie_str in cur.fetchall():
        centroid = cc.parse_vector(cent_str)
        if centroid is None:
            continue
        persons.append({
            "id": p_id,
            "centroid": centroid.astype(np.float64),
            "selfie": (cc.parse_vector(selfie_str).astype(np.float64)
                       if selfie_str else None),
        })
    cur.close()
    return persons


def pool_refs(person, passing_ids):
    """Liste des références d'une personne = ses voix qui passent le filtre
    (listées par speaker_id), PAS la selfie (une selfie est une référence
    propre et propre par construction ; la question porte sur les fragments
    vocaux de diarisation). Retourne une liste de speaker_id."""
    return [sid for sid in person["speaker_ids"] if sid in passing_ids]


def build_bins_and_thresholds(true_scores, diff_scores):
    """Tableau par tranches de 0.02 sur le cumulé au-dessus + les deux seuils.
    Retourne (seuil_haut_98, seuil_bas_25)."""
    n_true = len(true_scores)
    if n_true == 0:
        return None, None
    true_arr = np.array(true_scores, dtype=np.float64)
    all_scores = np.array(list(true_scores) + list(diff_scores), dtype=np.float64)
    is_true = np.concatenate([
        np.ones(len(true_scores), dtype=bool),
        np.zeros(len(diff_scores), dtype=bool),
    ])

    # cumulé au-dessus de chaque seuil décroissant de 1.00 à 0.30
    cumul = []
    t = 1.00
    while t >= BIN_START - 1e-9:
        above = all_scores >= (t - 1e-9)
        c = int(above.sum())
        c_true = int((above & is_true).sum())
        cumul.append({
            "seuil": round(t, 2),
            "paires": c,
            "meme_personne": c_true,
            "taux_bonne_reponse": (c_true / c) if c else None,
        })
        t -= BIN_WIDTH

    # Seuil haut : plus bas seuil ou le taux cumule atteint >= 0.98
    seuil_haut = None
    for row in cumul[::-1]:
        if row["taux_bonne_reponse"] is not None and row["taux_bonne_reponse"] >= 0.98:
            seuil_haut = row["seuil"]
            break

    # Seuil bas : plus haut seuil (encore) >= 0.25 ; en dessous de lui le taux
    # tombe sous 0.25.
    seuil_bas = None
    for row in cumul:
        t_rate = row["taux_bonne_reponse"]
        if t_rate is None:
            continue
        if t_rate >= 0.25:
            seuil_bas = row["seuil"]
        else:
            break

    return seuil_haut, seuil_bas


def compute_combo(speakers, persons, seg_meta, unit_min, cum_min, ref_mode="filtered"):
    """Calcule les mesures pour une combinaison donnée.
    ref_mode : 'filtered' (référence construite sur les voix qui passent le
    filtre) ou 'all' (référence sur toutes les voix de la personne).
    Dans les deux cas, les voix TESTÉES sont celles qui passent le filtre."""
    # ---- fichiers passant le filtre ----
    passing_ids = {
        s["id"] for s in speakers
        if seg_meta.get(s["id"], {}).get("max_segment_s", 0.0) >= unit_min
        and s["total_speech_s"] >= cum_min
    }
    tested = [s for s in speakers if s["id"] in passing_ids]

    # ---- référence par personne (voix éligibles) ----
    if ref_mode == "all":
        ref_ids_by_person = {
            p["id"]: set(p["speaker_ids"]) for p in persons
        }
    else:
        ref_ids_by_person = {
            p["id"]: {sid for sid in p["speaker_ids"] if sid in passing_ids}
            for p in persons
        }

    # personne a une référence si au moins une voix éligible
    persons_with_ref = [p for p in persons if ref_ids_by_person[p["id"]]]
    persons_with_ref_set = {p["id"] for p in persons_with_ref}

    speaker_by_id_for_ref = {sp["id"]: sp for sp in speakers}
    ref_centroid = {}   # person_id -> medoid+cascade (toutes ses voix éligibles)
    # on n'exclut personne ici : ce sera modulo leave-one-out ci-dessous
    for p in persons_with_ref:
        sid_list = list(ref_ids_by_person[p["id"]])
        refs = [
            {
                "kind": "speaker",
                "speaker_id": sid,
                "purity": speaker_by_id_for_ref[sid]["purity"],
                "emb": speaker_by_id_for_ref[sid]["emb"],
            }
            for sid in sid_list
        ]
        centroid = compute_medoid_cascade(
            refs, exclude_speaker_id=None
        )
        ref_centroid[p["id"]] = centroid

    # personne effective = celle qui a un centroïde calculable
    persons_effective = [p for p in persons_with_ref if p["id"] in ref_centroid]
    persons_effective_set = {p["id"] for p in persons_effective}

    # ---- comparaisons ----
    speaker_by_id = {sp["id"]: sp for sp in speakers}
    same_scores = []
    diff_scores = []
    n_comp = 0

    for s in tested:
        # Mapping speaker_id -> reflexion pour le leave-one-out
        for p in persons_effective:
            pid = p["id"]
            if pid == s["person_id"]:
                # même personne : exclure la voix testée de la référence
                pool = ref_ids_by_person[pid]
                if len(pool) <= 1 and s["id"] in pool:
                    # retirer la voix testée vide la référence -> impossible
                    continue
                refs = []
                for sid in pool:
                    if sid == s["id"]:
                        continue
                    sp = speaker_by_id[sid]
                    refs.append({
                        "kind": "speaker",
                        "speaker_id": sid,
                        "purity": sp["purity"],
                        "emb": sp["emb"],
                    })
                if not refs:
                    continue
                cent = compute_medoid_cascade(refs, exclude_speaker_id=s["id"])
                if cent is None:
                    continue
                score = cc.cosine_similarity(s["emb"], cent)
                same_scores.append(score)
            else:
                # autre personne : centroïde déjà calculé (sans exclusion)
                cent = ref_centroid.get(pid)
                if cent is None:
                    continue
                score = cc.cosine_similarity(s["emb"], cent)
                diff_scores.append(score)
            n_comp += 1

    # ---- coût de couverture ----
    n_ref0 = 0
    n_ref1 = 0
    n_with_selfie_only = 0
    for p in persons:
        elig = ref_ids_by_person[p["id"]]
        n_elig = len(elig)
        if n_elig == 0:
            n_ref0 += 1
        elif n_elig == 1:
            n_ref1 += 1

    effectifs = {
        "n_voix_testees": len(tested),
        "n_personnes_avec_reference": len(persons_effective),
        "n_comparaisons": n_comp,
        "n_comparaisons_meme_personne": len(same_scores),
        "n_comparaisons_personnes_differentes": len(diff_scores),
    }

    true_sort = np.sort(np.array(same_scores, dtype=np.float64)) if same_scores else np.array([])
    diff_sort = np.sort(np.array(diff_scores, dtype=np.float64)) if diff_scores else np.array([])

    separation = {
        "meme_personne": {
            "n": int(len(same_scores)),
            "percentiles": {f"p{p}": percentile_sorted(true_sort, p) for p in (5, 25, 50, 75, 95)},
        },
        "personnes_differentes": {
            "n": int(len(diff_scores)),
            "percentiles": {f"p{p}": percentile_sorted(diff_sort, p) for p in (5, 25, 50, 75, 95)},
        },
    }
    p5_true = separation["meme_personne"]["percentiles"]["p5"]
    p95_diff = separation["personnes_differentes"]["percentiles"]["p95"]
    separation["largeur_recouvrement"] = (
        (p95_diff - p5_true) if (p95_diff is not None and p5_true is not None) else None
    )

    non_concluante = (
        len(same_scores) < MIN_SAME_COMP
        or len(persons_effective) < MIN_PERSONS_WITH_REF
    )

    seuil_haut, seuil_bas = build_bins_and_thresholds(same_scores, diff_scores)

    return {
        "grid": {"duree_unitaire_min": unit_min, "duree_cumulee_min": cum_min,
                  "ref_mode": ref_mode},
        "effectifs": effectifs,
        "separation": separation,
        "seuil_haut_98": seuil_haut,
        "seuil_bas_25": seuil_bas,
        "non_concluante": bool(non_concluante),
        "non_concluante_raisons": _non_concluante_reasons(effectifs),
        "cout_couverture": {
            "n_personnes_perdent_toute_reference": n_ref0,
            "n_personnes_une_seule_reference": n_ref1,
        },
    }


def _non_concluante_reasons(effectifs):
    reasons = []
    if effectifs["n_comparaisons_meme_personne"] < MIN_SAME_COMP:
        reasons.append(
            f"{effectifs['n_comparaisons_meme_personne']} comparaisons meme-personne "
            f"(< {MIN_SAME_COMP})"
        )
    if effectifs["n_personnes_avec_reference"] < MIN_PERSONS_WITH_REF:
        reasons.append(
            f"{effectifs['n_personnes_avec_reference']} personnes avec reference "
            f"(< {MIN_PERSONS_WITH_REF})"
        )
    if not reasons:
        reasons.append("effectifs suffisants")
    return reasons


def main():
    start = time.time()
    conn = get_connection()._conn
    logger.info("Connexion a la base OK (lecture seule)")
    cur = conn.cursor()
    cur.execute("SET TRANSACTION READ ONLY")
    cur.close()

    speakers = load_ground_truth(conn)
    logger.info(f"Speakers verite terrain: {len(speakers)}")
    seg_meta = load_segment_meta(conn, [s["id"] for s in speakers])
    logger.info(f"Metadonnees segments: {len(seg_meta)}")
    persons = load_persons(conn)
    logger.info(f"Personnes avec voice_centroid: {len(persons)}")

    # indice voix par personne (toutes les voix identifiees de la personne)
    spk_by_person = {}
    for s in speakers:
        spk_by_person.setdefault(s["person_id"], []).append(s)
    # attacher les speaker_ids de chaque personne aux persons charges
    # (personne = reference candidate si un de ses speakers est une verite terrain)
    person_speaker_ids = {}
    for s in speakers:
        person_speaker_ids.setdefault(s["person_id"], []).append(s["id"])
    for p in persons:
        p["speaker_ids"] = person_speaker_ids.get(p["id"], [])

    result = {
        "meta": {
            "n_gt_speakers": len(speakers),
            "n_persons_candidates": len(persons),
            "script": "calibration_qualite.py",
            "read_only": True,
            "min_same_comp": MIN_SAME_COMP,
            "min_persons_with_ref": MIN_PERSONS_WITH_REF,
        },
        "combinaisons_filtered": {},
    }

    # ---------- 16 combinaisons (référence filtrée) ----------
    for u in GRID_UNIT:
        for c in GRID_CUM:
            key = f"U{u}_C{c}"
            logger.info(f"--- combo {key} ---")
            result["combinaisons_filtered"][key] = compute_combo(
                speakers, persons, seg_meta, u, c, ref_mode="filtered"
            )
            n = result["combinaisons_filtered"][key]["effectifs"]["n_voix_testees"]
            logger.info(f"  realise: {n} voix testees")

    # ---------- comparaison décisive (a) vs (b) ----------
    decisive = {}
    for u, c, label in [(10, 30, "U10_C30"), (5, 10, "U5_C10")]:
        a = compute_combo(speakers, persons, seg_meta, u, c, ref_mode="all")
        b = compute_combo(speakers, persons, seg_meta, u, c, ref_mode="filtered")
        decisive[label] = {"all_reference": a, "filtered_reference": b}
        # difference isolee sur la largeur du recouvrement
        la = a["separation"]["largeur_recouvrement"]
        lb = b["separation"]["largeur_recouvrement"]
        logger.info(
            f"decisive {label}: largeur all={la}, filtered={lb}, "
            f"ame ={('' if (la is None or lb is None) else round(la-lb,4))}"
        )
    result["decisive"] = decisive

    out_dir = os.environ.get("OUT_DIR", "/data/analysis")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "calibration_qualite.json")
    with open(out_path, "w") as f:
        json.dump(result, f, indent=2, default=float)
    logger.info(f"JSON ecrit: {out_path} ({time.time()-start:.0f}s)")

    try:
        conn.commit()
    finally:
        conn.close()
    logger.info("Done")


if __name__ == "__main__":
    main()
