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
(1 ligne : en_marche / pause / arrete).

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
    MODELES,
    construire_invite,
    echantillonnage,
    texte_reponse,
    appeler,
)

from parse_description import (  # noqa: E402
    ajouter_plausible,
    decouper_segments,
    extraire_observations,
)

# ─────────────────────────────────────────────────────────────────────────────
# Configuration
# ─────────────────────────────────────────────────────────────────────────────

MODE_VISION = "guide"     # le seul mode qui cherche les numéros (pas « ouvert »)
HORODATAGE = True          # obligatoire : fait passer l'erreur de timecode à ~1 %

PROMPT_VERSION = "vision-v1-guide-horodate-20260811"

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

DOSSIER_VISION = Path(os.environ.get("VISION_DATA", "/data/vision"))

VIDEO_EXT = {".mp4", ".mov", ".mxf", ".m4v", ".mts", ".m2ts",
             ".avi", ".mpg", ".mpeg", ".3gp", ".insv"}

# Estimate qui alimente le plafond de tokens/minute (mesuré dans le banc : 66
# tokens par image, + marge pour le raisonnement et le texte de sortie).
TOKENS_PAR_IMAGE = 66
MARGE_TOKENS = 1500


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


def echouer_job(host, job: dict, moteur: str, message: str) -> None:
    tentatives = (job.get("tentatives") or 0) + 1
    final = tentatives > MAX_TENTATIVES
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
        self.total_traites = 0
        self.verrou_gare = threading.Lock()
        self.queue = queue.Queue(maxsize=TAILLE_VIVIER)
        self.en_cours: set = set()
        self.verrou_en_cours = threading.Lock()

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
            cfg.arret.set()
            return False
        if etat == "en_marche":
            return True
        # pause : on ressort seulement quand on repart ou qu'on s'arrête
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


def comptabiliser_quota(host, moteur: str, reponse: dict) -> None:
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


def extraire(chemin: str, n: int, duree: float, dossier: str) -> tuple[list[str], str]:
    """n images du rush, rangées dans `dossier`. Méthode selon la durée.

    - < 64 s : UN SEUL passage ffmpeg avec le filtre `fps=1` (mesuré 1,4× plus
      rapide que les recherches directes sur les courts rushes) ;
    - ≥ 64 s : 64 recherches directes `-ss` avant `-i` (mesuré 3,4× plus rapide)
      pour ne pas décoder toute la vidéo 4K.

    Dans les deux cas : `-hwaccel vaapi -hwaccel_device /dev/dri/renderD128`
    avec `LIBVA_DRIVER_NAME=iHD` (gain 1,5×), réduction à 720 px au filtre
    Lanczos, JPEG `-q:v 1`. Repli en cascade si VAAPI échoue en refaisant la
    même commande sans `-hwaccel`. Journalise le mode utilisé.
    """
    os.makedirs(dossier, exist_ok=True)
    for f in os.listdir(dossier):
        if f.endswith(".jpg"):
            os.remove(os.path.join(dossier, f))
    env = dict(os.environ)
    env["LIBVA_DRIVER_NAME"] = "iHD"

    modes: list[str] = []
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
    else:
        for k in range(n):
            t = duree * (k + 0.5) / n
            modes.append(_extraire_une(chemin, t, k, dossier, env))

    images = sorted(f"{dossier}/{f}" for f in os.listdir(dossier) if f.endswith(".jpg"))
    mode = "vaapi" if modes.count("vaapi") > modes.count("logiciel") else "logiciel"
    journal("extraction finie", len(images), "images", f"mode={mode}")
    return images, mode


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
    invite = construire_invite(MODE_VISION, rush, metadonnees, None, HORODATAGE)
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

def producteur(cfg: Controle) -> None:
    """Un des fils du vivier d'extraction : prend une tâche (n'importe quel
    moteur non en attente de quota), sort les images, met le lot dans la file
    bornée. Trois de ces fils tournent en parallèle."""
    while True:
        if not barriere(cfg):
            return
        job = None
        for moteur in cfg.moteurs:
            if cfg.est_garé(moteur):
                continue
            with get_db(cfg.host) as conn:
                job = prendre_tache(conn, moteur)
            if job:
                break
        if not job:
            time.sleep(4)
            continue
        moteur = job["moteur"]
        try:
            with get_db(cfg.host) as conn:
                info = preparer(conn, job)
            images, mode = extraire(info["chemin"], info["n_attendu"],
                                    info["duree_s"],
                                    str(DOSSIER_VISION / str(info["file_id"]) / "images"))
            if cfg.arret.is_set():       # on ne met pas en file ce qu'on n'enverra pas
                requeue(cfg.host, {"job_id": job["id"]})
                return
            cfg.ajouter_en_cours(job["id"])
            cfg.queue.put({**info, "job_id": job["id"], "moteur": moteur,
                           "tentatives": job["tentatives"] or 0,
                           "images": images, "extraction_mode": mode})
        except Exception as e:
            echouer_job(cfg.host, job, moteur, str(e))


# ─────────────────────────────────────────────────────────────────────────────
# Écriture en base d'une réponse réussie
# ─────────────────────────────────────────────────────────────────────────────

def ecrire_resultats(host, item: dict, reponse: dict, chemin_json: str,
                     duree_appel: float) -> None:
    description = texte_reponse(reponse) or ""
    u = (reponse or {}).get("usageMetadata", {}) or {}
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
                 (file_id, moteur, prompt_version, description, n_images,
                  source_images, tokens_entree, tokens_sortie, tokens_pensee,
                  duree_appel_s, chemin_json)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
               RETURNING id""",
            (item["file_id"], item["moteur"], item["prompt_version"], description,
             len(item["images"]), item["source_images"],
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
            person_id = resoudre_personne(conn, o)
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
        doutes = [o for o in plausible if o.get("certitude") == "incertain"]
        if doutes:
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
        ligne = conn.execute(
            "SELECT id FROM persons WHERE UPPER(license_plate)=UPPER(%s) LIMIT 1",
            (obs["valeur"],)).fetchone()
    return ligne["id"] if ligne else None


# ─────────────────────────────────────────────────────────────────────────────
# Consommateur : appels API + archive + écriture
# ─────────────────────────────────────────────────────────────────────────────

def _parties(item: dict) -> tuple[list, int]:
    """Blocs [MM:SS] + image, dans l'ordre, puis l'invite (cf. bench)."""
    n = len(item["images"])
    parties: list = []
    duree = item["duree_s"] or 0.0
    for k, img in enumerate(item["images"]):
        t = duree * (k + 0.5) / n
        parties.append({"text": f"[{int(t // 60):02d}:{int(t % 60):02d}]"})
        parties.append({"inline_data": {
            "mime_type": "image/jpeg",
            "data": base64.b64encode(open(img, "rb").read()).decode()}})
    parties.append({"text": item["invite"]})
    return parties, n


def archiver(item: dict, reponse: dict) -> str:
    dossier = DOSSIER_VISION / str(item["file_id"])
    dossier.mkdir(parents=True, exist_ok=True)
    chemin = dossier / f"{item['moteur']}_{horodatage()}.json"
    json.dump({
        "job_id": item["job_id"], "file_id": item["file_id"],
        "moteur": item["moteur"], "prompt_version": item["prompt_version"],
        "invite": item["invite"], "source_images": item["source_images"],
        "n_images": len(item["images"]), "duree_s": item["duree_s"],
        "reponse_api": reponse,
    }, open(chemin, "w"), ensure_ascii=False, indent=2)
    journal("réponse archivée", chemin)
    return str(chemin)


def consommer_un(cfg: Controle, item: dict) -> None:
    moteur = item["moteur"]
    tokens = _tokens_estimes(len(item["images"]))

    # Quota : journalier → on range ce moteur et on passe à l'autre.
    verdict = verif_quota(cfg, moteur, tokens)
    if verdict == "journalier":
        cfg.garer(moteur)
        requeue(cfg.host, item)
        journal("remis en file (quota journalier)", item["job_id"])
        return
    while verdict == "mineur":
        time.sleep(12)
        if cfg.arret.is_set():
            requeue(cfg.host, item)
            return
        verdict = verif_quota(cfg, moteur, tokens)

    journal("appel parti", item["job_id"], moteur,
            f"({len(item['images'])} images)")
    parties, _ = _parties(item)
    try:
        reponse, ecoule = appeler(MODELES[moteur], parties, cfg.api_key)
    except Exception as e:
        echouer_job(cfg.host, {"id": item["job_id"], "file_id": item["file_id"],
                               "tentatives": item.get("tentatives", 0)},
                    moteur, str(e))
        return

    cfg.hist[moteur].append((time.time(),
                             (reponse or {}).get("usageMetadata", {}).get(
                                 "totalTokenCount", 0)))
    journal("réponse reçue", item["job_id"], f"{ecoule:.0f}s")
    comptabiliser_quota(cfg.host, moteur, reponse)

    try:
        chemin_json = archiver(item, reponse)
        ecrire_resultats(cfg.host, item, reponse, chemin_json, ecoule)
        purger_images(item)
    except Exception as e:
        echouer_job(cfg.host, {"id": item["job_id"], "file_id": item["file_id"],
                               "tentatives": item.get("tentatives", 0)},
                    moteur, str(e))


def purger_images(item: dict) -> None:
    """Efface les images du rush une fois l'analyse écrite en base.

    Elles sont intégralement reproductibles depuis l'original — les garder ne
    servirait qu'à remplir le disque : 10 Mo par rush mesurés, soit ~69 Go sur
    les 6 567 rushes, accumulés silencieusement. Ce qu'il faut conserver, c'est
    la réponse brute du modèle (archivée en JSON juste avant), pas la matière
    première qui l'a produite.

    En cas d'échec on ne purge pas : les images resservent à la tentative
    suivante sans réextraction.
    """
    dossier = DOSSIER_VISION / str(item["file_id"]) / "images"
    try:
        for f in dossier.glob("*.jpg"):
            f.unlink()
        dossier.rmdir()
    except OSError:
        pass   # un reliquat ne doit jamais faire échouer une analyse réussie


def consommateur(cfg: Controle) -> None:
    while True:
        if not barriere(cfg):
            return
        try:
            item = cfg.queue.get(timeout=3)
        except queue.Empty:
            continue        # on repose la question controles / limite
        try:
            consommer_un(cfg, item)
            cfg.total_traites += 1
            journal("✓ traité", item["job_id"], f"({cfg.total_traites} au total)")
        finally:
            cfg.queue.task_done()
            cfg.retirer_en_cours(item["job_id"])
        if cfg.limite is not None and cfg.total_traites >= cfg.limite:
            journal("limite", "atteinte", f"({cfg.total_traites})")
            cfg.arret.set()


# ─────────────────────────────────────────────────────────────────────────────
# Arrêt propre / remplissage de la file
# ─────────────────────────────────────────────────────────────────────────────

def arret_propre(cfg: Controle) -> None:
    """Remet en attente ce qui n'a pas été mené à bien : les lots encore dans
    la file et les tâches prises mais non terminées."""
    cfg.requeue_en_cours()
    while True:
        try:
            item = cfg.queue.get_nowait()
        except queue.Empty:
            break
        requeue(cfg.host, item)
        cfg.queue.task_done()


def remplir_file(host) -> int:
    """Crée le job Gemma pour chaque rush vidéo non encore analysé (pas d'analyse
    existante ni de job existant), sans rien traiter."""
    with get_db(host) as conn:
        liste = conn.execute(
            """SELECT f.id, f.filename FROM files f
               WHERE lower(f.extension) = ANY(%s)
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


def lancer(cfg: Controle, nb_extracteurs: int = 3) -> None:
    recuperer_orphelines(cfg.host)
    fils = [threading.Thread(target=producteur, args=(cfg,), daemon=True)
            for _ in range(nb_extracteurs)]
    fils.append(threading.Thread(target=consommateur, args=(cfg,), daemon=True))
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
    journal("démarrage", "moteurs=" + ",".join(cfg.moteurs),
            "limite=" + str(limite))
    lancer(cfg)
    return 0


def shutil_which_ffmpeg() -> bool:
    import shutil
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


if __name__ == "__main__":
    sys.exit(main())
