#!/usr/bin/env python3
"""Expérience — Gemini reçoit une matière différente de Gemma.

Le problème mesuré : aujourd'hui Gemini reçoit exactement la même matière que
Gemma (les mêmes 64 images extraites, le même prompt). Sa contre-analyse ne peut
donc que répéter. Cette expérience donne une matière DIFFÉRENTE à Gemini — la
vidéo native, qu'il échantillonne lui-même — plus un prompt spécialisé sur les
détails fins, puis compare ses lectures à celles de Gemma.

Trois branches par rush (deux seulement consomment des appels) :

- (a) l'existant : l'analyse Gemini déjà en base ; aucun appel à faire, donc
  jamais exécutée par ce script. Elle sert de référence de comparaison, pas
  d'objectif de production.
- (b) la vidéo native ré-encodée par un NOUVEAU proxy HEVC 720p haute qualité
  + prompt spécialisé.
- (c) la vidéo native depuis le proxy EXISTANT (H.264, Adobe Media Encoder)
  + le même prompt spécialisé.

(b) contre (c) isole l'apport du ré-encodage à qualité égale de matière et de
prompt ; (a) contre (c) isole l'apport du changement de matière et de prompt.

C'est une expérience : les réponses brutes sont archivées dans
`/data/vision/_experience/` et RIEN n'est écrit dans les tables `vision_*`.

Usage :
    python3 experience_gemini.py --file-ids 1238 96 1480 3476 [--branches b c] [--a-blanc]
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timezone

# Le dossier des briques réutilisées (bench_description, éditmind_client) est
# dans le même répertoire : on l'ajoute avant tout import, comme le fait worker.py.
_ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ICI)

from editmind_client import get_db  # noqa: E402  (règle n°1 du projet)
from bench_description import (MODELES, televerser, appeler,  # noqa: E402
                               attendre_creneau,
                               texte_reponse)  # réutilisés, jamais recopiés

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

MODELE = "gemini-3.6-flash"   # le seul moteur de cette expérience
# Deux prompts existent, et le choix compte plus que le proxy :
#   - `prompt_gemini_specialise.txt` : très directif, demande de relever TOUT ce
#     qui est écrit. Il donne beaucoup de matière mais invite le modèle à remplir
#     une liste — d'où des marques plausibles mais absentes de l'image (O'NEAL,
#     EXAN, TRIUMPH), constatées par Rémi sur les rushes 1480 et 1238.
#   - `prompt_gemini_ouvert.txt` : léger, sans aucun contexte de course de moto,
#     pour ne pas armer le modèle d'un vocabulaire qu'il pourrait halluciner.
PROMPT_DEFAUT = "prompt_gemini_specialise.txt"

# Les archives vivent sous le dossier de données du module vision, mais dans un
# sous-dossier séparé : pas question de les laisser se mêler aux analyses de
# production ni d'écrire dans les tables vision_*.
DOSSIER_EXPERIENCE = os.path.join(
    os.environ.get("VISION_DATA", "/data/vision"), "_experience")

# Qualité HEVC 720p par VAAPI. Mesures faites sur un rush de 66 s : le temps
# d'encodage y est quasi constant (72-84 s) quelle que soit la qualité, seule la
# taille change. On choisit donc la meilleure qualité qui tienne sous la limite.
QUALITES = [6, 12, 18, 24]
DEBIT_MBIT = {6: 29.4, 12: 12.2, 18: 3.5, 24: 1.3}
# La Files API de Google plafonne à 2 Go par fichier. On vise 1,6 Go de marge ;
# au-delà de 1,9 Go réel on ré-encode à la qualité suivante.
SEUIL_ESTIME_MO = 1600
SEUIL_TAILLE_OCTETS = int(1.9 * 1024**3)

VAAPI_OPTS = ["-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128"]
LIBVA = {"LIBVA_DRIVER_NAME": "iHD"}

# La ligne de lecture du prompt spécialisé suit le gabarit
# `[MM:SS] type — valeur — certitude — où`. Ces deux motifs en isolent ce qui
# intéresse le compte rendu : les lectures chiffrées.
LIGNE_LECTURE = re.compile(r"^\s*\[\d{1,2}:\d{2}\]", re.MULTILINE)
NUMERO_COURSE = re.compile(
    r"^\s*\[\d{1,2}:\d{2}\]\s*num[eé]ro\s+de\s+course\s*—\s*(.*?)\s*—",
    re.MULTILINE | re.IGNORECASE)


# ─────────────────────────────────────────────────────────────────────────────
# Utilitaires
# ─────────────────────────────────────────────────────────────────────────────

def horodatage() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")


def cle_api() -> str:
    valeur = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not valeur:
        sys.exit("GOOGLE_API_KEY est vide dans l'environnement.")
    return valeur


NOM_PROMPT = PROMPT_DEFAUT      # remplacé par --prompt
BUDGET = "MEDIA_RESOLUTION_LOW"  # remplacé par --budget


def charger_invite() -> str:
    # Lu au démarrage, une fois : c'est la matière textuelle de l'expérience,
    # on ne la recopie pas dans ce code pour qu'il n'y ait qu'une source de vérité.
    chemin = os.path.join(_ICI, NOM_PROMPT)
    if not os.path.exists(chemin):
        sys.exit(f"prompt absent : {chemin}")
    return open(chemin, encoding="utf-8").read()


def recuperer_rush(file_id: int) -> dict:
    """Métadonnées du rush depuis la base (règle n°1 : get_db, jamais pg direct)."""
    with get_db() as conn:
        ligne = conn.execute(
            "SELECT rel_path, filename, duration_s FROM files WHERE id=%s",
            (file_id,)).fetchone()
    if not ligne:
        raise RuntimeError(f"fichier {file_id} introuvable en base")
    # Le chemin absolu dans le container est /lrt/<rel_path> ; durée en secondes.
    return {"file_id": file_id, "rel_path": ligne["rel_path"],
            "filename": ligne["filename"],
            "duree_s": float(ligne["duration_s"] or 0.0)}


def choisir_qp(duree_s: float) -> int:
    """Première qualité dont le débit mesuré tient sous 1,6 Go pour cette durée.

    `durée × débit / 8` convertit des Mbit/s en mégaoctets. À 28 (hors liste) en
    dernier recours, la durée est telle qu'aucune qualité de la liste ne résiste.
    """
    for qp in QUALITES:
        if duree_s * DEBIT_MBIT[qp] / 8 < SEUIL_ESTIME_MO:
            return qp
    return 28


def chemin_proxy(rel_path: str) -> str:
    """Convention du projet : RUSHES/… → PROXIES/…, extension → `_proxy.mp4`."""
    if rel_path.startswith("RUSHES/"):
        rel = "PROXIES/" + rel_path[len("RUSHES/"):]
    else:
        rel = "PROXIES/" + rel_path
    stem = os.path.splitext(rel)[0]
    return f"/lrt/{stem}_proxy.mp4"


# ─────────────────────────────────────────────────────────────────────────────
# Branche (b) : encodage du proxy HEVC 720p haute qualité
# ─────────────────────────────────────────────────────────────────────────────

def encoder_hq(source: str, sortie: str, qp: int, env) -> str:
    """Une passe VAAPI HEVC 720p au `qp` donné ; repli logiciel si VAAPI échoue.

    `-an` : pas de piste son. On ne dort rien — l'audio ne sert pas à la lecture
    des numéros et le prompt spécialisé ne s'y réfère pas ; en le laissant on
    grossirait le fichier pour rien et on ferait payer à Gemini des tokens
    d'écoute inutiles (32/s mesurés dans le banc).
    """
    filtres = ("scale=-2:720:flags=lanczos+accurate_rnd+full_chroma_int,"
               "format=nv12,hwupload")
    # `-f mp4` est OBLIGATOIRE ici : on écrit vers un fichier `.part` (pour qu'un
    # encodage interrompu ne passe pas pour un succès), et ffmpeg déduit le
    # conteneur de l'EXTENSION. Sans ce drapeau il ne sait pas quoi écrire dans
    # un `.part` et sort en erreur 234 — la même erreur qu'un décodage impossible,
    # ce qui a fait chercher longtemps du côté du GPU.
    fin = ["-i", source, "-an", "-vf", filtres, "-c:v", "hevc_vaapi",
           "-qp", str(qp), "-f", "mp4", "-y", sortie]

    # Cascade en deux temps, et l'ordre compte.
    #
    # 1. Décodage ET encodage sur le GPU : le plus rapide quand la source est
    #    lisible par le matériel.
    # 2. Décodage LOGICIEL, encodage toujours sur le GPU (`-vaapi_device` au lieu
    #    de `-hwaccel`). C'est le repli indispensable : le GPU Intel ne sait pas
    #    décoder le H.264 10 bits, format que sort le Ronin 4D — constaté sur
    #    `A003C0018_260131_R04B04.MOV` (profile High 10, yuv420p10le), où la
    #    première voie échoue avec le code 234. Mesuré : 16 s pour 49 s de rush.
    #
    # Retirer simplement `-hwaccel` ne suffit PAS : sans device VAAPI déclaré,
    # `hwupload` et `hevc_vaapi` n'ont plus de contexte matériel et échouent à
    # leur tour. C'est ce piège qui a fait échouer les deux premiers essais.
    voies = [
        (VAAPI_OPTS + fin, "vaapi"),
        (["-vaapi_device", "/dev/dri/renderD128"] + fin, "decodage-logiciel"),
    ]
    dernier = None
    for options, nom in voies:
        try:
            subprocess.run(["ffmpeg", "-y", "-v", "error"] + options,
                           check=True, env=env, capture_output=True, text=True)
            return nom
        except subprocess.CalledProcessError as e:
            dernier = e
    raise dernier


def produire_proxy_hq(source: str, sortie: str, duree_s: float) -> tuple[str, int, int, float]:
    """Fabrique le proxy haute qualité, ou le réutilise s'il existe déjà.

    Rend (chemin, qp retenu, taille en octets, durée d'encodage en s). On encode
    vers un fichier `.part` puis on le renomme : un encodage interrompu ne doit
    pas laisser un `<file_id>_hq.mp4` partiel qui serait pris pour un succès à la
    ré-éxécution.
    """
    os.makedirs(DOSSIER_EXPERIENCE, exist_ok=True)
    if os.path.exists(sortie):
        taille = os.path.getsize(sortie)
        if taille <= SEUIL_TAILLE_OCTETS:
            print(f"    (proxy HQ déjà présent, réutilisé : {taille/1e6:.0f} Mo)")
            return sortie, choisir_qp(duree_s), taille, 0.0

    env = dict(os.environ)
    env["LIBVA_DRIVER_NAME"] = "iHD"

    # On part de la qualité choisie, et on descend la liste si le poids estimé
    # se trompe (un fichier dépassant 1,9 Go réel est ré-encodé au qp suivant).
    # `28` (le dernier recours de choisir_qp) n'est pas dans la liste : on n'a
    # alors qu'un seul essai, à 28.
    qps = list(QUALITES) + [28]
    start = QUALITES.index(choisir_qp(duree_s)) if choisir_qp(duree_s) in QUALITES else len(QUALITES)
    qps = qps[start:]
    taille = 0
    for qp in qps:
        part = sortie + ".part"
        depart = time.time()
        encoder_hq(source, part, qp, env)
        taille = os.path.getsize(part)
        if taille <= SEUIL_TAILLE_OCTETS:
            qp_retenu = qp
            os.replace(part, sortie)
            return sortie, qp_retenu, taille, time.time() - depart
        os.remove(part)
        print(f"    ({taille/1e9:.2f} Go > 1,9 Go, ré-encodage au qp suivant)")
    raise RuntimeError(f"aucune qualité ne tient sous 1,9 Go pour {source}")


# ─────────────────────────────────────────────────────────────────────────────
# Exécution (a-blanc / réel)
# ─────────────────────────────────────────────────────────────────────────────

def traiter(file_id: int, infos: dict, branche: str, invite: str, api_key: str,
            a_blanc: bool) -> dict:
    """Une branche d'un rush. Rend une ligne de compte rendu ; ne lève pas
    d'exception pour un problème d'un rush (la série continue, on journalise)."""
    duree = infos["duree_s"]
    if branche == "b":
        source = f"/lrt/{infos['rel_path']}"
        sortie = os.path.join(DOSSIER_EXPERIENCE, f"{file_id}_hq.mp4")
        if a_blanc:
            return {"branche": "b", "qp": choisir_qp(duree), "taille": "-",
                    "encodage": "-", "appel": "-", "lignes": "-", "numeros": []}
        try:
            chemin, qp, taille, encodage = produire_proxy_hq(source, sortie, duree)
        except Exception as e:
            return {"branche": "b", "erreur": str(e)}
    else:  # branche c
        chemin = chemin_proxy(infos["rel_path"])
        if a_blanc:
            present = os.path.exists(chemin)
            return {"branche": "c", "qp": "-", "taille": (os.path.getsize(chemin) if present else "-"),
                    "encodage": "-", "appel": "-", "lignes": "-", "numeros": [],
                    "proxy_present": present}
        if not os.path.exists(chemin):
            print(f"    ⚠ proxy absent, branche (c) sautée pour ce rush : {chemin}")
            return {"branche": "c", "erreur": "proxy absent (sauté)"}
        qp, taille, encodage = None, os.path.getsize(chemin), 0.0

    # ─ appel Gemini — un seul par (rush, branche), quota rare (20/jour)
    depart = time.time()
    fichier = televerser(chemin, api_key)
    # Pas de video_metadata.fps : le but même de l'expérience est de laisser
    # Gemini choisir son propre échantillonnage de la vidéo.
    parties = [{"file_data": {"mime_type": fichier["mimeType"],
                              "file_uri": fichier["uri"]}},
               {"text": invite}]
    # Attendre son créneau AVANT de partir. En MEDIA_RESOLUTION_HIGH une vidéo de
    # cinq minutes pèse 81 000 jetons — les deux tiers du budget d'une minute :
    # quatre envois en rafale dépassent le plafond et récoltent des 429. Le
    # limiteur de `bench_description` tient déjà la fenêtre glissante, on s'en sert.
    # L'estimation (264 jetons par image, 1 image/s) vient de la mesure réelle :
    # 13 992 jetons pour 52,8 s, 81 048 pour 307 s.
    attendre_creneau(MODELES[MODELE],
                     int(infos["duree_s"] * (264 if BUDGET.endswith("HIGH") else 66)) + 2000)
    reponse, duree_appel = appeler(MODELES[MODELE], parties, api_key, BUDGET)
    MODELES[MODELE].horodatages.append(
        (time.time(),
         (reponse or {}).get("usageMetadata", {}).get("totalTokenCount", 0)))

    # ─ archivage : preuve brute (json) + texte lisible seul (txt)
    texte = texte_reponse(reponse) or ""
    base = os.path.join(DOSSIER_EXPERIENCE,
                        f"{file_id}__{branche}__{horodatage()}")
    json.dump({
        "file_id": file_id, "branche": branche, "camera_source": infos["filename"],
        "source_video": chemin, "qp": qp, "taille_source_octets": taille,
        "duree_encodage_s": round(encodage, 1), "duree_appel_s": round(duree_appel, 1),
        # Le nom du prompt et le budget d'image sont les DEUX variables qui ont
        # le plus pesé sur les résultats : sans eux dans l'archive, deux séries
        # d'essais deviennent impossibles à départager après coup.
        "prompt_fichier": NOM_PROMPT, "budget_image": BUDGET,
        "invite": invite, "reponse_api": reponse,
    }, open(base + ".json", "w"), ensure_ascii=False, indent=2)
    if texte:
        open(base + ".txt", "w", encoding="utf-8").write(texte)

    lignes = len(LIGNE_LECTURE.findall(texte))
    numeros = [m.strip() for m in NUMERO_COURSE.findall(texte)]
    return {"branche": branche, "qp": qp, "taille": taille, "encodage": encodage,
            "appel": duree_appel, "lignes": lignes, "numeros": numeros,
            "json": os.path.basename(base) + ".json"}


def compte_rendu(rushes: list, resultats: dict) -> None:
    print("\n" + "═" * 78)
    print("COMPTE RENDU — lignes de lecture et numéros relevés")
    print("═" * 78)
    for infos in rushes:
        fid = infos["file_id"]
        print(f"\nRush {fid}  ({infos['filename']}, {infos['duree_s']:.0f} s)")
        for r in resultats.get(fid, []):
            if "erreur" in r:
                print(f"  [{r['branche']}] {r['erreur']}")
                continue
            qp = r.get("qp") if r.get("qp") is not None else "-"
            taille = r["taille"] if isinstance(r["taille"], str) else f"{r['taille']/1e6:.0f} Mo"
            enc = f"{r['encodage']:.0f} s" if isinstance(r["encodage"], (int, float)) else r["encodage"]
            ap = f"{r['appel']:.0f} s" if isinstance(r["appel"], (int, float)) else r["appel"]
            print(f"  [{r['branche']}] qp={qp}  taille envoyée={taille}  "
                  f"encodage={enc}  appel={ap}  lignes={r['lignes']}")
            if r["numeros"]:
                distinct = sorted(set(r["numeros"]), key=r["numeros"].index)
                print(f"           numéros de course : {' , '.join(distinct)}")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file-ids", nargs="+", type=int, required=True,
                   help="ids des rushes à traiter")
    p.add_argument("--branches", nargs="+", default=["b", "c"], choices=["b", "c"],
                   help="branches à exécuter (a = l'existant, gratuit, jamais lancé ici)")
    p.add_argument("--a-blanc", action="store_true",
                   help="montre ce qui serait fait sans encoder ni appeler l'API")
    p.add_argument("--prompt", default=PROMPT_DEFAUT,
                   help="fichier de prompt dans scripts/vision/ "
                        "(defaut : prompt_gemini_specialise.txt)")
    p.add_argument("--budget", default="low", choices=["low", "medium", "high"],
                   help="detail par image envoye au modele. LOW = 66 jetons par "
                        "image : c'est le reglage de Gemma, impose par son plafond "
                        "de 16 000 jetons/minute. Gemini en accepte 250 000 et n'a "
                        "que 20 requetes/jour — le brider a LOW gaspille sa seule "
                        "force. Mesure : 3 498 jetons video pour 52,8 s, soit "
                        "exactement 1 image/s a 66 jetons.")
    p.add_argument("--max-appels", type=int, default=10,
                   help="plafond d'appels API pour cette exécution (quota 20/jour)")
    a = p.parse_args(argv)

    global NOM_PROMPT, BUDGET
    NOM_PROMPT = a.prompt
    BUDGET = f"MEDIA_RESOLUTION_{a.budget.upper()}"

    invite = charger_invite()
    print(f"prompt : {NOM_PROMPT}   |   détail par image : {BUDGET}")

    rushes = []
    for fid in a.file_ids:
        try:
            rushes.append(recuperer_rush(fid))
        except Exception as e:
            print(f"⚠ {fid} : {e}")

    # On compte les appels AVANT tout travail : c'est la ressource rare, et le
    # compte doit être affiché et honoré avant de dépenser quoi que ce soit.
    # Chaque couple (rush, branche demandée) = au plus un appel (la branche c
    # saute si son proxy manque, donc c'est un maximum).
    appels = len(rushes) * len(a.branches)
    print(f"{len(rushes)} rush(s) × {len(a.branches)} branche(s) = "
          f"{appels} appel(s) maximum (quota Gemini : 20/jour)")
    if not a.a_blanc and appels > a.max_appels:
        sys.exit(f"✗ {appels} appels dépasseraient --max-appels {a.max_appels}. "
                 "Réduisez --file-ids ou --branches.")

    if a.a_blanc:
        print("\nMode --a-blanc : aucun encodage, aucun appel. Voici le plan :")
        for infos in rushes:
            print(f"\nRush {infos['file_id']}  ({infos['filename']}, "
                  f"{infos['duree_s']:.0f} s)  original : /lrt/{infos['rel_path']}")
            for b in a.branches:
                res = traiter(infos["file_id"], infos, b, invite, "", a_blanc=True)
                if b == "b":
                    print(f"  (b) proxy HQ : {DOSSIER_EXPERIENCE}/{infos['file_id']}_hq.mp4 "
                          f"qp={res['qp']}")
                else:
                    proxy = chemin_proxy(infos["rel_path"])
                    etat = "" if res.get("proxy_present") else "  ⚠ PROXY ABSENT"
                    print(f"  (c) proxy existant : {proxy}{etat}")
        print("\nPlan de 0 appel. Aucune action effectuée.")
        return 0

    api_key = cle_api()
    resultats: dict = {}
    for infos in rushes:
        print(f"\n▸ rush {infos['file_id']} ({infos['filename']})")
        for b in a.branches:
            try:
                res = traiter(infos["file_id"], infos, b, invite, api_key, False)
            except Exception as e:   # un échec sur un rush n'arrête jamais la série
                print(f"    ✗ branche {b} : {e}")
                res = {"branche": b, "erreur": str(e)}
            resultats.setdefault(infos["file_id"], []).append(res)
            if "erreur" not in res:
                print(f"    ✓ branche {b} : {res['lignes']} ligne(s), "
                      f"{', '.join(res['numeros']) if res['numeros'] else 'aucun numéro'}"
                      f" → {res.get('json')}")

    compte_rendu(rushes, resultats)
    return 0


if __name__ == "__main__":
    sys.exit(main())
