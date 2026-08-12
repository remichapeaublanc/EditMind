#!/usr/bin/env python3
"""Expérience : demander un résumé en tête de description le rend-il systématique ?

Question ouverte portée par l'équipe :
- v1 (témoin) : les descriptions Gemma actuelles ouvrent souvent par une ligne
  d'annonce sans contenu (« Voici la description des rushes de tournage : ») ;
  seules 81 sur 198 (41 %) portent une vraie phrase de synthèse.
- v2 (test) : on ajoute À LA FIN de la même invite une consigne explicite de
  commencer par une phrase de synthèse.

On compare les DEUX textes sur les MÊMES rushes pour trancher : le résumé devient
- il systématique ? et si oui, qu'est-ce que ça coûte au reste (longueur, nombre
  de segments, lectures de dossards) ?

Ce script est une expérience, PAS une production : rien n'est écrit dans les
tables `vision_*`. Les réponses v2 vont enrichir un dossier d'archives brutes à
côté du code (`_experience_resume/`), comme au banc d'essai, pour être
vérifiables à la main.

Pourquoi ce script ne ré-extrait AUCUNE image : les rushes choisis ont déjà une
analyse Gemma (donc des images sur disque), et l'instant de chaque image est
gravé dans son nom (`img_{k:03d}_t{instant:07.2f}.jpg`). On rejoue la requête
sur ces images-là — exactement ce qu'avait vu le v1 — pour que l'expérience
porte uniquement sur le prompt, jamais sur l'échantillonnage.

Usage :
    python3 experience_resume.py --a-blanc          # montre l'échantillon + l'invite v2
    python3 experience_resume.py --limite 30        # compte réel, avec appels Gemma
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from collections import deque
from datetime import datetime

# Le dossier des modules voisins du module vision est dans le même répertoire.
_ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ICI)

from editmind_client import get_db  # noqa: E402  (règle n°1 du projet)

from bench_description import MODELES, texte_reponse  # noqa: E402
from worker import (  # noqa: E402  — briques éprouvées, réutilisées pas recopiées
    DOSSIER_VISION,
    HORODATAGE,
    MODE_VISION,
    _parties,
    appeler_une_fois,
    preparer,
)
from parse_description import (  # noqa: E402
    ajouter_plausible,
    decouper_segments,
    extraire_observations,
    extraire_resume,
)

# Le moteur de la campagne de mesures : le seul dont on ait déjà les images.
MOTEUR = "gemma-4-31b-it"
MODELE = MODELES[MOTEUR]

# L'ajout FINAL à l'invite v1 pour former la v2. Séparé par deux sauts de ligne.
# Leur dire AVANT tout timecode, et « sans rien retirer du détail » : on veut
# savoir si le résumé s'ajoute, pas s'il remplace la description détaillée.
SUFFIXE = "v2"        # remplace par --suffixe
INVITE_MODELE = None   # gabarit complet de --invite-complete, s'il est fourni


def rendre_gabarit(gabarit: str, file_id: int, host) -> str:
    """Rend un gabarit d'invite COMPLET, champs de la video substitues.

    Contrairement a --consigne qui ne remplace que le bloc « CE QUE J'ATTENDS »,
    ce mode remplace la totalite du prompt : contexte de l'evenement compris.
    C'est ce qu'il faut pour tester un allegement d'ensemble, ou le contexte lui
    meme est suspecte de fournir au modele le vocabulaire qu'il hallucine.

    Les champs disponibles sont ceux que la production injecte deja :
    {camera} {camera_type} {date_reelle} {heure_reelle} {phase} {duree_s}
    """
    from zoneinfo import ZoneInfo
    from bench_description import CAMERAS, phase_evenement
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


CONSIGNE_REMPLACEE = None  # texte de --consigne, s'il est fourni


def construire_v2(invite: str, file_id: int = None, host=None) -> str:
    """L'invite de la variante testee.

    Deux facons de la fabriquer, et elles ne mesurent pas la meme chose :
      - par defaut, on AJOUTE un paragraphe a la fin de l'invite de production ;
      - avec --consigne, on REMPLACE le bloc « CE QUE J'ATTENDS » par un autre.

    Le remplacement laisse intacts le CONTEXTE de l'evenement et les metadonnees
    du rush : une seule variable change, la consigne elle-meme. C'est ce qu'il
    faut pour departager une consigne lourde d'une consigne legere sans que le
    reste du prompt vienne brouiller la comparaison.
    """
    if INVITE_MODELE is not None:
        return rendre_gabarit(INVITE_MODELE, file_id, host)
    if CONSIGNE_REMPLACEE is None:
        return invite + "\n\n" + PARAGRAPHE
    marqueur = "CE QUE J'ATTENDS"
    coupe = invite.find(marqueur)
    if coupe == -1:
        raise RuntimeError("bloc « CE QUE J'ATTENDS » introuvable dans l'invite")
    return invite[:coupe] + CONSIGNE_REMPLACEE.strip() + "\n"


PARAGRAPHE = (
    "Commence ta réponse par une phrase de synthèse qui dit, en une ou deux "
    "phrases, ce que montre l'ensemble de la vidéo : le lieu, ce qui s'y passe, "
    "et le point de vue de la caméra. Cette phrase vient AVANT tout repère de "
    "temps. Puis déroule tes timecodes comme demandé ci-dessus, sans rien "
    "retirer du détail que tu y aurais mis."
)

# Rushes qui ont DÉJÀ une analyse Gemma (copie_de NULL = une vraie analyse, pas
# une recopie) — la description v1 se lit donc en base, sans rappeler le modèle.
SQL_RUSHES = """
SELECT a.file_id, f.filename, f.duration_s, a.id AS analyse_id,
       a.description, a.resume, a.tokens_sortie
FROM vision_analyses a JOIN files f ON f.id = a.file_id
WHERE a.moteur = %s AND a.copie_de IS NULL
ORDER BY f.duration_s
"""

# On compte le débit réel (fenêtre glissante de 60 s), pas un estimate figé :
# la consigne ne dit pas exactement ce que rendra le modèle, et un plafond tpm
# sauté se règle d'un sévère 429 — inutile de gaspiller un appel pour le prouver.
class _Debit:
    def __init__(self) -> None:
        self._coups: deque = deque()   # (horodatage, tokens_sortie)

    def attendre(self, n_images: int, tokens_entree_estimes: int = 0) -> None:
        # Espace minimal : 2,5 s entre deux appels (rpm=30 → 1 toutes les 2 s).
        if self._coups:
            ecart = 2.5 - (time.time() - self._coups[-1][0])
            if ecart > 0:
                time.sleep(ecart)
        while True:
            main = time.time()
            fenetre = [c for c in self._coups if main - c[0] < 60]
            self._coups = deque(fenetre)
            # Entrée estimée (66 tokens/image mesurés + marge) + sortie déjà
            # rendue ces 60 s. Si le plafond journalier est proche, on attend que
            # la fenêtre se vide d'une minute entière plutôt que de jouer finement.
            estime = sum(k for _, k in fenetre) + n_images * 66 + 1500
            if estime <= MODELE.tpm:
                return
            time.sleep(60)

    def noter(self, tokens_sortie: int) -> None:
        self._coups.append((time.time(), tokens_sortie or 0))


def _images_du_rush(file_id: int) -> list[tuple[str, float]]:
    """Rejoue les images déjà extraites, dans la forme exacte attendue par _parties.

    `item["images"]` est une liste triée de `(chemin, instant_s)`. L'instant est
    relu depuis le nom (`img_000_t00000.00.jpg`) — pas deviné : un horodatage
    faux est pire qu'une image manquante. On écarte donc les fichiers sans
    instant dans le nom (vieille convention `img_000.jpg`) plutôt que de leur
    inventer une seconde.
    """
    dossier = DOSSIER_VISION / str(file_id) / "images"
    lot: list[tuple[str, float]] = []
    if not dossier.is_dir():
        return lot
    for f in sorted(dossier.glob("img_*.jpg")):
        m = re.fullmatch(r"img_\d{3}_t(\d+(?:\.\d+)?)\.jpg", f.name)
        if m:
            lot.append((str(f), float(m.group(1))))
    return sorted(lot, key=lambda x: x[1])   # tri par instant, ordre chronologique


def _etaler(lignes: list, limite: int | None) -> list:
    """Sélectionne `limite` rushes RÉPARTIS sur toute la plage de durées.

    L'ordre de la requête est croissant par durée. Prendre les N premiers ne
    dirait rien des longs plans ; on prend donc N positions régulièrement
    espacées dans la liste — équivalent à étaler l'échantillon du plus court au
    plus long. Sans `--limite`, tout le corpus passe.
    """
    n = len(lignes)
    if limite is None or limite >= n:
        return lignes
    pas = (n - 1) / (limite - 1) if limite > 1 else 0.0
    indices = sorted({round(i * pas) for i in range(limite)})
    return [lignes[i] for i in indices]


def _mesures(texte: str) -> tuple[bool, int, int, int]:
    """(résumé présent, chars, nb segments, nb lectures de dossards).

    Mêmes règles que la production (`ecrire_resultats`) pour que la comparaison
    v1/v2 soit à armes égales : c'est ce que l'interface afficherait, pas un
    décompte maison.
    """
    texte = texte or ""
    resume = extraire_resume(texte) is not None
    segments = len(decouper_segments(texte))
    obs = ajouter_plausible(extraire_observations(texte))
    lectures = sum(1 for o in obs if o["type"] == "dossard")
    return resume, len(texte), segments, lectures


def _archiver(file_id: int, invite: str, reponse: dict, texte: str) -> None:
    """Réponse brute + invite, dans un dossier d'archives hors base.

    La réponse JSON complète est la preuve (raisonnement compris) ; le .txt à
    côté donne le texte lisible d'un coup d'œil. Nom horodaté pour ne jamais
    écraser deux tirages du même rush.
    """
    dossier = DOSSIER_VISION / "_experience_resume"
    dossier.mkdir(parents=True, exist_ok=True)
    tampon = datetime.now().astimezone().strftime("%Y%m%d-%H%M%S")
    base = dossier / f"{file_id}__{SUFFIXE}__{tampon}"
    json.dump({"file_id": file_id, "invite": invite, "reponse_api": reponse},
              open(f"{base}.json", "w"), ensure_ascii=False, indent=2)
    if texte:
        open(f"{base}.txt", "w", encoding="utf-8").write(texte)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--limite", type=int, default=20,
                   help="nombre de rushes à traiter, répartis sur la plage de durées")
    p.add_argument("--consigne", default=None,
                   help="fichier de consigne qui REMPLACE le bloc « CE QUE J'ATTENDS » "
                        "au lieu d'ajouter un paragraphe a la fin. Sert a tester une "
                        "consigne allegee sans toucher au CONTEXTE ni aux metadonnees "
                        "du rush : une seule variable change.")
    p.add_argument("--invite-complete", default=None,
                   help="gabarit remplacant la TOTALITE du prompt (contexte compris). "
                        "Champs substitues : {camera} {camera_type} {date_reelle} "
                        "{heure_reelle} {phase} {duree_s}.")
    p.add_argument("--file-ids", nargs="*", type=int, default=None,
                   help="restreindre a ces rushes au lieu d'un echantillon par duree")
    p.add_argument("--suffixe", default="v2",
                   help="marqueur dans le nom des fichiers d'archive (defaut : v2)")
    p.add_argument("--a-blanc", action="store_true",
                   help="montre l'échantillon retenu et l'invite v2, sans aucun appel")
    p.add_argument("--host", default=None,
                   help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    a = p.parse_args(argv)

    global SUFFIXE, CONSIGNE_REMPLACEE, INVITE_MODELE
    SUFFIXE = a.suffixe
    if a.invite_complete:
        chemin = (a.invite_complete if os.path.isabs(a.invite_complete)
                  else os.path.join(_ICI, a.invite_complete))
        if not os.path.exists(chemin):
            sys.exit(f"gabarit introuvable : {chemin}")
        INVITE_MODELE = open(chemin, encoding="utf-8").read()
        print(f"invite COMPLÈTE remplacée par : {chemin}")
    if a.consigne:
        chemin = a.consigne if os.path.isabs(a.consigne) else os.path.join(_ICI, a.consigne)
        if not os.path.exists(chemin):
            sys.exit(f"consigne introuvable : {chemin}")
        CONSIGNE_REMPLACEE = open(chemin, encoding="utf-8").read()
        print(f"consigne remplacée par : {chemin}")

    with get_db(a.host) as conn:
        lignes = conn.execute(SQL_RUSHES, (MOTEUR,)).fetchall()

    # Ne garder que les rushes dont les images sont encore sur disque : ceux-là
    # n'exigent aucune extraction. Sans image, impossible de rejouer la requête.
    candidats = []
    for r in lignes:
        images = _images_du_rush(r["file_id"])
        if images:
            candidats.append({"ligne": r, "images": images})
    # --file-ids prime sur l'échantillonnage par durée : quand on cherche à
    # départager des prompts sur la LECTURE DES NUMÉROS, un échantillon étalé
    # sur les durées est du gaspillage — quatorze des vingt rushes n'en portent
    # aucun. On vise alors directement ceux qui en ont montré.
    if a.file_ids:
        voulus = set(a.file_ids)
        selection = [c for c in candidats if c["ligne"]["file_id"] in voulus]
        manquants = voulus - {c["ligne"]["file_id"] for c in selection}
        if manquants:
            print(f"⚠ sans images sur disque, ignorés : {sorted(manquants)}")
    else:
        selection = _etaler(candidats, a.limite)

    if a.a_blanc:
        print(f"{len(candidats)} rushes avec images sur disque ; "
              f"{len(selection)} retenus, étalés sur la plage de durées :\n")
        for c in selection:
            l = c["ligne"]
            print(f"  {l['file_id']:>6}  {l['duration_s']:8.1f} s  {l['filename']}")
        # L'invite v2, complète, une seule fois (elle ne dépend que du rush).
        with get_db(a.host) as conn:
            prep = preparer(conn, {"file_id": selection[0]["ligne"]["file_id"],
                                   "moteur": MOTEUR})
        print("\n── INVITE v2 (v1 + paragraphe final) ──")
        print(construire_v2(prep["invite"], selection[0]["ligne"]["file_id"], a.host))
        return 0

    api_key = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not api_key:
        sys.exit("GOOGLE_API_KEY est vide dans l'environnement.")

    debit = _Debit()
    lignes_tableau = []
    # Les mêmes mesures sur v1 et v2 ne valent que si les deux textes existent ;
    # un échec HTTP sur v2 n'interrompt jamais la série (consigne explicite).
    for c in selection:
        l = c["ligne"]
        file_id = l["file_id"]
        try:
            with get_db(a.host) as conn:
                prep = preparer(conn, {"file_id": file_id, "moteur": MOTEUR})
            invite_v2 = construire_v2(prep["invite"], file_id, a.host)

            debit.attendre(len(c["images"]))
            parties, _ = _parties({"images": c["images"], "invite": invite_v2})
            code, corps, _ = appeler_une_fois(MOTEUR, parties, api_key)
            if code != 200:
                print(f"  ✗ {file_id} HTTP {code} : {str(corps)[:160]} — "
                      f"passage au suivant")
                continue

            usage = (corps or {}).get("usageMetadata") or {}
            debit.noter(usage.get("candidatesTokenCount") or 0)
            texte_v2 = texte_reponse(corps) or ""
            _archiver(file_id, invite_v2, corps, texte_v2)

            mes1 = _mesures(l["description"])
            mes2 = _mesures(texte_v2)
            lignes_tableau.append((l, mes1, mes2))
            print(f"  ✓ {file_id}  {l['filename']}  "
                  f"({len(texte_v2)} car.)")
        except Exception as e:
            # Un rush défectueux ne doit jamais faire tomber toute l'expérience :
            # on note, on continue.
            print(f"  ✗ {file_id} erreur : {str(e)[:200]}")

    print("\n│ rush │ durée │ résumé v1 │ résumé v2 │ car. v1 │ car. v2 │ "
          "seg v1 │ seg v2 │ lect v1 │ lect v2")
    print("├──────┼───────┼───────────┼───────────┼─────────┼─────────┼"
          "───────┼────────┼─────────┼────────┤")
    for l, m1, m2 in lignes_tableau:
        print(f"│ {l['file_id']:<6} │ {l['duration_s']:<7.0f} │ "
              f"{'oui' if m1[0] else 'non':<11} │ {'oui' if m2[0] else 'non':<11} │ "
              f"{m1[1]:<9} │ {m2[1]:<9} │ {m1[2]:<7} │ {m2[2]:<8} │ "
              f"{m1[3]:<9} │ {m2[3]:<8}")

    # Récapitulatif chiffré, sur les seuls rushes où v2 a répondu.
    resum1 = sum(1 for _, m1, _ in lignes_tableau if m1[0])
    resum2 = sum(1 for _, _, m2 in lignes_tableau if m2[0])
    n = len(lignes_tableau)
    if n:
        var_car = sum(
            (m2[1] - m1[1]) / m1[1] * 100 for _, m1, m2 in lignes_tableau if m1[1]) / n
        var_seg = sum(m2[2] - m1[2] for _, m1, m2 in lignes_tableau) / n
        lect1 = sum(m1[3] for _, m1, _ in lignes_tableau)
        lect2 = sum(m2[3] for _, _, m2 in lignes_tableau)
    else:
        var_car = var_seg = lect1 = lect2 = 0.0

    print(f"\n── RÉCAPITULATIF ({n} rushes comparés) ──")
    print(f"  résumés v1 : {resum1} ({resum1/n*100:.0f} %)    "
          f"résumés v2 : {resum2} ({resum2/n*100:.0f} %)")
    print(f"  variation moyenne longueur : {var_car:+.0f} %")
    print(f"  variation moyenne segments : {var_seg:+.2f}")
    print(f"  lectures de dossards : v1 {lect1} → v2 {lect2} "
          f"({lect2 - lect1:+d})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
