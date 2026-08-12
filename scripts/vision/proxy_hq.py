#!/usr/bin/env python3
"""Proxy HQ — ré-encodage HEVC 720p partagé entre le worker et l'expérience.

Ce module fabrique le proxy haute qualité que Gemini reçoit en contre-analyse
(le script `experience_gemini.py`), et que le worker de production réutilisera.
Une seule source de vérité pour une mécanique dont deux pièges ont déjà coûté
cher :

- retirer `-hwaccel` ne suffit pas comme repli, il faut `-vaapi_device`
  (décodage logiciel, encodage GPU), sans quoi le H.264 10 bits du Ronin 4D
  échoue ;
- `-f mp4` est obligatoire car on écrit vers un fichier `.part` dont ffmpeg ne
  peut pas déduire le conteneur.

Les constantes comme les fonctions habitaient `experience_gemini.py` : elles
sont ici pour être importées (jamais recopiées) par le script d'expérience et
par le worker de production.
"""
from __future__ import annotations

import os
import subprocess
import time

# Les archives de l'expérience vivent sous le dossier de données du module
# vision, dans un sous-dossier séparé : pas question de les laisser se mêler
# aux analyses de production ni d'écrire dans les tables vision_*.
# Le proxy HQ y est écrit par `produire_proxy_hq`, donc le chemin est défini ici,
# source unique, lu aussi par le script d'expérience.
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


def choisir_qp(duree_s: float) -> int:
    """Première qualité dont le débit mesuré tient sous 1,6 Go pour cette durée.

    `durée × débit / 8` convertit des Mbit/s en mégaoctets. À 28 (hors liste) en
    dernier recours, la durée est telle qu'aucune qualité de la liste ne résiste.
    """
    for qp in QUALITES:
        if duree_s * DEBIT_MBIT[qp] / 8 < SEUIL_ESTIME_MO:
            return qp
    return 28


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
