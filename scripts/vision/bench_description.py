#!/usr/bin/env python3
"""Banc d'essai — description visuelle des rushes par les modèles Google.

Compare plusieurs modèles sur les mêmes rushes, avec le même prompt, et stocke les
réponses BRUTES telles quelles pour qu'elles soient vérifiables à la main.

Ce que le banc respecte, et pourquoi :

- **Règle d'échantillonnage de Rémi** : 1 image par seconde jusqu'à 64 s, puis 64 images
  réparties à intervalles égaux. Appliquée à l'identique aux deux familles de modèles,
  mais par deux chemins différents (voir ci-dessous) — c'est la seule façon de comparer
  à armes égales.
- **Gemini accepte la vidéo nativement** : on envoie le proxy et on laisse le modèle
  échantillonner, via `video_metadata.fps`. Mesuré : 66 tokens par image, et envoyer des
  images séparées coûterait 4 fois plus cher.
- **Gemma n'accepte pas la vidéo** via l'API hébergée : on extrait les images nous-mêmes
  et on les envoie en ligne. `mediaResolution: LOW` est **obligatoire** pour Gemma —
  sans lui une image coûte ~260 tokens au lieu de 66, et le plafond de 16 000 tokens par
  minute du palier gratuit est atteint en trois requêtes.
- **Gemma renvoie son raisonnement** dans une partie marquée `thought: true`. Le `.txt`
  lisible ne garde que la réponse ; le `.json` brut garde tout, raisonnement compris.
- **Un proxy n'est envoyé qu'une fois** par jeu : l'URI rendu par la Files API est
  réutilisé par tous les modèles Gemini (les fichiers y vivent 48 h).

Usage :
    python3 bench_description.py --jeux PROXIES_EXISTANTS
    python3 bench_description.py --modeles gemini-3.5-flash-lite --dry-run
"""
from __future__ import annotations

import argparse
import base64
import csv
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

import requests

BASE = "https://generativelanguage.googleapis.com"
RACINE = "/Users/example/Desktop/NO SYNCHRO/LRT/TESTS_MODULE_VISION"
RESULTATS = f"{RACINE}/RESULTATS_BRUTS"
CACHE = f"{RACINE}/.cache_banc"

# Le mode « ouvert » ne dit RIEN du rallye, des motos ni du désert : on veut savoir ce
# que le modèle voit, pas s'il sait confirmer une attente.
INVITE_OUVERTE = "Décris ce que tu vois dans cette vidéo."

# Le mode « guidé » donne le contexte du tournage et les métadonnées vérifiées.
#
# Ligne de conduite tenue dans la rédaction : le contexte dit **ce que le matériau EST**,
# jamais **ce qu'il faut y trouver**. On ne fournit donc ni la liste des dossards, ni les
# noms des pilotes — les donner reviendrait à inviter le modèle à caler une lecture
# hésitante sur une valeur plausible. La liste des dossards valides sert de filtre APRÈS
# coup : appliquée en sortie elle ne peut qu'écarter des lectures impossibles, jamais en
# fabriquer. Voir la décision V6 dans TODO_VISION.md.
CONTEXTE_COMMUN = """CONTEXTE

Ces images sont des rushes de tournage d'un documentaire sur le Documentary Project, une \
course de moto tout-terrain disputée dans le sud du Maroc, aux alentours d'Agadir, entre le \
23 janvier et le 8 février 2026.

Le déroulé : le 31 janvier a lieu un prologue, une pré-course ; la course elle-même se dispute \
du 1er au 7 février, le 7 février étant la super-finale ; le 8 février est le jour de repos, de \
conclusion et de départ des participants.

79 pilotes y participent. Chaque moto porte un numéro de course compris entre 1 et 78, réparti \
en quatre catégories (ultimate, 500 à 1000 cm3, moins de 500, plus de 1000). Ce sont \
majoritairement des trails d'aventure équipés pour l'autonomie (Suzuki, BMW, Yamaha, Kove, KTM, \
CF Moto, Triumph, Aprilia, Honda, Voge).

Autour d'eux gravite une quarantaine de personnes d'organisation et d'assistance, avec des \
véhicules tout-terrain, des SSV et des camions, ainsi qu'une équipe de tournage. Il est donc \
normal de voir à l'image des caméras, des stabilisateurs et des opérateurs : ils font partie du \
tournage, pas de la course.

Les journées alternent étapes de pilotage et bivouacs installés dans le désert."""


def phase_evenement(date_iso: str | None) -> str:
    """Où l'on se situe dans l'événement. Évite au modèle de confondre une étape de
    course avec les préparatifs ou la conclusion."""
    if not date_iso:
        return "moment de l'événement inconnu"
    if date_iso < "2026-01-31":
        return "avant la course : acheminement, préparatifs, vérifications"
    if date_iso == "2026-01-31":
        return "prologue (pré-course)"
    if date_iso <= "2026-02-06":
        return "en course, étape du " + date_iso[-2:] + " février"
    if date_iso == "2026-02-07":
        return "super-finale, dernière épreuve"
    return "après la course : repos, conclusion, départ des participants"

# Ce que la caméra implique physiquement. C'est la correction la plus rentable du mode
# guidé : au test à l'aveugle, un plan de suivi tourné au Ronin 4D depuis un véhicule a
# été décrit comme une vue de drone.
CAMERAS = {
    "Mavic2Pro": "drone aérien (vues larges, mouvements lents, point de vue en hauteur)",
    "Mavic3Pro": "drone aérien (vues larges, mouvements lents, point de vue en hauteur)",
    "DRONE": "drone aérien (vues larges, mouvements lents, point de vue en hauteur)",
    "FPV": "drone de course FPV (vol rapide et proche du sol, trajectoires vives)",
    "Ronin4D": ("caméra de cinéma sur stabilisateur, le plus souvent montée sur un véhicule "
                "en mouvement pour des plans de suivi — ce n'est PAS un drone, le point de "
                "vue reste au niveau du sol"),
    "FX6": "caméra tenue à la main par un opérateur au sol (type caméra d'épaule)",
    "FX3": "caméra tenue à la main par un opérateur au sol (type caméra d'épaule)",
    "A7S3": "caméra tenue à la main par un opérateur au sol (type caméra d'épaule)",
    "A7SIII": "caméra tenue à la main par un opérateur au sol (type caméra d'épaule)",
    "A7M4": "caméra tenue à la main par un opérateur au sol (type caméra d'épaule)",
    "A6700": "caméra tenue à la main par un opérateur au sol (type caméra d'épaule)",
    "GOPRO9": "caméra d'action embarquée (fixée sur un casque, une moto ou un véhicule)",
    "DJI ACTION 6": "caméra d'action embarquée (fixée sur un casque, une moto ou un véhicule)",
    "OsmoAction4": "caméra d'action embarquée (fixée sur un casque, une moto ou un véhicule)",
    "OsmoAction5": "caméra d'action embarquée (fixée sur un casque, une moto ou un véhicule)",
    "INSTA360": "caméra 360 degrés",
}

CONSIGNE = """CE QUE J'ATTENDS

Décris ce que tu vois en te repérant dans le temps : donne les timecodes (mm:ss) des moments où \
le contenu change.

Si des numéros de course sont lisibles sur les motos, indique-les avec leur timecode, et dis \
franchement lorsque tu n'es pas certain de ta lecture.

N'affirme rien que tu ne voies pas. En cas de doute, dis-le plutôt que de trancher."""


def bloc_transcription(rush: str, transcriptions: dict) -> str:
    """Paroles déjà consolidées par EditMind, injectées en texte.

    Contourne le fait que Gemma, via l'API hébergée, ne reçoit que des images et ne peut
    donc rien entendre. C'est aussi plus économe que l'audio brut chez Gemini (32 tokens
    par seconde) et plus fiable, puisque ces transcriptions sont déjà consolidées et que
    les locuteurs y sont identifiés.

    Le garde-fou de la dernière ligne est essentiel : une voix entendue ne prouve pas que
    la personne est à l'image — une caméra capte des voix hors champ et filme des visages
    qui ne parlent pas. Sans lui, le modèle déduirait une présence visuelle de la parole.
    """
    lignes = (transcriptions.get(rush) or {}).get("lignes") or []
    if not lignes:
        return ""
    dialogue = "\n".join(
        f"[{int(float(l['t'])//60):02d}:{int(float(l['t'])%60):02d}] {l['qui']} : {l['txt'].strip()}"
        for l in lignes if l.get("txt")
    )
    return f"""CE QUI EST DIT DANS CETTE VIDÉO

Transcription de la bande son, déjà établie et vérifiée. Les timecodes correspondent à ceux \
de la vidéo.

{dialogue}

Attention : entendre une voix ne signifie pas que la personne est à l'image. Ne déduis pas de \
la parole ce que tu ne vois pas."""


HORODATAGE = """Chaque image est précédée de son instant exact dans la vidéo, au format \
[MM:SS]. Ces instants sont mesurés, pas approximatifs : appuie-toi dessus pour tes timecodes \
plutôt que de supposer un intervalle régulier entre les images."""


def construire_invite(mode: str, rush: str, metadonnees: dict,
                      transcriptions: dict | None = None,
                      horodater: bool = False) -> str:
    if mode == "ouvert":
        return INVITE_OUVERTE
    m = metadonnees.get(rush)
    if not m:
        raise RuntimeError(f"métadonnées absentes pour {rush} — voir metadonnees_rushes.json")
    camera = m.get("camera") or "inconnue"
    fiabilite = {"high": "élevée", "medium": "moyenne", "low": "faible"}.get(
        m.get("fiabilite_heure"), "inconnue")
    bloc = f"""CETTE VIDÉO

- Caméra : {camera} — {CAMERAS.get(camera, 'type de prise de vue non précisé')}
- Date et heure réelles du tournage : {m.get('date_reelle')} à {m.get('heure_reelle')} \
(heure de Paris, fiabilité {fiabilite})
- Moment de l'événement : {phase_evenement(m.get('date_reelle'))}
- Durée : {m.get('duree_s')} secondes

Ces informations sont vérifiées. Ne les contredis pas et ne cherche pas à les redeviner à \
partir de l'image."""
    morceaux = [CONTEXTE_COMMUN, bloc]
    if transcriptions:
        t = bloc_transcription(rush, transcriptions)
        if t:
            morceaux.append(t)
    morceaux.append(CONSIGNE + ("\n\n" + HORODATAGE if horodater else ""))
    return "\n\n".join(morceaux)


MODES = ("ouvert", "guide")

# Rushes écartés, par nom canonique (le proxy d'un .insv est un .mp4 : filtrer sur
# l'extension ne suffit pas). Le 360° équirectangulaire est déformé en boule et aucun
# modèle n'est entraîné là-dessus — il fausserait la comparaison. Reste à traiter, voir
# la tâche dédiée dans TODO_VISION.md.
EXCLUS = {"VID_20260205_131352_00_067"}

MAX_TOKENS_SORTIE = 4000
TAILLE_MAX_ENVOI = 2 * 1024**3  # 2 Go, limite du palier gratuit de la Files API


@dataclass
class Modele:
    ident: str
    famille: str          # "gemini" (vidéo native) ou "gemma" (images extraites)
    rpm: int              # requêtes par minute
    rpd: int              # requêtes par jour
    tpm: int              # tokens par minute
    tokens_estimes: int = 0   # rempli à l'exécution, pour respecter le plafond tpm
    horodatages: list = field(default_factory=list)


MODELES = {
    # tpm corrigé de 250 000 à 125 000 le 2026-08-12 : le tableau de bord Google
    # affiche « 81k/125K TPM ». La valeur trop haute a fait envoyer quatre vidéos
    # en rafale (~143 000 jetons en moins d'une minute) et provoqué des 429 —
    # attribués à tort au plafond journalier, alors que celui-ci indiquait 2/20.
    # À 264 jetons par image en MEDIA_RESOLUTION_HIGH, une vidéo de 5 minutes
    # consomme 81 000 jetons : les deux tiers du budget d'une minute, à elle seule.
    "gemini-3.6-flash": Modele("gemini-3.6-flash", "gemini", rpm=5, rpd=20, tpm=125_000),
    "gemini-3.5-flash-lite": Modele("gemini-3.5-flash-lite", "gemini", rpm=15, rpd=500, tpm=250_000),
    "gemma-4-31b-it": Modele("gemma-4-31b-it", "gemma", rpm=30, rpd=14_400, tpm=16_000),
}


# ─────────────────────────────────────────────────────────────────────────────
# Utilitaires
# ─────────────────────────────────────────────────────────────────────────────

def cle_api() -> str:
    chemin = f"{RACINE}/.env"
    if not os.path.exists(chemin):
        sys.exit(f"Fichier {chemin} absent. Il doit contenir GOOGLE_API_KEY=…")
    for ligne in open(chemin):
        if ligne.startswith("GOOGLE_API_KEY="):
            valeur = ligne.split("=", 1)[1].strip()
            if valeur:
                return valeur
    sys.exit("GOOGLE_API_KEY vide ou absent du .env")


def duree_s(chemin: str) -> float:
    sortie = subprocess.run(
        ["ffprobe", "-v", "quiet", "-show_entries", "format=duration", "-of", "csv=p=0", chemin],
        capture_output=True, text=True,
    ).stdout.strip()
    return float(sortie) if sortie else 0.0


def nom_canonique(fichier: str) -> str:
    """Retrouve le nom du rush derrière les suffixes de proxy, pour apparier les jeux."""
    base = os.path.splitext(fichier)[0]
    return re.sub(r"_(converted|proxy)$", "", base)


def echantillonnage(duree: float) -> tuple[float, int]:
    """Règle de Rémi → (fps à demander, nombre d'images attendu)."""
    if duree <= 0:
        return 1.0, 1
    if duree < 64:
        return 1.0, max(1, math.ceil(duree))
    return 64.0 / duree, 64


# ─────────────────────────────────────────────────────────────────────────────
# Envoi des fichiers (Files API) — mutualisé entre modèles Gemini
# ─────────────────────────────────────────────────────────────────────────────

def _cache_envois() -> dict:
    os.makedirs(CACHE, exist_ok=True)
    chemin = f"{CACHE}/fichiers_envoyes.json"
    if os.path.exists(chemin):
        try:
            return json.load(open(chemin))
        except json.JSONDecodeError:
            return {}
    return {}


def _ecrire_cache_envois(donnees: dict) -> None:
    json.dump(donnees, open(f"{CACHE}/fichiers_envoyes.json", "w"), indent=2)


def a_du_son(chemin: str) -> bool:
    return bool(subprocess.run(
        ["ffprobe", "-v", "quiet", "-select_streams", "a", "-show_entries",
         "stream=codec_name", "-of", "csv=p=0", chemin],
        capture_output=True, text=True).stdout.strip())


def preparer_video(chemin: str) -> str:
    """Renvoie une version muette du proxy, en la fabriquant si besoin.

    Gemini analyse aussi la bande son (32 tokens par seconde). Si on la laissait, une
    description pourrait venir de ce que le modèle ENTEND — « on arrive au bivouac » —
    et on créditerait la vision de ce qui relève de l'écoute. Comme EditMind a déjà
    toute la parole par ailleurs, on n'y perd rien. La piste vidéo est recopiée telle
    quelle (`-c:v copy`) : aucun ré-encodage, aucune perte, quelques secondes.
    """
    if not a_du_son(chemin):
        return chemin
    dossier = f"{CACHE}/muet"
    os.makedirs(dossier, exist_ok=True)
    sortie = f"{dossier}/{os.path.splitext(os.path.basename(chemin))[0]}_muet.mp4"
    if not os.path.exists(sortie) or os.path.getmtime(sortie) < os.path.getmtime(chemin):
        print("    (copie muette…)", end="", flush=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", chemin,
                        "-c:v", "copy", "-an", sortie], check=True)
        print(" faite")
    return sortie


def televerser(chemin: str, api_key: str) -> dict:
    """Envoie une vidéo et attend qu'elle soit traitée. Réutilise un envoi récent."""
    cache = _cache_envois()
    empreinte = f"{chemin}:{os.path.getsize(chemin)}"
    if empreinte in cache:
        infos = cache[empreinte]
        # Les fichiers expirent au bout de 48 h côté Google : on revérifie.
        r = requests.get(f"{BASE}/v1beta/{infos['name']}",
                         headers={"x-goog-api-key": api_key}, timeout=60)
        if r.status_code == 200 and r.json().get("state") == "ACTIVE":
            print(f"    (déjà envoyé, réutilisé)")
            return r.json()
        del cache[empreinte]

    taille = os.path.getsize(chemin)
    if taille > TAILLE_MAX_ENVOI:
        raise RuntimeError(f"{taille/1e9:.1f} Go > limite de 2 Go du palier gratuit")

    print(f"    envoi ({taille/1e6:.0f} Mo)…", end="", flush=True)
    r = requests.post(
        f"{BASE}/upload/v1beta/files",
        headers={
            "x-goog-api-key": api_key,
            "X-Goog-Upload-Protocol": "resumable",
            "X-Goog-Upload-Command": "start",
            "X-Goog-Upload-Header-Content-Length": str(taille),
            "X-Goog-Upload-Header-Content-Type": "video/mp4",
            "Content-Type": "application/json",
        },
        json={"file": {"display_name": os.path.basename(chemin)}},
        timeout=120,
    )
    r.raise_for_status()
    url = r.headers.get("X-Goog-Upload-URL")
    if not url:
        raise RuntimeError("la Files API n'a pas renvoyé d'URL d'envoi")

    with open(chemin, "rb") as f:
        r = requests.post(
            url,
            headers={"X-Goog-Upload-Offset": "0", "X-Goog-Upload-Command": "upload, finalize"},
            data=f, timeout=3600,
        )
    r.raise_for_status()
    fichier = r.json()["file"]

    for _ in range(150):  # la vidéo doit être décodée côté Google avant usage
        if fichier.get("state") == "ACTIVE":
            break
        time.sleep(2)
        fichier = requests.get(f"{BASE}/v1beta/{fichier['name']}",
                               headers={"x-goog-api-key": api_key}, timeout=60).json()
    if fichier.get("state") != "ACTIVE":
        raise RuntimeError(f"fichier jamais prêt (état={fichier.get('state')})")
    print(" prêt")

    cache[empreinte] = {"name": fichier["name"], "uri": fichier["uri"],
                        "mimeType": fichier["mimeType"]}
    _ecrire_cache_envois(cache)
    return fichier


def extraire_images(chemin: str, n: int, dossier: str, hauteur: int = 720,
                    nettes: bool = False) -> list[str]:
    """n images réparties à intervalles égaux, redimensionnées à `hauteur` pixels.

    L'extraction se fait par **recherche directe** (`-ss` avant `-i`, une image à la fois)
    plutôt qu'en décodant tout le fichier : sur un original 4K HEVC 50p de dix minutes, la
    seconde méthode prendrait plusieurs minutes par rush. Le décodage matériel
    (videotoolbox) est utilisé quand il est disponible.
    """
    os.makedirs(dossier, exist_ok=True)
    existantes = sorted(f"{dossier}/{f}" for f in os.listdir(dossier) if f.endswith(".jpg"))
    duree = duree_s(chemin)
    if len(existantes) == n:
        return existantes
    for f in existantes:
        os.remove(f)
    for i in range(n):
        # Milieu de chaque tranche : même répartition que le filtre fps, mais atteignable
        # par recherche directe.
        t = duree * (i + 0.5) / n
        if nettes:
            # Chaîne « propre » : l'image sort du 4K quasi non compressé de l'original,
            # elle est réduite avec Lanczos (filtre le plus fidèle sur les détails fins,
            # là où une réduction brutale les efface), en calculant en pleine précision
            # de chrominance, puis enregistrée en JPEG de qualité maximale.
            # Sert à tester si c'est la compression du proxy qui abîme les petits
            # détails — les numéros de dossard, le texte sur les vêtements.
            filtres = (f"scale=-2:{hauteur}:flags=lanczos+accurate_rnd+full_chroma_int"
                       f":in_range=full:out_range=full")
            args = ["-vf", filtres, "-q:v", "1", "-qmin", "1"]
        else:
            args = ["-vf", f"scale=-2:{hauteur}", "-q:v", "2"]
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-hwaccel", "videotoolbox",
             "-ss", f"{t:.3f}", "-i", chemin, "-frames:v", "1",
             *args, f"{dossier}/img_{i:03d}_t{int(t//60):02d}m{t%60:06.3f}s.jpg"],
            check=True,
        )
    return sorted(f"{dossier}/{f}" for f in os.listdir(dossier) if f.endswith(".jpg"))


# ─────────────────────────────────────────────────────────────────────────────
# Débit : on attend plutôt que de se faire refuser
# ─────────────────────────────────────────────────────────────────────────────

def attendre_creneau(m: Modele, tokens_prevus: int) -> None:
    while True:
        maintenant = time.time()
        m.horodatages = [(t, k) for t, k in m.horodatages if maintenant - t < 60]
        requetes = len(m.horodatages)
        tokens = sum(k for _, k in m.horodatages)
        if requetes < m.rpm and tokens + tokens_prevus <= m.tpm:
            return
        plus_ancien = min(t for t, _ in m.horodatages)
        pause = max(1.0, 61 - (maintenant - plus_ancien))
        print(f"    (plafond {m.ident} atteint : {requetes}/{m.rpm} req, "
              f"{tokens}/{m.tpm} tokens — pause {pause:.0f} s)")
        time.sleep(pause)


# ─────────────────────────────────────────────────────────────────────────────
# Appel du modèle
# ─────────────────────────────────────────────────────────────────────────────

def appeler(m: Modele, parties: list, api_key: str,
            budget: str = "MEDIA_RESOLUTION_LOW") -> tuple[dict, float]:
    """Appelle le modèle avec reprise sur les erreurs passagères (429, 5xx)."""
    corps = {
        "contents": [{"parts": parties}],
        "generationConfig": {
            "maxOutputTokens": MAX_TOKENS_SORTIE,
            # Indispensable pour Gemma (66 tokens/image au lieu de ~260) ; sans effet
            # sur la vidéo Gemini, qui est déjà à ce budget par défaut. On le pose pour
            # que les deux familles soient comparées au même niveau de détail.
            "mediaResolution": budget,
        },
    }
    attente = 10
    for tentative in range(1, 6):
        depart = time.time()
        try:
            r = requests.post(
                f"{BASE}/v1beta/models/{m.ident}:generateContent",
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=corps, timeout=240,
            )
        except requests.RequestException as e:
            print(f"    réseau ({e}) — nouvelle tentative dans {attente} s")
            time.sleep(attente); attente = min(attente * 2, 300); continue

        ecoule = time.time() - depart
        if r.status_code == 200:
            return r.json(), ecoule
        if r.status_code in (429, 500, 502, 503, 504):
            print(f"    HTTP {r.status_code} (tentative {tentative}/5) — "
                  f"nouvelle tentative dans {attente} s")
            time.sleep(attente); attente = min(attente * 2, 300); continue
        raise RuntimeError(f"HTTP {r.status_code} : {r.text[:400]}")
    raise RuntimeError("échec après 5 tentatives")


def texte_reponse(reponse: dict) -> str:
    """Le texte utile seulement : on écarte les parties de raisonnement de Gemma."""
    candidats = reponse.get("candidates") or [{}]
    parties = candidats[0].get("content", {}).get("parts", []) or []
    return "".join(p.get("text", "") for p in parties if not p.get("thought"))


# ─────────────────────────────────────────────────────────────────────────────
# Boucle principale
# ─────────────────────────────────────────────────────────────────────────────

def inventorier(jeux: list[str]) -> dict[str, dict[str, str]]:
    """{nom_du_rush: {nom_du_jeu: chemin}} — n'apparie que ce qui existe vraiment."""
    trouve: dict[str, dict[str, str]] = {}
    for jeu in jeux:
        dossier = f"{RACINE}/{jeu}"
        if not os.path.isdir(dossier):
            print(f"⚠ jeu absent, ignoré : {jeu}")
            continue
        for f in sorted(os.listdir(dossier)):
            if f.startswith(".") or not f.lower().endswith((".mp4", ".mov", ".mxf", ".m4v")):
                continue
            nom = nom_canonique(f)
            if nom in EXCLUS:
                continue
            trouve.setdefault(nom, {})[jeu] = f"{dossier}/{f}"
    return trouve


def charger_metadonnees() -> dict:
    """Métadonnées vérifiées, exportées de la base (voir metadonnees_rushes.json).

    L'heure vient de `file_timing_resolved`, pas de l'horodatage du fichier : sur un des
    rushes de test l'écart atteint 7 h 25, et une caméra avait gardé une date de 2025.
    """
    chemin = f"{RACINE}/metadonnees_rushes.json"
    if not os.path.exists(chemin):
        return {}
    return {m["rush"]: m for m in json.load(open(chemin))}


def charger_transcriptions() -> dict:
    chemin = f"{RACINE}/transcriptions_rushes.json"
    if not os.path.exists(chemin):
        return {}
    return {t["rush"]: t for t in json.load(open(chemin))}


def lancer(rushes, jeux, modeles, modes, api_key, a_blanc, avec_son=False,
           avec_transcription=False, source_4k=False, budget="low", images_max=64,
           images_nettes=False, horodater=False, repetition=0):
    budget_visuel = f"MEDIA_RESOLUTION_{budget.upper()}"
    tokens_par_image = {"low": 66, "medium": 258, "high": 258}.get(budget, 66)
    metadonnees = charger_metadonnees()
    transcriptions = charger_transcriptions() if avec_transcription else {}
    besoin_originaux = source_4k or images_nettes
    originaux = (inventorier(["RUSHES_ORIGINAUX"]).items() if besoin_originaux else {})
    originaux = ({k: v["RUSHES_ORIGINAUX"] for k, v in originaux} if besoin_originaux else {})
    # Le suffixe distingue les variantes dans les noms de fichiers : sans lui, une
    # deuxième manche écraserait — ou pire, ferait ignorer — la première.
    suffixe = ("+son" if avec_son else "") + ("+transcript" if avec_transcription else "") \
        + ("+nettes" if images_nettes else "") + ("+4k" if source_4k else "") + (f"+{budget}" if budget != "low" else "") \
        + (f"+{images_max}img" if images_max != 64 else "") \
        + ("+horodate" if horodater else "") + (f"+rep{repetition}" if repetition else "")
    os.makedirs(RESULTATS, exist_ok=True)
    index = f"{RESULTATS}/_index.csv"
    nouveau = not os.path.exists(index)
    fichier_index = open(index, "a", newline="", encoding="utf-8")
    ecrivain = csv.writer(fichier_index)
    if nouveau:
        ecrivain.writerow(["horodatage", "rush", "jeu_proxy", "modele", "mode", "statut",
                           "duree_video_s", "images", "tokens_entree", "tokens_sortie",
                           "tokens_pensee", "secondes", "caracteres", "fichier"])

    faits = 0
    for rush, par_jeu in sorted(rushes.items()):
        for jeu in jeux:
            chemin = par_jeu.get(jeu)
            if not chemin:
                continue
            duree = duree_s(chemin)
            fps, n_images = echantillonnage(duree)
            if n_images != images_max and images_max != 64:
                # Grille de mesure : on impose le nombre d'images demandé, au-dessus comme
                # en dessous de la règle par défaut.
                n_images, fps = images_max, images_max / duree

            for nom_modele in modeles:
                m = MODELES[nom_modele]
                for mode in modes:
                    prefixe = f"{rush}__{jeu}__{nom_modele}__{mode}{suffixe}"
                    deja = [f for f in os.listdir(RESULTATS)
                            if f.startswith(prefixe + "__") and f.endswith(".json")]
                    if any(json.load(open(f"{RESULTATS}/{f}")).get("statut") == "ok"
                           for f in deja):
                        print(f"· déjà fait, ignoré : {prefixe}")
                        continue

                    print(f"\n▸ {rush} | {jeu} | {nom_modele} | {mode}")
                    print(f"    {duree:.0f} s → {n_images} images (fps={fps:.4f})")
                    invite = construire_invite(mode, rush, metadonnees, transcriptions, horodater)
                    if a_blanc:
                        faits += 1
                        continue

                    horodatage = datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")
                    statut, reponse, ecoule = "ok", None, 0.0
                    dossier_images = None
                    try:
                        if m.famille == "gemini":
                            source = chemin if avec_son else preparer_video(chemin)
                            fichier = televerser(source, api_key)
                            partie = {"file_data": {"mime_type": fichier["mimeType"],
                                                    "file_uri": fichier["uri"]}}
                            if duree >= 64:  # sinon on laisse le défaut de 1 image/s
                                partie["video_metadata"] = {"fps": round(fps, 6)}
                            parties = [partie, {"text": invite}]
                        else:
                            src = originaux.get(rush, chemin) if (source_4k or images_nettes) else chemin
                            etiq = ("NETTES720" if images_nettes else
                                    "ORIGINAL4K" if source_4k else jeu)
                            dossier_images = (f"{CACHE}/images/{rush}__{etiq}"
                                              f"__{n_images}__{budget}")
                            images = extraire_images(
                                src, n_images, dossier_images,
                                hauteur=720 if images_nettes else (2160 if source_4k else 720),
                                nettes=images_nettes)
                            parties = []
                            for k, img in enumerate(images):
                                if horodater:
                                    # Le modèle ne reçoit aucun nom de fichier : sans cette
                                    # étiquette, il ignore où chaque image se situe dans le
                                    # temps et déduit un espacement — juste quand les images
                                    # sont rapprochées, faux quand elles sont espacées.
                                    t = duree * (k + 0.5) / n_images
                                    parties.append({"text": f"[{int(t//60):02d}:{int(t%60):02d}]"})
                                parties.append({"inline_data": {
                                    "mime_type": "image/jpeg",
                                    "data": base64.b64encode(open(img, "rb").read()).decode()}})
                            parties.append({"text": invite})

                        # 66 tokens par image, mesuré — plus une marge pour le raisonnement.
                        attendre_creneau(m, n_images * tokens_par_image + 1500)
                        reponse, ecoule = appeler(m, parties, api_key, budget_visuel)
                        m.horodatages.append(
                            (time.time(), reponse.get("usageMetadata", {}).get("totalTokenCount", 0))
                        )
                    except Exception as e:  # on note et on continue : un raté ne bloque pas la série
                        statut = f"echec: {e}"
                        print(f"    ✗ {statut}")

                    base = f"{RESULTATS}/{prefixe}__{horodatage}"
                    json.dump(
                        {"rush": rush, "jeu_proxy": jeu, "modele": nom_modele,
                         "mode": mode + suffixe,
                         "invite": invite, "fichier_envoye": chemin,
                         "duree_video_s": round(duree, 2), "images_demandees": n_images,
                         "fps_demande": round(fps, 6), "statut": statut,
                         "secondes": round(ecoule, 2), "horodatage": horodatage,
                         "reponse_api": reponse},
                        open(f"{base}.json", "w"), ensure_ascii=False, indent=2,
                    )
                    texte = texte_reponse(reponse) if reponse else ""
                    if texte:
                        open(f"{base}.txt", "w", encoding="utf-8").write(texte)
                        print(f"    ✓ {len(texte)} caractères en {ecoule:.0f} s")

                    u = (reponse or {}).get("usageMetadata", {})
                    ecrivain.writerow([horodatage, rush, jeu, nom_modele, mode + suffixe, statut,
                                       round(duree, 1), n_images,
                                       u.get("promptTokenCount"), u.get("candidatesTokenCount"),
                                       u.get("thoughtsTokenCount"), round(ecoule, 1),
                                       len(texte), os.path.basename(base) + ".json"])
                    fichier_index.flush()
                    faits += 1

    fichier_index.close()
    return faits


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--jeux", nargs="+", default=["PROXIES_EXISTANTS"],
                   help="dossiers de proxies à comparer")
    p.add_argument("--modeles", nargs="+", default=list(MODELES),
                   choices=list(MODELES))
    p.add_argument("--modes", nargs="+", default=["ouvert"], choices=list(MODES))
    p.add_argument("--rushes", nargs="*", default=None,
                   help="limiter à certains rushes (nom sans suffixe de proxy)")
    p.add_argument("--son", action="store_true",
                   help="envoie la bande son (Gemini uniquement ; Gemma ne recoit que des images)")
    p.add_argument("--transcription", action="store_true",
                   help="injecte la transcription EditMind dans le prompt (mode guide)")
    p.add_argument("--source-4k", action="store_true",
                   help="extrait les images des originaux 4K au lieu des proxies (Gemma)")
    p.add_argument("--images-nettes", action="store_true",
                   help="images tirees du 4K original, reduites en 720p au filtre Lanczos, "
                        "JPEG qualite maximale (teste si la compression du proxy abime les details)")
    p.add_argument("--budget", default="low", choices=["low", "medium", "high"],
                   help="tokens par image : low/medium=66, high=280")
    p.add_argument("--images-max", type=int, default=64,
                   help="plafond d images par rush (baisser si budget eleve, cf. 16k tokens/min)")
    p.add_argument("--horodater", action="store_true",
                   help="precede chaque image de son instant reel [MM:SS] dans la requete")
    p.add_argument("--repetition", type=int, default=0,
                   help="numero de tirage : permet de rejouer une meme condition")
    p.add_argument("--dry-run", action="store_true",
                   help="montre ce qui serait fait, sans rien envoyer")
    a = p.parse_args()

    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        sys.exit("ffmpeg et ffprobe sont nécessaires.")

    rushes = inventorier(a.jeux)
    if a.rushes:
        rushes = {k: v for k, v in rushes.items() if k in a.rushes}
    if not rushes:
        sys.exit("aucun rush trouvé.")

    total = sum(len(set(a.jeux) & set(v)) for v in rushes.values()) * len(a.modeles) * len(a.modes)
    print(f"{len(rushes)} rushes × {len(a.jeux)} jeu(x) × {len(a.modeles)} modèle(s) "
          f"× {len(a.modes)} mode(s) = {total} appels au maximum")
    for nom in a.modeles:
        m = MODELES[nom]
        print(f"  {nom:<24} {m.rpm} req/min, {m.rpd} req/jour, {m.tpm} tokens/min")
    print()

    if a.son and any(MODELES[m].famille != "gemini" for m in a.modeles):
        sys.exit("--son ne vaut que pour les modeles Gemini : Gemma ne recoit que des images.")
    faits = lancer(rushes, a.jeux, a.modeles, a.modes,
                   None if a.dry_run else cle_api(), a.dry_run,
                   avec_son=a.son, avec_transcription=a.transcription,
                   source_4k=a.source_4k, budget=a.budget, images_max=a.images_max,
                   images_nettes=a.images_nettes, horodater=a.horodater,
                   repetition=a.repetition)
    print(f"\n{faits} appels traités. Résultats bruts : {RESULTATS}")


if __name__ == "__main__":
    main()
