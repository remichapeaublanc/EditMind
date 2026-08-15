#!/usr/bin/env python3
"""worker.py — boucle de traitement du module vision.

Deux étages pipelinés : trois fils extraient les images (le travail lourd qui
sature les cœurs du serveur) pendant qu'un seul fil appelle l'API Google, afin
de ne jamais dépasser les quotas du palier gratuit. Une file bornée (2-3 rushes
d'avance) coupe le producteur du consommateur : sans plafond, les trois
extracteurs iraient plus vite que le débit de l'API, rempliraient toute la
RAM/mémoire vive et satureraient tous les cœurs du NAS qui fait aussi tourner
la production.

Ce qu'il fait, dans l'ordre :
  1. prend une tâche de `vision_jobs` de façon atomique (SKIP LOCKED, pas de
     prise en double entre deux workers) ;
  2. extrait les images du rush — VAAPI avec repli logiciel, méthode selon la
     durée (< 64 s : un seul passage fps ; ≥ 64 s : 64 recherches directes) ;
  3. appelle le modèle avec horodatage [MM:SS] avant chaque image ;
  4. archive la réponse brute, écrit analyses/segments/observations, crée le
     job Gemini s'il y a une observation plausible, pose files.vision_status.

Reprise : tentative += 1 puis `prochaine_le = maintenant + 3^tentatives s`,
`echec` après 5 tentatives. Quotas lus dans `vision_quota` (jour Pacifique, seul
fuseau où Google remet ses compteurs à zéro). Contrôle via `vision_controle`
(1 ligne : en_marche / pause / arrete — pause et arrete mettent tous deux la
boucle en attente, seul un docker stop, via SIGTERM, fait sortir le processus).

Le tout s'appuie sur les briques déjà éprouvées de `bench_description.py`
(invite, échantillonnage, extraction ffmpeg, appel avec reprise, texte utile de
la réponse) — réutilisées, jamais recopiées.

Usage :
    python3 worker.py --moteur gemma-4-31b-it
    python3 worker.py --limite 25                 # la répétition sur 200 rushes
    python3 worker.py --une-seule                 # pour vérifier à la main
    python3 worker.py --remplir-file              # crée les jobs Gemma manquants
"""

from __future__ import annotations

import argparse
import base64
import json
import math
import os
import queue
import re
import requests
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Le dossier des fonctions vitrine du banc d'essai est dans le même répertoire.
_ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ICI)

from editmind_client import get_db  # noqa: E402  (règle n°1 du projet)

from bench_description import (  # noqa: E402  — réutilisé, pas recopié
    BASE,
    CAMERAS,
    MAX_TOKENS_SORTIE,
    MODELES,
    construire_invite,
    echantillonnage,
    phase_evenement,
    televerser,
    texte_reponse,
)

from proxy_hq import produire_proxy_hq  # noqa: E402  — déjà extrait dans son module

from parse_description import (  # noqa: E402
    ajouter_plausible,
    decouper_segments,
    extraire_observations,
    extraire_resume,
)

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

MODE_VISION = "guide"     # le seul mode qui cherche les numéros (pas « ouvert »)
HORODATAGE = True          # obligatoire : fait passer l'erreur de timecode à ~1 %

PROMPT_VERSION = "vision-v5-20260812"

# Gabarits d'invite, lus sur disque : le texte du prompt est de la matière de
# travail, pas du code. Il se relit, se compare et se rejoue sans redéployer.
GABARIT_GEMMA = "prompt_v5_complet.txt"
GABARIT_GEMINI = "prompt_gemini_ouvert.txt"


def lire_gabarit(nom: str) -> str:
    chemin = os.path.join(_ICI, nom)
    if not os.path.exists(chemin):
        raise RuntimeError(f"gabarit d'invite absent : {chemin}")
    return open(chemin, encoding="utf-8").read()

MOTEUR_GEMMA = "gemma-4-31b-it"
MOTEUR_GEMINI = "gemini-3.6-flash"
MOTEURS = (MOTEUR_GEMMA, MOTEUR_GEMINI)

# Extraction.
VAAPI_OPTS = ["-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128"]
LIBVA = {"LIBVA_DRIVER_NAME": "iHD"}   # donné en plus de os.environ à ffmpeg
HAUTEUR = 720
SCALE = (f"scale=-2:{HAUTEUR}:flags=lanczos+accurate_rnd+full_chroma_int")
SEUIL_64 = 64.0          # en dessous : un seul passage fps ; au-dessus : 64 seeks

# Deux-trois rushes d'avance entre extraction et appel API : assez pour ne
# jamais laisser l'API attendre, pas assez pour saturer les cœurs.
TAILLE_VIVIER = 3

# Délai d'expiration de l'appel (déjà posé à 240 s dans bench appeler()).
TIMEOUT_API_S = 240

# Plafond de tokens en sortie. Le banc d'essai travaille à 4 000, valeur sous
# laquelle toute la campagne de mesures a été menée — on ne la touche pas là-bas.
# Mais un rush de 35 minutes l'a atteinte en conditions réelles
# (`finishReason=MAX_TOKENS`, description tronquée à 4 005 caractères) : sur les
# 47 rushes de plus d'un quart d'heure du corpus, la troncature serait la règle,
# et ce sont les rushes les plus riches. Sortie moyenne mesurée : 405 tokens,
# maximum 1 364 — relever le plafond ne coûte donc rien sur l'immense majorité,
# il évite seulement de couper les rares descriptions longues.
MAX_TOKENS_SORTIE_WORKER = 8192

DOSSIER_VISION = Path(os.environ.get("VISION_DATA", "/data/vision"))

# Proxy haute qualité (HEVC 720p) que Gemini reçoit en vidéo native via la
# Files API — produit par `produire_proxy_hq` (proxy_hq.py), source unique.
DOSSIER_WORK = Path(os.environ.get("VISION_WORK", "/vision_work"))
DOSSIER_PROXY_HQ = DOSSIER_WORK / "proxies_hq"

# Les images extraites vivent HORS du docker, sur le cache : ~69 Go projetés sur
# les 6 567 rushes, à côté des rushes eux-mêmes plutôt que dans l'appdata que
# sauvegarde le projet. Les archives JSON, elles, restent dans le docker — ce
# sont les preuves, elles sont légères et doivent suivre la sauvegarde.
DOSSIER_IMAGES = DOSSIER_WORK / "images"

VIDEO_EXT = {".mp4", ".mov", ".mxf", ".m4v", ".mts", ".m2ts",
             ".avi", ".mpg", ".mpeg", ".3gp", ".insv"}

# Estimate qui alimente le plafond de tokens/minute (mesuré dans le banc : 66
# tokens par image, + marge pour le raisonnement et le texte de sortie).
TOKENS_PAR_IMAGE = 66
MARGE_TOKENS = 1500

# Cadence de la vidéo native Gemini pour tenir sous le plafond de jetons par
# minute (120 000 sur les 125 000 du palier, marge pour raisonnement et sortie).
PLAFOND_JETONS_GEMINI = 120_000
# 264 jetons par image est MESURÉ — 13 992 jetons pour 52,8 s, 81 048 pour 307 s.
JETONS_PAR_IMAGE_HIGH = 264


def cle_api() -> str:
    valeur = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not valeur:
        sys.exit("GOOGLE_API_KEY est vide dans l'environnement.")
    return valeur


def horodatage() -> str:
    return datetime.now(timezone.utc).astimezone().strftime("%Y%m%d-%H%M%S")


def jour_pacifique() -> object:
    return datetime.now(ZoneInfo("America/Los_Angeles")).date()


def journal(etape: str, *args) -> None:
    """Une ligne horodatée par étape : la date du dernier écrit suffit à dire
    si la boucle avance (un processus vivant n'est pas un processus qui
    travaille)."""
    msg = " ".join(str(a) for a in args)
    print(f"[{horodatage()}] {etape} {msg}".rstrip(), flush=True)


# ─────────────────────────────────────────────────────────────────────────────
# Prise de tâche atomique + échec/reprise
# ─────────────────────────────────────────────────────────────────────────────

SQL_PRISE = """
UPDATE vision_jobs SET statut='en_cours', debut_le=now()
WHERE id = (SELECT id FROM vision_jobs
            WHERE moteur=%s AND statut='en_attente'
              AND (prochaine_le IS NULL OR prochaine_le <= now())
            ORDER BY priorite DESC, id
            FOR UPDATE SKIP LOCKED LIMIT 1)
RETURNING id, file_id, moteur, tentatives
"""
MAX_TENTATIVES = 5
INTERVALLE_REPRISE = 3   # prochaine_le = maintenant + 3^tentatives


def prendre_tache(conn, moteur: str) -> dict | None:
    return conn.execute(SQL_PRISE, (moteur,)).fetchone()


def echouer_job(host, job: dict, moteur: str, message: str,
                definitif: bool = False) -> None:
    """Marque un échec. `definitif=True` → échec du premier coup, sans reprise,
    quel que soit le nombre de tentatives (réservé à Gemini). Sinon reprise
    exponentielle (3^tentatives) jusqu'à MAX_TENTATIVES."""
    tentatives = (job.get("tentatives") or 0) + 1
    final = definitif or (tentatives > MAX_TENTATIVES)
    statut = "echec" if final else "en_attente"
    with get_db(host) as conn:
        conn.execute(
            "UPDATE vision_jobs SET statut=%s, tentatives=%s, erreur=%s, "
            "  prochaine_le=NOW() + make_interval(secs=>%s), debut_le=NULL, "
            "  fin_le = CASE WHEN %s THEN NOW() ELSE NULL END "
            "WHERE id=%s",
            (statut, tentatives, message[:2000], 3 ** tentatives, final, job["id"]))
        journal("echec", job["id"], f"t{tentatives}/{MAX_TENTATIVES}",
                "→" + statut, f"({message[:160]})")
        if final:
            conn.execute("UPDATE files SET vision_status='echec' WHERE id=%s",
                         (job["file_id"],))


def requeue(host, item: dict) -> None:
    """Remet en attente une tâche déjà « en_cours » non terminée
    (arrêt propre, ou quota journalier atteint → on attendra l'autre moteur)."""
    with get_db(host) as conn:
        conn.execute(
            "UPDATE vision_jobs SET statut='en_attente', debut_le=NULL "
            "WHERE id=%s", (item["job_id"],))


def recuperer_orphelines(host) -> None:
    """Au démarrage : une tâche laissée « en_cours » par un arrêt brutal doit
    redevenir prenable. On ne touche que les tâches qui attendent depuis plus
    de 30 min (ne pas voler le travail d'un autre worker actif)."""
    with get_db(host) as conn:
        conn.execute(
            "UPDATE vision_jobs SET statut='en_attente', debut_le=NULL "
            "WHERE statut='en_cours' AND debut_le < NOW() - interval '30 minutes' "
            "AND moteur = ANY(%s)",
            (list(MOTEURS),))


# ─────────────────────────────────────────────────────────────────────────────
# Quotas (vision_quota, jour Pacifique) + contrôle en process
# ─────────────────────────────────────────────────────────────────────────────

class Controle:
    """État partagé entre les producteurs (extraction) et le consommateur (API)."""

    def __init__(self, host, moteurs, api_key, limite):
        self.host = host
        self.moteurs = moteurs
        self.api_key = api_key
        self.limite = limite
        self.arret = threading.Event()          # arrete → sortie propre
        self.gare: dict[str, object] = {}       # moteur → jour où il a été mis en attente
        self.hist: dict[str, list] = {m: [] for m in MOTEURS}  # (ts, tokens) / 60 s
        # 429 consécutifs par moteur : sert de filet quand le corps de l'erreur
        # ne permet plus de distinguer plafond par minute et plafond par jour.
        self.consecutifs_429: dict[str, int] = {m: 0 for m in MOTEURS}
        # Nombre de fois où chaque fil a dû être relevé après une exception.
        # Zéro partout est l'état normal ; une valeur qui grimpe signale une
        # panne récurrente qu'il faut aller voir.
        self.reprises_fils: dict[str, int] = {}
        self.total_traites = 0
        self.verrou_gare = threading.Lock()
        # Une file bornée PAR moteur : les moteurs avancent à leur débit, sans
        # se bloquer mutuellement (Gemma finit ses 205 rushes avant que Gemini
        # ne commence si on les met en séquence sur une même file).
        self.queues: dict[str, queue.Queue] = {
            m: queue.Queue(maxsize=TAILLE_VIVIER) for m in MOTEURS}
        self.en_cours: set = set()
        self.verrou_en_cours = threading.Lock()
        # Une seule requête Gemini par minute maximum : quatre envois en rafale
        # ont provoqué des 429 en cascade le 2026-08-12. Ce verrou en dur est
        # distinct du plafond par minute de `verif_quota`.
        self.dernier_appel_gemini = 0.0
        self.verrou_gemini = threading.Lock()

    def est_garé(self, moteur: str) -> bool:
        with self.verrou_gare:
            jour = self.gare.get(moteur)
            if jour is None:
                return False
            if jour != jour_pacifique():       # le compteur Google a été remis à zéro
                del self.gare[moteur]
                journal("reprise", moteur, "nouveau jour Pacifique")
                return False
            return True

    def garer(self, moteur: str) -> None:
        with self.verrou_gare:
            self.gare[moteur] = jour_pacifique()
        journal("attente", moteur, "quota journalier atteint — file en attente")

    def ajouter_en_cours(self, job_id: int) -> None:
        with self.verrou_en_cours:
            self.en_cours.add(job_id)

    def retirer_en_cours(self, job_id: int) -> None:
        with self.verrou_en_cours:
            self.en_cours.discard(job_id)

    def requeue_en_cours(self) -> None:
        with self.verrou_en_cours:
            orphelins = list(self.en_cours)
            self.en_cours.clear()
        for ident in orphelins:
            requeue(self.host, {"job_id": ident})


def _tokens_estimes(n_images: int) -> int:
    return n_images * TOKENS_PAR_IMAGE + MARGE_TOKENS


def lire_controle(host) -> str:
    with get_db(host) as conn:
        ligne = conn.execute("SELECT etat FROM vision_controle WHERE id=1").fetchone()
    return (ligne["etat"] if ligne else "arrete")


def barriere(cfg: Controle) -> bool:
    """Attends que le contrôle autorise de continuer. False = il faut sortir."""
    while True:
        if cfg.arret.is_set():
            return False
        etat = lire_controle(cfg.host)
        # Trace de tout changement d'état. Un passage inexpliqué à « arrete »
        # a été observé le 2026-08-11 sans qu'on puisse en identifier l'auteur
        # (ni le worker ni le routeur ne l'écrivent hors action explicite) ;
        # sans supervision pendant une semaine, un tel arrêt coûterait des jours.
        if etat != getattr(cfg, "dernier_etat", None):
            journal("état du contrôle", etat,
                    f"(précédent : {getattr(cfg, 'dernier_etat', 'aucun')})")
            cfg.dernier_etat = etat
        if etat == "arrete":
            # « arrete » se comporte désormais comme « pause » : la boucle
            # attend, le processus reste vivant, et il reprend dès que l'état
            # repasse à « en_marche ». Poser `cfg.arret` ici ferait sortir le
            # processus, et comme docker-compose porte `restart:
            # unless-stopped`, le container relancé relirait « arrete »,
            # ressortirait, et le tout recommencerait — un cycle de
            # redémarrages. Seul un `docker stop` (SIGTERM, qui, lui, pose
            # `cfg.arret`) fait réellement sortir le processus.
            if not getattr(cfg, "attente_arrete_averti", False):
                journal("en attente", "état 'arrete' — la boucle reste vivante ; "
                        "seul un docker stop (SIGTERM) la fera sortir")
                cfg.attente_arrete_averti = True
            # retombe dans l'attente commune ci-dessous, comme « pause ».
        if etat == "en_marche":
            return True
        # pause comme arrete : la boucle attend. On ne ressort de cette attente
        # que quand l'état repasse à « en_marche », ou que l'arrêt réel est posé
        # (SIGTERM d'un docker stop, ou `--limite` atteinte).
        time.sleep(5)


def verif_quota(cfg: Controle, moteur: str, tokens: int) -> str:
    """'ok', 'mineur' (rpm/tpm → attendre un peu) ou 'journalier' (→ garer)."""
    modele = MODELES[moteur]
    with get_db(cfg.host) as conn:
        ligne = conn.execute(
            "SELECT requetes FROM vision_quota "
            "WHERE jour_pacifique=%s AND moteur=%s",
            (jour_pacifique(), moteur)).fetchone()
    requetes_jour = ligne["requetes"] if ligne else 0
    if requetes_jour >= modele.rpd:
        return "journalier"

    maintenant = time.time()
    cfg.hist[moteur] = [(t, k) for t, k in cfg.hist[moteur] if maintenant - t < 60]
    if len(cfg.hist[moteur]) >= modele.rpm:
        return "mineur"
    if sum(k for _, k in cfg.hist[moteur]) + tokens > modele.tpm:
        return "mineur"
    return "ok"


def comptabiliser_quota(host, moteur: str, reponse: dict | None) -> None:
    u = (reponse or {}).get("usageMetadata", {}) or {}
    entree = u.get("promptTokenCount") or 0
    sortie = u.get("candidatesTokenCount") or 0
    with get_db(host) as conn:
        conn.execute(
            "INSERT INTO vision_quota (jour_pacifique, moteur, requetes, "
            "                        tokens_entree, tokens_sortie) "
            "VALUES (%s, %s, 1, %s, %s) "
            "ON CONFLICT (jour_pacifique, moteur) DO UPDATE SET "
            "  requetes=vision_quota.requetes+1, "
            "  tokens_entree=vision_quota.tokens_entree+EXCLUDED.tokens_entree, "
            "  tokens_sortie=vision_quota.tokens_sortie+EXCLUDED.tokens_sortie",
            (jour_pacifique(), moteur, entree, sortie))


def appeler_une_fois(modele, parties, api_key,
                     budget: str = "MEDIA_RESOLUTION_LOW"):
    """UNE seule requête. Rend (code_http, corps, secondes).

    corps = le JSON décodé si code 200, sinon le texte brut tronqué à 300
    caractères. code_http = 0 en cas d'erreur réseau (le corps porte alors le
    message de l'exception). Aucune reprise : le quota Gemini (20 appels/jour)
    est trop rare pour être dilapidé en réessais internes, et tout appel échec
    doit être compté tel quel.
    """
    corps = {
        "contents": [{"parts": parties}],
        "generationConfig": {
            "maxOutputTokens": MAX_TOKENS_SORTIE_WORKER,
            # Indispensable pour Gemma (66 tokens/image au lieu de ~260) ; sans
            # effet sur la vidéo Gemini, déjà à ce budget par défaut.
            "mediaResolution": budget,
        },
    }
    depart = time.time()
    try:
        r = requests.post(
            f"{BASE}/v1beta/models/{modele}:generateContent",
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json=corps, timeout=TIMEOUT_API_S,
        )
    except requests.RequestException as e:
        return 0, str(e), time.time() - depart
    secondes = time.time() - depart
    if r.status_code == 200:
        return 200, r.json(), secondes
    return r.status_code, r.text[:300], secondes


# ─────────────────────────────────────────────────────────────────────────────
# Extraction des images (VAAPI, repli logiciel, méthode selon la durée)
# ─────────────────────────────────────────────────────────────────────────────

def _extraire_une(chemin: str, t: float, k: int, dossier: str, env) -> str:
    """Une image par recherche directe (`-ss` avant `-i`), repli logiciel."""
    sortie = os.path.join(dossier, f"img_{k:03d}.jpg")
    args = (["ffmpeg", "-y", "-v", "error"] + VAAPI_OPTS
            + ["-ss", f"{t:.3f}", "-i", chemin, "-frames:v", "1",
               "-vf", SCALE, "-q:v", "1", "-qmin", "1", "-y", sortie])
    try:
        subprocess.run(args, check=True, env=env, capture_output=True, text=True)
        return "vaapi"
    except subprocess.CalledProcessError:
        sans = [a for a in args if a not in ("-hwaccel", "vaapi",
                                             "-hwaccel_device", "/dev/dri/renderD128")]
        subprocess.run(sans, check=True, env=env, capture_output=True, text=True)
        return "logiciel"


def _renommer_instant(k: int, instant: float, dossier: str) -> str:
    """`img_{k:03d}.jpg` → `img_{k:03d}_t{instant:07.2f}.jpg`.

    L'instant gravé dans le nom permet à l'interface de retrouver l'image la
    plus proche d'un timecode sans requête en base.
    """
    src = os.path.join(dossier, f"img_{k:03d}.jpg")
    dest = os.path.join(dossier, f"img_{k:03d}_t{instant:07.2f}.jpg")
    os.replace(src, dest)
    return dest


def _instant_du_nom(fichier: str) -> float | None:
    """Relit l'instant gravé dans `img_{k:03d}_t{instant:07.2f}.jpg`.

    Rend None quand le nom ne le porte pas. Les images extraites avant que
    l'instant ne soit gravé dans le nom (répétition du 11 août : `img_000.jpg`)
    doivent être ré-extraites, pas réutilisées avec un instant deviné — un
    horodatage faux est pire qu'une extraction refaite.
    """
    morceaux = fichier[:-4].rsplit("_t", 1)
    if len(morceaux) != 2:
        return None
    try:
        return float(morceaux[1])
    except ValueError:
        return None


def extraire(chemin: str, n: int, duree: float,
             dossier: str) -> tuple[list[tuple[str, float]], str]:
    """n images du rush, rangées dans `dossier`. Rend `(chemin, instant_s)` pour
    chacune, `instant_s` étant l'instant RÉELLEMENT utilisé à l'extraction.

    - < 64 s : UN SEUL passage ffmpeg avec le filtre `fps=1` (mesuré 1,4× plus
      rapide que les recherches directes sur les courts rushes) ; l'image
      d'indice k tombe à `float(k)` seconde, exactement.
    - ≥ 64 s : 64 recherches directes `-ss` avant `-i` (mesuré 3,4× plus
      rapide) ; l'instant d'indice k est `duree * (k + 0.5) / n`, celui passé
      à ffmpeg.

    Dans les deux cas : `-hwaccel vaapi -hwaccel_device /dev/dri/renderD128`
    avec `LIBVA_DRIVER_NAME=iHD` (gain 1,5×), réduction à 720 px au filtre
    Lanczos, JPEG `-q:v 1`. Repli en cascade si VAAPI échoue en refaisant la
    même commande sans `-hwaccel`. Journalise le mode utilisé.

    Les images sont CONSERVÉES (elles servent de vignettes à l'interface) et
    réutilisées si le dossier en contient déjà exactement `n` : on relit alors
    leurs instants depuis les noms de fichiers, sans ré-extraire.
    """
    os.makedirs(dossier, exist_ok=True)

    existantes = sorted(f for f in os.listdir(dossier) if f.endswith(".jpg"))
    if len(existantes) == n:
        instants = [_instant_du_nom(f) for f in existantes]
        if all(i is not None for i in instants):
            lot = [(os.path.join(dossier, f), i)
                   for f, i in zip(existantes, instants)]
            journal("extraction finie", len(lot), "images", "mode=réutilisées")
            return lot, "reutilisees"
        journal("images sans instant dans le nom — ré-extraction", dossier)

    for f in existantes:
        os.remove(os.path.join(dossier, f))
    env = dict(os.environ)
    env["LIBVA_DRIVER_NAME"] = "iHD"

    modes: list[str] = []
    lot: list[tuple[str, float]] = []
    if duree < SEUIL_64:
        modele = "%03d"
        sortie = os.path.join(dossier, f"img_{modele}.jpg")
        args = (["ffmpeg", "-y", "-v", "error"] + VAAPI_OPTS
                + ["-i", chemin, "-vf", f"fps=1,{SCALE}",
                   "-frames:v", str(n), "-q:v", "1", "-qmin", "1", "-y", sortie])
        try:
            subprocess.run(args, check=True, env=env, capture_output=True, text=True)
            modes.append("vaapi")
        except subprocess.CalledProcessError:
            sans = [a for a in args if a not in ("-hwaccel", "vaapi",
                                                 "-hwaccel_device", "/dev/dri/renderD128")]
            subprocess.run(sans, check=True, env=env, capture_output=True, text=True)
            modes.append("logiciel")
        # `fps=1` produit l'image d'indice k à l'instant k seconde, exactement.
        #
        # On parcourt les fichiers RÉELLEMENT produits, jamais `range(n)` : le
        # muxer image2 numérote à partir de 1 (pas de 0), et il rend souvent une
        # image de moins que demandé — mesuré sur 47 rushes courts sur 106.
        # Supposer le compte ferait échouer près d'un rush court sur deux.
        produites = sorted(f for f in os.listdir(dossier) if f.endswith(".jpg"))
        for i, nom in enumerate(produites):
            dest = os.path.join(dossier, f"img_{i:03d}_t{float(i):07.2f}.jpg")
            os.replace(os.path.join(dossier, nom), dest)
            lot.append((dest, float(i)))
    else:
        for k in range(n):
            t = duree * (k + 0.5) / n
            modes.append(_extraire_une(chemin, t, k, dossier, env))
            lot.append((_renommer_instant(k, t, dossier), t))

    if not lot:
        # Mieux vaut un échec explicite qu'une requête sans aucune image, que le
        # modèle honorerait par une description inventée.
        raise RuntimeError(f"aucune image extraite de {chemin} (durée {duree:.2f}s)")
    mode = "vaapi" if modes.count("vaapi") > modes.count("logiciel") else "logiciel"
    journal("extraction finie", len(lot), "images", f"mode={mode}")
    return lot, mode


# ─────────────────────────────────────────────────────────────────────────────
# Contexte d'analyse (fichier, métadonnées pour l'invite, prompt)
# ─────────────────────────────────────────────────────────────────────────────

def source_du_rush(rel_path: str) -> tuple[str, str]:
    """(chemin absolu sur le serveur, source original|proxy).

    Règle : l'original SAUF les `.insv` (Insta360 360°), illisibles par ffmpeg,
    pour lesquels on prend le proxy correspondant. La conversion du chemin suit
    la convention de proxy_utils : RUSHES/→PROXIES/, extension → `_proxy.mp4`.
    """
    if rel_path.lower().endswith(".insv"):
        if rel_path.startswith("RUSHES/"):
            rel_path = "PROXIES/" + rel_path[len("RUSHES/"):]
        else:
            rel_path = "PROXIES/" + rel_path
        stem = os.path.splitext(rel_path)[0]
        return f"/lrt/{stem}_proxy.mp4", "proxy"
    return f"/lrt/{rel_path}", "original"


def rendre_gabarit(gabarit: str, file_id: int, host) -> str:
    """Rend un gabarit d'invite COMPLET, champs de la video substitues.

    Contrairement a --consigne qui ne remplace que le bloc « CE QUE J'ATTENDS »,
    ce mode remplace la totalite du prompt : contexte de l'evenement compris.
    C'est ce qu'il faut pour tester un allegement d'ensemble, ou le contexte lui
    meme est suspecte de fournir au modele le vocabulaire qu'il hallucine.

    Les champs disponibles sont ceux que la production injecte deja :
    {camera} {camera_type} {date_reelle} {heure_reelle} {phase} {duree_s}
    """
    with get_db(host) as conn:
        r = conn.execute(
            """SELECT f.filename, f.camera, f.duration_s, f.shoot_date,
                      ftr.wall_clock_start
               FROM files f
               LEFT JOIN file_timing_resolved ftr ON ftr.file_id = f.id
               WHERE f.id = %s""", (file_id,)).fetchone()
    camera = r["camera"] or "inconnue"
    date_reelle = r["shoot_date"] or ""
    heure_reelle = ""
    if r["wall_clock_start"] is not None:
        paris = r["wall_clock_start"].astimezone(ZoneInfo("Europe/Paris"))
        date_reelle = date_reelle or paris.strftime("%Y-%m-%d")
        heure_reelle = paris.strftime("%H:%M")
    return gabarit.format(
        camera=camera,
        camera_type=CAMERAS.get(camera, "type de prise de vue non précisé"),
        date_reelle=date_reelle, heure_reelle=heure_reelle,
        phase=phase_evenement(str(date_reelle) if date_reelle else None),
        duree_s=r["duration_s"])


def preparer(conn, job: dict) -> dict:
    """Métadonnées du rush + invite du prompt (mode guide, horodaté)."""
    ligne = conn.execute(
        """SELECT f.id, f.rel_path, f.extension, f.filename, f.camera,
                  f.duration_s, f.shoot_date,
                  ftr.wall_clock_start, ftr.confidence
           FROM files f
           LEFT JOIN file_timing_resolved ftr ON ftr.file_id=f.id
           WHERE f.id=%s""", (job["file_id"],)).fetchone()
    if not ligne:
        raise RuntimeError(f"fichier {job['file_id']} introuvable")

    rush = ligne["filename"]
    duree = ligne["duration_s"] or 0.0
    date_reelle = ligne["shoot_date"] or ""
    heure_reelle = ""
    fiabilite = ligne["confidence"] or "inconnue"
    if ligne["wall_clock_start"] is not None:
        paris = ligne["wall_clock_start"].astimezone(ZoneInfo("Europe/Paris"))
        date_reelle = date_reelle or paris.strftime("%Y-%m-%d")
        heure_reelle = paris.strftime("%H:%M")

    metadonnees = {rush: {
        "camera": ligne["camera"] or "inconnue",
        "date_reelle": date_reelle,
        "heure_reelle": heure_reelle,
        "fiabilite_heure": fiabilite,
        "duree_s": duree,
    }}
    # Le gabarit v5, validé le 2026-08-12, remplace `construire_invite` du banc
    # d'essai. Ce qui a été retiré sans perte mesurée : le déroulé jour par jour
    # de l'événement, les dix marques de motos, les catégories de cylindrée, la
    # fiabilité de l'heure. 470 mots → 300.
    #
    # Ce qui a été AJOUTÉ, et qui fait toute la différence : « SI tu repères des
    # motos, il y a très certainement des numéros ou du texte visible, tu dois
    # autant que possible me les donner. » Mesuré sur 6 rushes à vérité terrain
    # connue, deux tirages par condition : 7 numéros réels sur 7, aucun inventé,
    # contre 5 sur 7 pour la formulation permissive (« tu peux me les donner »).
    #
    # L'attente est CONDITIONNÉE à la présence de motos. C'est ce qui la sépare
    # du prompt Gemini spécialisé, qui demandait de tout relever sans condition
    # et fabriquait des marques plausibles mais absentes (O'NEAL, EXAN, TRIUMPH).
    invite = rendre_gabarit(lire_gabarit(GABARIT_GEMMA), job["file_id"], None)
    chemin, source = source_du_rush(ligne["rel_path"])
    _, n_attendu = echantillonnage(duree)
    return {
        "file_id": job["file_id"], "moteur": job["moteur"],
        "chemin": chemin, "source_images": source, "duree_s": duree,
        "n_attendu": n_attendu, "invite": invite, "prompt_version": PROMPT_VERSION,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Producteurs : le vivier d'extraction
# ─────────────────────────────────────────────────────────────────────────────

def producteur(cfg: Controle, moteur: str) -> None:
    """Un des fils du vivier d'extraction, dédié à UN moteur : prend UNE tâche
    de ce moteur, sort les images, met le lot dans la file bornée de ce moteur.
    Trois de ces fils tournent en parallèle pour Gemma, un seul pour Gemini.
    « en_cours » est inscrit juste après la prise (avant l'extraction, qui peut
    durer plusieurs minutes) pour qu'aucune tâche ne reste en rade."""
    while True:
        if not barriere(cfg):
            return
        if cfg.est_garé(moteur):
            time.sleep(4)
            continue
        with get_db(cfg.host) as conn:
            job = prendre_tache(conn, moteur)
        if not job:
            time.sleep(4)
            continue
        # Dès la prise, la tâche est suivie en mémoire : si l'extraction plante
        # ou que l'arrêt tombe pendant, il reste une trace pour la relancer.
        cfg.ajouter_en_cours(job["id"])
        try:
            with get_db(cfg.host) as conn:
                info = preparer(conn, job)
            # Un rush de moins d'une seconde est inutilisable au montage : on
            # l'ignore sans même tenter d'extraire une image.
            if info["duree_s"] < 1:
                with get_db(cfg.host) as conn:
                    conn.execute("UPDATE vision_jobs SET statut='ignore', fin_le=NOW() "
                                 "WHERE id=%s", (job["id"],))
                    conn.execute("UPDATE files SET vision_status='ignore' WHERE id=%s",
                                 (info["file_id"],))
                cfg.retirer_en_cours(job["id"])
                journal("ignoré", job["id"], f"durée {info['duree_s']:.2f}s < 1s")
                continue
            if moteur == MOTEUR_GEMINI:
                # Gemini reçoit la VIDÉO native (pas des images) : on ré-encode
                # un proxy HQ depuis la source, qu'on lui enverra par la Files API.
                # `source_du_rush` rend déjà le proxy équirectangulaire pour les
                # `.insv` (ffmpeg ne lit pas ce format) — on ne le contourne pas.
                if not os.path.exists(info["chemin"]):
                    raise RuntimeError(
                        f"source absente pour Gemini (proxy manquant ?) : "
                        f"{info['chemin']}")
                os.makedirs(DOSSIER_PROXY_HQ, exist_ok=True)
                sortie_hq = str(DOSSIER_PROXY_HQ / f"{info['file_id']}_hq.mp4")
                proxy, qp, taille, dt_enc = produire_proxy_hq(
                    info["chemin"], sortie_hq, info["duree_s"])
                journal("proxy HQ", info["file_id"], f"qp{qp} {taille/1e6:.0f}Mo "
                        f"{dt_enc:.0f}s")
                lot = proxy
            else:
                lot, mode = extraire(info["chemin"], info["n_attendu"],
                                     info["duree_s"],
                                     str(DOSSIER_IMAGES / str(info["file_id"])))
            if cfg.arret.is_set():       # on ne met pas en file ce qu'on n'enverra pas
                requeue(cfg.host, {"job_id": job["id"]})
                return
            base_lot = {**info, "job_id": job["id"], "moteur": moteur,
                        "tentatives": job["tentatives"] or 0}
            # Gemini porte `video` + `n_images: 0` (pas de champ `images`) ;
            # Gemma porte `images`. Le lot est adapté pour ne jamais casser Gemma.
            if moteur == MOTEUR_GEMINI:
                base_lot.update({"video": lot, "n_images": 0,
                                 "extraction_mode": "proxy_hq"})
            else:
                base_lot.update({"images": lot, "extraction_mode": mode})
            cfg.queues[moteur].put(base_lot)
        except Exception as e:
            echouer_job(cfg.host, job, moteur, str(e))
            cfg.retirer_en_cours(job["id"])


# ─────────────────────────────────────────────────────────────────────────────
# Écriture en base d'une réponse réussie
# ─────────────────────────────────────────────────────────────────────────────

def ecrire_resultats(host, item: dict, reponse: dict, chemin_json: str,
                     duree_appel: float) -> None:
    description = texte_reponse(reponse) or ""
    u = (reponse or {}).get("usageMetadata", {}) or {}
    resume = extraire_resume(description)
    segments = decouper_segments(description)
    observations = ajouter_plausible(extraire_observations(description))
    plausible = [o for o in observations if o.get("plausible")]

    with get_db(host) as conn:
        conn.execute(
            "INSERT INTO vision_prompts (version, texte, modele_cible) "
            "VALUES (%s, %s, %s) ON CONFLICT (version) DO NOTHING",
            (item["prompt_version"], item["invite"][:20000], item["moteur"]))

        analyse = conn.execute(
            """INSERT INTO vision_analyses
                 (file_id, moteur, prompt_version, description, resume, n_images,
                  source_images, tokens_entree, tokens_sortie, tokens_pensee,
                  duree_appel_s, chemin_json)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING id""",
            (item["file_id"], item["moteur"], item["prompt_version"], description,
             resume, nombre_images(item), item["source_images"],
             u.get("promptTokenCount"), u.get("candidatesTokenCount"),
             u.get("thoughtsTokenCount"), round(duree_appel, 2), chemin_json)).fetchone()
        analyse_id = analyse["id"]

        for s in segments:
            conn.execute(
                "INSERT INTO vision_segments (analyse_id, file_id, t_debut_s, "
                "                             t_fin_s, texte) "
                "VALUES (%s,%s,%s,%s,%s)",
                (analyse_id, item["file_id"], s["t_debut_s"], s.get("t_fin_s"),
                 s["texte"]))

        for o in observations:
            # On ne lie une personne que sur une lecture PLAUSIBLE et AFFIRMÉE :
            # résoudre une lecture douteuse ou implausible a produit 8 fausses
            # identifications en base (005→DUPONT, 006→MARTIN, …).
            person_id = (resoudre_personne(conn, o)
                         if o.get("plausible") and o["certitude"] == "affirme"
                         else None)
            conn.execute(
                "INSERT INTO vision_observations (analyse_id, file_id, type, valeur, "
                "                                 certitude, t_debut_s, person_id, "
                "                                 plausible) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                (analyse_id, item["file_id"], o["type"], o["valeur"],
                 o["certitude"], o.get("t_debut_s"), person_id,
                 bool(o.get("plausible"))))

        # Contre-analyse réservée aux lectures DOUTEUSES, pas à toutes.
        #
        # Gemini n'apporte quelque chose que là où Gemma hésite : sur les 105
        # appels de mesure, aucune lecture affirmée ne s'est révélée fausse,
        # alors que le seul numéro inventé du corpus était, lui, signalé
        # incertain par le modèle. Mettre en file tout rush porteur d'un dossard
        # produisait ~790 candidats (12 % du corpus mesurés), soit 39 jours à
        # 20 requêtes/jour — une file qui ne se vide jamais. En ne gardant que
        # les doutes, le quota gratuit sert là où il a le plus de valeur.
        #
        # La file prioritaire (priorite=1), remplie à la main depuis l'interface,
        # reste le moyen de forcer n'importe quel rush.
        #
        # Gemini a de la valeur exactement là où Gemma hésite OU se trompe de
        # format : une lecture incertaine comme une lecture hors plage (077 →
        # 77) méritent une contre-analyse, pas seulement les doutes.
        candidates = [o for o in observations
                      if o.get("certitude") == "incertain"
                      or not o.get("plausible")]
        if candidates:
            conn.execute(
                "INSERT INTO vision_jobs (file_id, moteur, priorite, statut) "
                "VALUES (%s, %s, 0, 'en_attente') "
                "ON CONFLICT (file_id, moteur) DO NOTHING",
                (item["file_id"], MOTEUR_GEMINI))

        conn.execute("UPDATE files SET vision_status='fait' WHERE id=%s",
                     (item["file_id"],))
        conn.execute("UPDATE vision_jobs SET statut='fait', fin_le=NOW() "
                     "WHERE id=%s", (item["job_id"],))

    journal("écriture en base", item["job_id"], len(segments), "segments,",
            len(observations), "observations dont", len(plausible), "plausibles")


def resoudre_personne(conn, obs: dict):
    if obs["type"] == "dossard":
        try:
            valeur = int(obs["valeur"])
        except ValueError:
            return None
        ligne = conn.execute("SELECT id FROM persons WHERE bib_number=%s LIMIT 1",
                             (valeur,)).fetchone()
    else:
        # Les plaques sont stockées dans six conventions selon le pays — FR
        # « EB-481-ZZ », MA « 02998NHL » (aucun séparateur), ES « 69718-E-1 »,
        # CH « JU 3453 » / « VS - 2479 » (espaces, voire espace autour du
        # tiret), DE « ND-CS 9 », FR-WW « WW521765 » — et la vision les lit
        # avec des espaces (« EB 481 ZZ »). Aucun gabarit n'est bon partout :
        # une seule règle couvre tout, réduire des deux côtés à lettres +
        # chiffres en majuscules. La réduction se fait SUR UNE COPIE TEMPORAIRE,
        # dans la requête et pour le garde-fou ci-dessous : aucune valeur n'est
        # modifiée en base.
        reduite = re.sub(r"[^A-Z0-9]", "", (obs["valeur"] or "").upper())
        if len(reduite) < 5:
            # « R3738 » fait 5 caractères, la plus courte en base ; en dessous,
            # le risque de coïncidence l'emporte sur le gain de rapprochement.
            return None
        ligne = conn.execute(
            "SELECT id FROM persons "
            "WHERE regexp_replace(upper(license_plate), '[^A-Z0-9]', '', 'g') "
            "    = regexp_replace(upper(%s),       '[^A-Z0-9]', '', 'g') "
            "LIMIT 1",
            (obs["valeur"],)).fetchone()
    return ligne["id"] if ligne else None


# ─────────────────────────────────────────────────────────────────────────────
# Consommateur : appels API + archive + écriture
# ─────────────────────────────────────────────────────────────────────────────

def _parties(item: dict) -> tuple[list, int]:
    """Blocs [MM:SS] + image, dans l'ordre, puis l'invite (cf. bench).

    L'instant de chaque image est celui RÉELLEMENT utilisé à l'extraction
    (porté par le couple (chemin, instant)) — pas un recalcul qui étale les
    images sur toute la durée quand leur nombre réel diffère de l'attendu.
    """
    n = len(item["images"])
    parties: list = []
    for img, t in item["images"]:
        parties.append({"text": f"[{int(t // 60):02d}:{int(t % 60):02d}]"})
        parties.append({"inline_data": {
            "mime_type": "image/jpeg",
            "data": base64.b64encode(open(img, "rb").read()).decode()}})
    parties.append({"text": item["invite"]})
    return parties, n


def nombre_images(item: dict) -> int:
    """Nombre d'images du lot, 0 pour Gemini qui reçoit une vidéo native.

    À ne PAS écrire `item.get("n_images", len(item["images"]))` : Python évalue
    le défaut AVANT d'appeler `get`, donc `len(item["images"])` lève KeyError sur
    un lot Gemini même quand `n_images` est présent. Piège rencontré en vrai.
    """
    if "n_images" in item:
        return item["n_images"]
    return len(item.get("images") or ())


def _parties_gemini(item: dict, api_key: str) -> list:
    """Vidéo native envoyée par la Files API, cadence calculée pour tenir sous
    le plafond de jetons par minute.

    `fps` est plafonné à 1 image/seconde : c'est le maximum que Gemini
    échantillonne de lui-même, donc en deçà de 7,5 minutes de rush aucune
    réduction n'est nécessaire (la grande majorité du corpus). On ne pose
    `video_metadata.fps` QUE si la cadence descend sous 1 fps, sinon on laisse
    le défaut du modèle. Prompt ouvert, sans substitution de champs : c'est ce
    qui empêche Gemini d'halluciner des marques de moto.
    """
    fichier = televerser(item["video"], api_key)
    duree = item["duree_s"] or 0.0
    if duree > 0:
        fps = min(1.0, PLAFOND_JETONS_GEMINI / (JETONS_PAR_IMAGE_HIGH * duree))
    else:
        fps = 1.0
    partie = {"file_data": {"mime_type": fichier["mimeType"],
                            "file_uri": fichier["uri"]}}
    if fps < 1.0:
        partie["video_metadata"] = {"fps": round(fps, 6)}
    return [partie, {"text": lire_gabarit(GABARIT_GEMINI)}]


def archiver(item: dict, reponse: dict) -> str:
    dossier = DOSSIER_VISION / str(item["file_id"])
    dossier.mkdir(parents=True, exist_ok=True)
    chemin = dossier / f"{item['moteur']}_{horodatage()}.json"
    json.dump({
        "job_id": item["job_id"], "file_id": item["file_id"],
        "moteur": item["moteur"], "prompt_version": item["prompt_version"],
        "invite": item["invite"], "source_images": item["source_images"],
        "n_images": nombre_images(item),
        "duree_s": item["duree_s"],
        "reponse_api": reponse,
    }, open(chemin, "w"), ensure_ascii=False, indent=2)
    journal("réponse archivée", chemin)
    return str(chemin)


def consommer_un(cfg: Controle, item: dict) -> bool:
    """Appelle le modèle et écrit si la réponse est bonne. Rend True seulement
    si l'analyse a été écrite en base (un « succès »)."""
    moteur = item["moteur"]
    n_images = nombre_images(item)
    tokens = _tokens_estimes(n_images)

    verdict = verif_quota(cfg, moteur, tokens)
    if verdict == "journalier":
        cfg.garer(moteur)
        requeue(cfg.host, item)
        journal("remis en file (quota journalier)", item["job_id"])
        return False
    while verdict == "mineur":
        time.sleep(12)
        if cfg.arret.is_set():
            requeue(cfg.host, item)
            return False
        verdict = verif_quota(cfg, moteur, tokens)

    journal("appel parti", item["job_id"], moteur,
            f"({n_images} images)")
    # Deux moteurs, deux régimes : la vidéo native Gemini se déclare au budget
    # haut (264 jetons/image mesurés), les images Gemma restent au budget bas.
    budget = "MEDIA_RESOLUTION_HIGH" if moteur == MOTEUR_GEMINI \
        else "MEDIA_RESOLUTION_LOW"
    if moteur == MOTEUR_GEMINI:
        # Une requête par minute maximum, en dur : quatre envois en rafale ont
        # provoqué des 429 en cascade. Indépendant du plafond minute de
        # `verif_quota`, qui ne reflète pas la consommation vidéo native.
        with cfg.verrou_gemini:
            ecart = time.time() - cfg.dernier_appel_gemini
            if ecart < 60.0:
                time.sleep(60.0 - ecart)
            cfg.dernier_appel_gemini = time.time()
        parties = _parties_gemini(item, cfg.api_key)
    else:
        parties, _ = _parties(item)
    code, corps, ecoule = appeler_une_fois(moteur, parties, cfg.api_key,
                                           budget=budget)

    # L'appel a VRAIMENT eu lieu : il se compte quel que soit le code HTTP
    # (sans cela, les échecs n'apparaissaient pas sur le tableau de bord et le
    # quota réel était dépassé sans qu'on le voie venir).
    comptabiliser_quota(cfg.host, moteur, corps if code == 200 else None)

    # HTTP 429 = le quota journalier. Le rush REVIENT en file SANS consommer de
    # tentative et le moteur est rangé jusqu'à la remise à zéro : aucune
    # requête gaspillée pour réessayer dans la minute qui suit.
    if code == 429:
        # Google renvoie 429 pour DEUX limites très différentes : le plafond par
        # MINUTE (requêtes ou tokens) et le plafond par JOUR. Les confondre
        # serait grave dans un sens comme dans l'autre : ranger Gemma pour la
        # journée parce qu'il a dépassé ses 16 000 tokens/minute arrêterait
        # toute la passe pendant 24 h ; à l'inverse, réessayer sans fin contre un
        # plafond journalier gaspillerait le quota rare de Gemini.
        # Le corps de l'erreur porte la distinction (`…PerDay…` / `…PerMinute…`).
        # On journalise le corps réel : c'est lui qui permettra de calibrer.
        empreinte = str(corps).lower().replace("_", "").replace(" ", "")
        cfg.consecutifs_429[moteur] = cfg.consecutifs_429.get(moteur, 0) + 1
        # Filet : si la formulation change et qu'on ne reconnaît plus « PerDay »,
        # trois 429 d'affilée valent aveu de plafond journalier — mieux vaut
        # ranger à tort une heure que dilapider le quota toute la nuit.
        journalier = ("perday" in empreinte
                      or cfg.consecutifs_429[moteur] >= 3)
        requeue(cfg.host, item)
        if journalier:
            cfg.garer(moteur)
            journal("quota JOURNALIER (429) — moteur rangé", item["job_id"],
                    str(corps)[:200])
        else:
            journal("plafond par minute (429) — remis en file", item["job_id"],
                    str(corps)[:200])
            time.sleep(20)
        return False

    if code != 200:
        # Deux natures d'échec, deux traitements.
        #
        # 5xx (et erreur réseau, code 0) : le modèle est surchargé ou injoignable,
        # le rush n'y est pour rien — « HTTP 503, high demand » a frappé les deux
        # rushes les plus longs du lot de vérification. Au prochain passage il
        # sera probablement traité correctement : on remet en file avec le report
        # exponentiel (3 s, 9 s, 27 s, 81 s, 243 s), qui laisse le temps à la
        # surcharge de retomber sans matraquer l'API.
        #
        # 4xx autre qu'un 429 : c'est la requête ou son contenu qui est en cause.
        # Réessayer ne changerait rien, et sur les 20 appels quotidiens de Gemini
        # ce serait du gaspillage pur : le rush sort tout de suite, avec son
        # message réel, relançable à la main depuis l'interface.
        passager = code == 0 or code >= 500
        echouer_job(cfg.host, {"id": item["job_id"], "file_id": item["file_id"],
                               "tentatives": item.get("tentatives", 0)},
                    moteur, str(corps), definitif=not passager)
        return False

    cfg.consecutifs_429[moteur] = 0     # une réponse est passée : le mur a bougé
    reponse = corps
    cfg.hist[moteur].append((time.time(),
                             (reponse or {}).get("usageMetadata", {}).get(
                                 "totalTokenCount", 0)))
    journal("réponse reçue", item["job_id"], f"{ecoule:.0f}s")

    # On ARCHIVE d'abord la réponse brute (c'est la preuve), même quand elle est
    # mauvaise — puis on la valide avant d'écrire quoi que ce soit en base.
    try:
        chemin_json = archiver(item, reponse)
    except Exception as e:
        echouer_job(cfg.host, {"id": item["job_id"], "file_id": item["file_id"],
                               "tentatives": item.get("tentatives", 0)},
                    moteur, str(e), definitif=(moteur != MOTEUR_GEMMA))
        return False

    texte = texte_reponse(reponse) or ""
    finish = (reponse.get("candidates") or [{}])[0].get("finishReason")
    if finish != "STOP" or not texte:
        # Réponse inexploitable (ex. finishReason=PROHIBITED_CONTENT avec texte
        # vide, constaté sur le rush 3082) : jamais d'écriture en base.
        echouer_job(cfg.host, {"id": item["job_id"], "file_id": item["file_id"],
                               "tentatives": item.get("tentatives", 0)},
                    moteur,
                    f"réponse inexploitable : finishReason={finish}, "
                    f"{len(texte)} caractères", definitif=True)
        return False

    try:
        ecrire_resultats(cfg.host, item, reponse, chemin_json, ecoule)
    except Exception as e:
        echouer_job(cfg.host, {"id": item["job_id"], "file_id": item["file_id"],
                               "tentatives": item.get("tentatives", 0)},
                    moteur, str(e), definitif=(moteur != MOTEUR_GEMMA))
        return False
    return True


def consommateur(cfg: Controle, moteur: str) -> None:
    while True:
        if not barriere(cfg):
            return
        try:
            item = cfg.queues[moteur].get(timeout=3)
        except queue.Empty:
            continue        # on repose la question controles / limite
        try:
            if consommer_un(cfg, item):
                # total_traites ne compte QUE les analyses écrites en base.
                cfg.total_traites += 1
                journal("✓ traité", item["job_id"],
                        f"({cfg.total_traites} au total)")
        finally:
            cfg.queues[moteur].task_done()
            cfg.retirer_en_cours(item["job_id"])
        if cfg.limite is not None and cfg.total_traites >= cfg.limite:
            journal("limite", "atteinte", f"({cfg.total_traites})")
            cfg.arret.set()


# ─────────────────────────────────────────────────────────────────────────────
# Arrêt propre / remplissage de la file
# ─────────────────────────────────────────────────────────────────────────────

def arret_propre(cfg: Controle) -> None:
    """Remet en attente ce qui n'a pas été mené à bien : les lots encore dans
    les files et les tâches prises mais non terminées."""
    cfg.requeue_en_cours()
    for file in cfg.queues.values():
        while True:
            try:
                item = file.get_nowait()
            except queue.Empty:
                break
            requeue(cfg.host, item)
            file.task_done()


def remplir_file(host) -> int:
    """Crée le job Gemma pour chaque rush vidéo non encore analysé (pas d'analyse
    existante ni de job existant), sans rien traiter. Les rushes de moins d'une
    seconde (inutilisables au montage) sont écartés d'office."""
    with get_db(host) as conn:
        liste = conn.execute(
            """SELECT f.id, f.filename FROM files f
               WHERE lower(f.extension) = ANY(%s)
                 AND f.duration_s >= 1
                 AND NOT EXISTS (SELECT 1 FROM vision_analyses a
                                 WHERE a.file_id=f.id AND a.moteur=%s)
                 AND NOT EXISTS (SELECT 1 FROM vision_jobs j
                                 WHERE j.file_id=f.id AND j.moteur=%s)
               ORDER BY f.id""",
            ([ext.lower() for ext in VIDEO_EXT], MOTEUR_GEMMA, MOTEUR_GEMMA)).fetchall()
        cree = 0
        for f in liste:
            conn.execute(
                "INSERT INTO vision_jobs (file_id, moteur, priorite, statut) "
                "VALUES (%s, %s, 0, 'en_attente') "
                "ON CONFLICT (file_id, moteur) DO NOTHING",
                (f["id"], MOTEUR_GEMMA))
            cree += 1
    journal("file remplie", f"{cree} jobs Gemma créés")
    return cree


def surveiller_orphelines(cfg: Controle) -> None:
    """Relance périodiquement les tâches devenues « en_cours » sans progresseur
    (arrêt brutal en pleine extraction, etc.) — pas seulement au démarrage."""
    while not cfg.arret.wait(600):   # 10 minutes ; retourne True si arrêt
        recuperer_orphelines(cfg.host)


def sous_surveillance(fonction, cfg: Controle, *args) -> None:
    """Fait tourner un fil de travail en le relevant de ses exceptions.

    POURQUOI, et c'est la panne la plus coûteuse du projet à ce jour : le
    14 août à 04h00, une résolution DNS momentanément indisponible dans Docker
    (« could not translate host name "EditMind_DB" ») a levé une
    `psycopg2.OperationalError` dans deux fils. Sans filet, l'exception remonte,
    le fil se termine, et **le moteur qu'il servait disparaît pour toujours**.

    Le hasard a voulu que ce soient les deux fils de Gemini. Le processus est
    resté vivant, Gemma a continué de tourner impeccablement pendant deux jours,
    le container affichait « Up », le battement de cœur battait — et personne n'a
    rien vu. Le mécanisme de reprise du quota quotidien, pourtant correct et
    vérifié en marche la veille, n'a plus jamais été appelé : le fil qui
    l'appelait n'existait plus. Coût : deux jours pacifiques, soit 40
    contre-analyses perdues sur la ressource la plus rare du dispositif.

    Une panne réseau de trois secondes ne doit jamais pouvoir tuer un moteur de
    façon définitive. On rattrape donc tout, on journalise, et on repart après
    une pause — en comptant les reprises, parce qu'un fil qui redémarre en
    boucle est un symptôme qu'il faut voir passer dans le journal.
    """
    reprises = 0
    while not cfg.arret.is_set():
        try:
            fonction(cfg, *args)
            return                      # sortie volontaire (arrêt demandé)
        except Exception as e:
            reprises += 1
            cfg.reprises_fils[fonction.__name__] = reprises
            journal("FIL RELEVE", fonction.__name__, *args,
                    f"(reprise n°{reprises}) — {type(e).__name__}: {e}")
            time.sleep(min(5 * reprises, 60))


def lancer(cfg: Controle, nb_extracteurs: int = 3) -> None:
    recuperer_orphelines(cfg.host)
    fils = [threading.Thread(target=sous_surveillance,
                             args=(surveiller_orphelines, cfg),
                             daemon=True)]
    # Une file PAR moteur et des fils par moteur : deux moteurs n'avancent plus
    # en séquence. Gemma (le gros du travail) reçoit la plupart des extracteurs,
    # Gemini en reçoit un seul (les tâches sont peu nombreuses et le quota
    # quotidien est minuscule).
    for moteur in cfg.moteurs:
        n_extracteurs = nb_extracteurs if moteur == MOTEUR_GEMMA else 1
        fils += [threading.Thread(target=sous_surveillance,
                                  args=(producteur, cfg, moteur), daemon=True)
                 for _ in range(n_extracteurs)]
        fils.append(threading.Thread(target=sous_surveillance,
                                     args=(consommateur, cfg, moteur),
                                     daemon=True))
    for f in fils:
        f.start()
    for f in fils:
        f.join()
    arret_propre(cfg)
    journal("arrêt", "propre")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--moteur", nargs="+", default=list(MOTEURS), choices=list(MOTEURS),
                   help="moteur(s) à traiter (défaut : les deux)")
    p.add_argument("--limite", type=int, default=None,
                   help="traiter au plus N rushes puis sortir (pour la répétition "
                        "sur 200 rushes)")
    p.add_argument("--une-seule", action="store_true",
                   help="traiter un rush de bout en bout puis sortir")
    p.add_argument("--remplir-file", action="store_true",
                   help="créer les jobs Gemma manquants, sans rien traiter")
    p.add_argument("--host", default=None,
                   help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    a = p.parse_args(argv)

    if a.remplir_file:
        remplir_file(a.host)
        return 0

    if not shutil_which_ffmpeg():
        sys.exit("ffmpeg/ffprobe introuvables.")

    moteurs = a.moteur
    limite = 1 if a.une_seule else a.limite
    cfg = Controle(a.host, [m for m in moteurs if m in MODELES],
                   cle_api(), limite)
    # Un `docker stop` (SIGTERM) ou un Ctrl-C (SIGINT) doit déclencher l'arrêt
    # propre (`arret_propre`) au lieu de tuer le processus sans replacer les
    # tâches — sans quoi une nuit de travail resterait bloquée en « en_cours ».
    signal.signal(signal.SIGTERM, lambda *_: cfg.arret.set())
    signal.signal(signal.SIGINT, lambda *_: cfg.arret.set())
    journal("démarrage", "moteurs=" + ",".join(cfg.moteurs),
            "limite=" + str(limite))
    lancer(cfg)
    return 0


def shutil_which_ffmpeg() -> bool:
    import shutil
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


if __name__ == "__main__":
    sys.exit(main())
