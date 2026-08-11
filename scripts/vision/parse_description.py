#!/usr/bin/env python3
"""Découpe d'une description vision (texte du modèle) en segments et observations.

Ce module fait partie de la boucle vision (`scripts/vision/worker.py`). Il est
séparé pour être testable hors de la base (deux noms de fichiers : worker et
parse) et pour que tout l'effort de tolérance soit localisé ici.

Contexte qui a motivé la tolérance, relevé sur 105 réponses réelles (voir le
rapport de mission) : les modèles écrivent leurs repères temporels sous des
formes très variées quand ils savent le faire — sinon ils n'écrivent AUCUN
repère et la description reste un bloc non horodaté.
"""

from __future__ import annotations

import re

# ─────────────────────────────────────────────────────────────────────────────
# Temps : un MM:SS, avec ou sans crochets, éventuellement en gras.
# ─────────────────────────────────────────────────────────────────────────────

MMSS = r"\[?(\d{1,2}:\d{2})\]?"
SEPARATEUR = r"\s*[-–—,]\s*"

# Début de bloc horodaté (en début de ligne). Exemples réellement vus :
#   `**00:00 - 00:16** : texte`
#   `**[00:02] - [00:14]** : texte`
#   `**00:00 - 00:45 : Survol du paysage**`   (le titre est DANS le gras)
#   `* **00:00 – 00:10** : **Ligne de départ**`
#   `[00:02] - [00:14] : texte`
#   `**00:00** : texte`                        (repère ponctuel, sans fin)
SEG_DEBUT = re.compile(
    r"^\s*(?:[*\u2022\u00B7\-]\s*)*"              # puces / tirets de liste
    r"\**\s*"                                     # gras ouvrant éventuel
    + MMSS +
    r"(?:" + SEPARATEUR + MMSS + r"\s*)?"         # plage temporelle éventuelle
    r"\**\s*[:：]?\s*"
)

# Un timecode isolé, n'importe où dans une ligne (pour affecter t_debut_s).
TIMECODE = re.compile(MMSS)


def _mmss(valeur: str) -> int:
    m, s = valeur.split(":")
    return int(m) * 60 + int(s)


def decouper_segments(texte: str) -> list[dict]:
    """Un segment par bloc horodaté trouvé en début de ligne.

    Le texte du segment accumule ses lignes de continuation jusqu'au bloc
    suivant. Un texte sans aucun repère ne produit qu'un seul segment (start=0,
    fin inconnue) : la description reste indexable, sans timecode.
    """
    segments: list[dict] = []
    courant: dict | None = None
    for ligne in texte.split("\n"):
        m = SEG_DEBUT.match(ligne)
        if m:
            if courant:
                segments.append(courant)
            t0 = _mmss(m.group(1))
            t1 = _mmss(m.group(2)) if m.group(2) else None
            courant = {"t_debut_s": t0, "t_fin_s": t1, "texte": ligne.strip()}
        elif courant:
            courant["texte"] = courant["texte"] + "\n" + ligne.rstrip()
    if courant:
        segments.append(courant)
    if not segments and texte.strip():
        segments.append({"t_debut_s": 0, "t_fin_s": None, "texte": texte.strip()})
    return segments


# ─────────────────────────────────────────────────────────────────────────────
# Observations : dossards et plaques.
#
# Règle du piège (vérifiée) : ne PAS attraper les numéros de paragraphe en gras
# (`**1.**`), ni les timecodes (`**00:17**`). On exige donc qu'un mot
# (numéro/dossard/n°/plaque) précède le nombre, et on ne capture les nombres en
# gras que dans les lignes qui contiennent déjà un tel mot.
# ─────────────────────────────────────────────────────────────────────────────

# Mot qui annonce un numéro : sans ça on ne capture pas le nombre qui suit.
# NB : les modèles écrivent « numéro » avec un é accentué (jamais « numero »
# dans les 105 réponses réelles) — le motif accepte donc les deux.
NUMERO = re.compile(
    # Pas de `#` ici : il attraperait les titres Markdown (`### **00:00 …`),
    # mesuré responsable de 25 fausses observations sur 283 dans le corpus de test.
    r"(?:num[ée]ros?|dossards?|n\s*[°o]\s*|plaques?)", re.IGNORECASE
)
# Nombre de dossard PRÉCÉDÉ du mot, avec le gras possible autour du chiffre :
#   `numéro **76**`, `plaque avant numéro **09**`, `n° 76`, `**#76**`, `#09`
DOS_PRIM = re.compile(
    r"(?:num[ée]ros?|dossards?|n\s*[°o]\s*)\s*\**\s*(\d{1,3})(?!:)\s*\**",
    re.IGNORECASE,
)
# Nombre en gras strictement (pas de ponctuation après le chiffre) : gère les
# listes « les numéros de course sont lisibles : **09** (gauche), **38** (c.) et
# **76** (d.) ». `\*\*1\*\*` ne matche pas `**1.**` ni `**[00:17]**`.
BOLD_NUM = re.compile(r"\*\*(\d{1,3})(?!:)\*\*")

# Plaque minéralogique : le mot « plaque », puis la valeur alpha-numérique.
# Formes vues : `plaque d'immatriculation (« BB 123-CC »)`,
#              `plaque d'immatriculation (BB-123-CC)`.
PLAQUE = re.compile(
    r"plaques?\s*(?:d\s*[’']\s*immatriculation|min[eé]ralogique)?"
    r"\s*(?:[«\"'(]\s*)*([A-Z][A-Z0-9]{0,2}[-\u2013 ]"
    r"[0-9]{1,4}[-–][A-Z][A-Z0-9]{0,2})",
    re.IGNORECASE,
)

# Mots de doute → `certitude = 'incertain'` si le contexte proche en contient.
DOUTES = (
    "incertain", "probabl", "peut-être", "peut etre", "semble",
    "moins certain", "difficile",
)


def _phrases(ligne: str) -> list[tuple[int, str]]:
    """Découpe une ligne en phrases : (position, phrase) — pour n'évaluer le
    doute que dans la phrase qui contient la lecture, pas dans toute la ligne
    (une ligne peut tenir plusieurs phrases, dont « progression difficile »
    qui n'a rien à voir avec la certitude de lecture d'un numéro)."""
    morceaux: list[tuple[int, str]] = []
    pos = 0
    for match in re.finditer(r"[.!?]\s+|[.!?]+\s*$|\n", ligne):
        fin = match.end()
        phrase = ligne[pos:fin].strip()
        if phrase:
            morceaux.append((pos, phrase))
        pos = fin
    if pos < len(ligne):
        phrase = ligne[pos:].strip()
        if phrase:
            morceaux.append((pos, phrase))
    return morceaux


def _phrase_contenant(phrases: list[tuple[int, str]], pos: int) -> str:
    meilleur = ""
    for debut, phrase in phrases:
        if debut <= pos <= debut + len(phrase):
            return phrase
        meilleur = phrase  # repli sur la dernière phrase ne contenant pas pos
    return meilleur


def _doute(phrase: str) -> str:
    minus = phrase.lower()
    return "incertain" if any(d in minus for d in DOUTES) else "affirme"


def _dedupliquer(obs: list[dict]) -> list[dict]:
    """Deux lectures du même (type, valeur, instant) → une seule, pessimiste
    (incertain si l'une d'elles l'était)."""
    sorties: list[dict] = []
    for o in obs:
        for e in sorties:
            if (e["type"], e["valeur"], e["t_debut_s"]) == \
               (o["type"], o["valeur"], o["t_debut_s"]):
                if o["certitude"] == "incertain":
                    e["certitude"] = "incertain"
                break
        else:
            sorties.append(o)
    return sorties


def extraire_observations(texte: str) -> list[dict]:
    """Faites visuels : type dossard|plaque, valeur, certitude, t_debut_s.

    Traite ligne par ligne (les listes de dossards sont une ligne par nombre) et
    s'appuie sur `decouper_segments` en amont pour connaître le segment courant
    et donc le timecode de repli de chaque observation.
    """
    observations: list[dict] = []
    repli = None  # t_debut_s du dernier bloc horodaté rencontré

    for ligne in texte.split("\n"):
        m = SEG_DEBUT.match(ligne)
        if m:
            repli = _mmss(m.group(1))

        # Premier timecode de la ligne, s'il y en a un (le plus proche de la
        # lecture), sinon repli sur le départ du bloc courant.
        tc = TIMECODE.search(ligne)
        t = _mmss(tc.group(1)) if tc else repli
        phrases = _phrases(ligne)

        def cert(pos: int) -> str:
            return _doute(_phrase_contenant(phrases, pos))

        if NUMERO.search(ligne):
            for mm in DOS_PRIM.finditer(ligne):
                pos = mm.start(1)
                observations.append({
                    "type": "dossard", "valeur": mm.group(1),
                    "certitude": cert(pos), "t_debut_s": t,
                })
            # Dans une ligne qui parle déjà de numéros, les nombres en gras
            # (non-suivis de ponctuation) sont des dossards, pas des numéros de
            # paragraphe ni des timecodes.
            for nn in BOLD_NUM.finditer(ligne):
                pos = nn.start(1)
                observations.append({
                    "type": "dossard", "valeur": nn.group(1),
                    "certitude": cert(pos), "t_debut_s": t,
                })

        for pm in PLAQUE.finditer(ligne):
            pos = pm.start(1)
            observations.append({
                "type": "plaque", "valeur": pm.group(1).upper(),
                "certitude": cert(pos), "t_debut_s": t,
            })

    # Un dossard hors 1-99 n'existe pas : on écarte au lieu de stocker une
    # lecture impossible. (La liste blanche 01-78, elle, est appliquée plus tard
    # par `ajouter_plausible` : elle qualifie, elle ne supprime pas.)
    observations = [
        o for o in observations
        if o["type"] != "dossard"
        or (o["valeur"].isdigit() and 1 <= int(o["valeur"]) <= 99)
    ]
    return _dedupliquer(observations)


def ajouter_plausible(obs: list[dict]) -> list[dict]:
    """Liste blanche des dossards 01-78, appliquée EN SORTIE (jamais au prompt)."""
    for o in obs:
        if o["type"] == "dossard":
            try:
                o["plausible"] = 1 <= int(o["valeur"]) <= 78
            except ValueError:
                o["plausible"] = False
        else:
            o["plausible"] = True
    return obs


# ─────────────────────────────────────────────────────────────────────────────
# Petit banc de test en ligne de commande (sur les vrais textes).
# ─────────────────────────────────────────────────────────────────────────────

def main(argv: list[str]) -> int:
    import glob
    import json
    import os
    import sys

    dossiers = argv[1:] or [
        "/Users/example/Desktop/NO SYNCHRO/LRT/"
        "TESTS_MODULE_VISION/RESULTATS_BRUTS"
    ]
    n_fichiers = total_segments = total_obs = total_dossards = total_plausibles = 0
    none_horodate = 0
    for dossier in dossiers:
        for chemin in sorted(glob.glob(os.path.join(dossier, "*.txt"))):
            n_fichiers += 1
            texte = open(chemin, encoding="utf-8").read()
            segs = decouper_segments(texte)
            obs = ajouter_plausible(extraire_observations(texte))
            if not TIMECODE.search(texte):
                none_horodate += 1
            total_segments += len(segs)
            total_obs += len(obs)
            total_dossards += sum(1 for o in obs if o["type"] == "dossard")
            total_plausibles += sum(1 for o in obs if o["plausible"])
            print(f"{os.path.basename(chemin)}: {len(segs):2d} segments, "
                  f"{len(obs):2d} obs")
            for o in obs[:12]:
                print(f"    {o['type']:<7} {o['valeur']:<6} "
                      f"{o['certitude']:<9} t={o['t_debut_s']} "
                      f"plausible={o['plausible']}")
    print("\nRésumé :")
    print(f"  fichiers            : {n_fichiers}")
    print(f"  sans aucun repère   : {none_horodate}")
    print(f"  segments            : {total_segments}")
    print(f"  observations        : {total_obs} (dossards {total_dossards})")
    print(f"  observations plausibles : {total_plausibles}")
    return 0


if __name__ == "__main__":
    import sys as _sys
    _sys.exit(main(_sys.argv))
