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
# Séparateur d'une plage. Le tiret couvre les formes en liste ; la préposition
# « à » couvre la forme rédigée (« De [00:00] à [01:08], ... ») qui manquait :
# elle est à elle seule la cause des 5 rushes restés à un segment unique alors
# qu'ils portaient bien une plage horodatée (mesuré sur les 199 réponses réelles).
SEPARATEUR = r"(?:\s*[-–—,]\s*|\s+(?:à|a|jusqu[’']à)\s+|\s*[→>]+\s*)"

# Début de bloc horodaté (en début de ligne). Exemples réellement vus :
#   `**00:00 - 00:16** : texte`
#   `**[00:02] - [00:14]** : texte`
#   `**00:00 - 00:45 : Survol du paysage**`   (le titre est DANS le gras)
#   `* **00:00 – 00:10** : **Ligne de départ**`
#   `[00:02] - [00:14] : texte`
#   `**00:00** : texte`                        (repère ponctuel, sans fin)
SEG_DEBUT = re.compile(
    # Puces, tirets de liste, ET di\u00E8ses de titre Markdown : Gemini structure ses
    # r\u00E9ponses en titres (`### **00:02 - 01:25 : Sommet de la colline**`), que
    # Gemma n'utilise pas. Sans le `#`, ces blocs n'\u00E9taient pas reconnus et le
    # premier d'entre eux finissait capt\u00E9 comme r\u00E9sum\u00E9 global.
    # Le `#` reste EXCLU du motif `NUMERO` plus bas, o\u00F9 il attrapait les titres
    # et produisait 25 fausses observations sur 283.
    r"^\s*(?:[*\u2022\u00B7\-#]\s*)*"
    r"\**\s*"                                     # gras ouvrant éventuel
    r"(?:(?:De|Depuis|Entre|Vers|À|A)\s+)?"  # préposition d'ouverture
    + MMSS +
    r"(?:" + SEPARATEUR + MMSS + r"\s*)?"         # plage temporelle éventuelle
    r"\**\s*[:：]?\s*"
)

# Un timecode isolé, n'importe où dans une ligne (pour affecter t_debut_s).
TIMECODE = re.compile(MMSS)


def _mmss(valeur: str) -> int:
    m, s = valeur.split(":")
    return int(m) * 60 + int(s)


MIN_RESUME = 40      # en deçà, c'est une bribe, pas une synthèse

# Ligne d'annonce : elle parle DE LA DESCRIPTION, pas de la vidéo.
# « Voici une description chronologique des rushes de tournage : » n'apprend
# rien au monteur et ne doit pas être stockée comme résumé.
#
# Le discriminant est l'ouverture, pas la longueur : un premier essai fondé sur
# « se termine par ':' et fait moins de 60 caractères » laissait passer douze
# annonces (dont une de 60 caractères pile), tandis que rejeter tout ce qui se
# termine par ':' supprimait aussi de vrais résumés — deux d'entre eux
# introduisent leurs repères par un deux-points (« Dans un environnement
# désertique très brumeux…, on observe : »). Mesuré sur les 198 réponses :
# 81 résumés retenus, zéro annonce résiduelle.
ANNONCE = re.compile(
    r"^(?:voici|voil[àa]|ci-dessous|description|descriptif|analyse|r[ée]sum[ée])\b",
    re.IGNORECASE)


def extraire_resume(texte: str) -> str | None:
    """La synthèse en prose qui précède le premier bloc horodaté.

    Les modèles ouvrent presque toujours par une phrase de synthèse (« La vidéo
    est filmée depuis l'intérieur d'un véhicule tout-terrain… ») avant de
    dérouler leurs repères. `decouper_segments` ne garde que ce qui suit le
    premier timecode : cette phrase était donc perdue sur 185 descriptions
    sur 198 — le comportement dominant, pas un cas isolé.

    Rien n'est renvoyé si le texte ne porte aucun repère : il constitue alors à
    lui seul l'unique segment, et le recopier en résumé ferait un doublon.
    """
    lignes = texte.split("\n")
    avant: list[str] = []
    for ligne in lignes:
        if SEG_DEBUT.match(ligne):
            break
        avant.append(ligne)
    else:
        return None                      # aucun bloc horodaté : pas de résumé

    utiles = [l.strip(" *#-") for l in avant if l.strip()]
    utiles = [l for l in utiles if not (l.endswith(":") and ANNONCE.match(l))]
    resume = _degager_entree(" ".join(utiles).strip())
    # Ce qui reste peut n'être QUE de l'annonce : « Voici une description
    # détaillée des rushes capturés par drone lors de l'étape du 2 février. »
    # — le modèle n'a rien écrit d'autre avant son premier repère. Mieux vaut
    # alors ne rien stocker : l'affichage retombera sur la description, plutôt
    # que de présenter une phrase qui ne dit rien de la vidéo.
    if ANNONCE.match(resume):
        return None
    return resume if len(resume) >= MIN_RESUME else None


# Ce que le modèle met AVANT son vrai résumé, et qu'il faut retirer.
#
# Forme constatée sur 53 résumés sur 163, d'une régularité parfaite :
#   « Voici une description détaillée des rushes de tournage. Résumé global La
#     séquence montre un moment de pause… »
# soit une phrase d'annonce, PUIS l'étiquette que le modèle se donne à lui-même,
# PUIS seulement le contenu. Les deux se cumulent, d'où la boucle : on retire
# tant qu'il reste quelque chose à retirer.
#
# La phrase d'annonce se termine par un POINT, pas par un deux-points — c'est ce
# qui la faisait passer au travers du filtre `ANNONCE`, qui n'écarte que les
# lignes finissant par « : ».
ENTREE_ANNONCE = re.compile(
    r"^\W*(?:voici|voil[àa]|ci-dessous)\b[^.]{0,200}\.\s*", re.IGNORECASE)
ENTREE_ETIQUETTE = re.compile(
    r"^\W*(?:r[ée]sum[ée]\s*(?:global|g[ée]n[ée]ral|de la vid[ée]o)?"
    r"|en r[ée]sum[ée]|synth[èe]se|description(?:\s+chronologique)?)"
    r"\s*[:\-–—]?\s*", re.IGNORECASE)


def _degager_entree(texte: str) -> str:
    """Retire les entrées en matière que le modèle empile devant son résumé.

    Une seule passe ne suffit pas : l'annonce et l'étiquette se cumulent souvent
    (« Voici une description… . Résumé global La séquence… »). On boucle donc
    jusqu'à ce que plus rien ne parte, avec un plafond de sécurité pour ne
    jamais tourner indéfiniment sur un texte pathologique.
    """
    for _ in range(4):
        avant = texte
        texte = ENTREE_ANNONCE.sub("", texte, count=1)
        texte = ENTREE_ETIQUETTE.sub("", texte, count=1)
        if texte == avant:
            break
    return texte.strip()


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
#
# Deux tolérances ajoutées après une mesure qui a failli induire en erreur :
#   - « numéro DE COURSE 25 » — des mots peuvent s'intercaler ;
#   - « le numéro "25" » — le chiffre est souvent entre guillemets, et pas
#     seulement en gras.
# Sans elles, une comparaison de prompts a montré les lectures de dossards
# tomber de 16 à 1, alors que le modèle les avait bel et bien écrites : c'est
# l'analyseur qui ne les voyait plus, pas le modèle qui avait cessé de lire.
GUILLEMETS = r"[«»\"'“”‘’]*"
DOS_PRIM = re.compile(
    r"(?:num[ée]ros?|dossards?|n\s*[°o]\s*)(?:\s+de\s+course)?"
    r"\s*" + GUILLEMETS + r"\s*\**\s*(\d{1,3})(?!:)\s*\**\s*" + GUILLEMETS,
    re.IGNORECASE,
)
# Nombre en gras strictement (pas de ponctuation après le chiffre) : gère les
# listes « les numéros de course sont lisibles : **09** (gauche), **38** (c.) et
# **76** (d.) ». `\*\*1\*\*` ne matche pas `**1.**` ni `**[00:17]**`.
BOLD_NUM = re.compile(r"\*\*(\d{1,3})(?!:)\*\*")

# Plaque minéralogique : le mot « plaque », puis la valeur alpha-numérique.
# Formes vues : `plaque d'immatriculation (« BB 123-CC »)`,
#              `plaque d'immatriculation (BB-123-CC)`.
# Entre le mot « plaque » et la valeur, les modèles intercalent ce qu'ils veulent :
# « plaque d'immatriculation **lisible :** "CC-456-DD" », « la plaque indique
# (BB-123-CC) ». L'ancien motif exigeait la valeur juste après le mot-clé et
# ratait donc le cas réel de VID_20260201_075154.mp4, dont la plaque est pourtant
# en base. On tolère désormais jusqu'à 40 caractères intercalés.
#
# La VALEUR reste sensible à la casse — les modèles écrivent les plaques en
# majuscules. Avec IGNORECASE sur cette partie, « la moto 12 par » suffirait à
# fabriquer une fausse plaque : trois lettres, un nombre, trois lettres.
PLAQUE = re.compile(
    r"(?i:plaques?\s*(?:d\s*[’']\s*immatriculation|min[eé]ralogique)?)"
    r"[^\n]{0,40}?"
    r"([A-Z][A-Z0-9]{0,2}[-\u2013 ][0-9]{1,4}[-\u2013 ][A-Z][A-Z0-9]{0,2})"
)

# Mots de doute → `certitude = 'incertain'` si le contexte proche en contient.
# Relevé sur les 199 réponses réelles, avec le nombre de rushes concernés :
# semble 57, paraît 54, flou 39, partiellement 17, probabl 12, brumeux 9,
# possiblement 4, incertain 4, illisible 1. Les quatre derniers termes viennent
# de la liste d'origine et ne sont pas attestés dans ce corpus — gardés parce
# qu'ils ne coûtent rien et couvrent des tournures voisines.
DOUTES = (
    "incertain", "probabl", "peut-être", "peut etre", "semble", "paraît",
    "parait", "flou", "partiellement", "brumeux", "possiblement", "illisible",
    "à peine", "moins certain", "difficile",
)

# Chaque terme est ancré sur un DÉBUT de mot, sans fin ancrée : « flou » doit
# attraper « floue » et « probabl » attraper « probablement », mais « paraît »
# ne doit PAS attraper « apparaît ». Sans cette ancre, « le numéro 46 apparaît
# clairement » était classé douteux — l'inverse de ce que le texte dit.
# « semble » de même ne doit pas attraper « ressemblant ».
RE_DOUTE = re.compile(r"\b(?:" + "|".join(re.escape(d) for d in DOUTES) + r")",
                      re.IGNORECASE)


def _phrases(ligne: str) -> list[tuple[int, int, str]]:
    """Découpe une ligne en phrases : (début, fin, phrase).

    Les bornes portent sur la ligne BRUTE. C'est le correctif du bug qui
    classait « le numéro 76 semble être lisible » comme affirmé alors que
    « semble » est bien dans la liste : la phrase était mesurée après `strip()`,
    donc plus courte que son étendue réelle, et la position de la lecture
    tombait hors de toutes les phrases.

    On garde le découpage en phrases parce qu'une ligne peut en tenir
    plusieurs, dont « progression difficile » qui ne dit rien de la certitude
    de lecture d'un numéro.
    """
    morceaux: list[tuple[int, int, str]] = []
    pos = 0
    for match in re.finditer(r"[.!?]\s+|[.!?]+\s*$|\n", ligne):
        fin = match.end()
        if ligne[pos:fin].strip():
            morceaux.append((pos, fin, ligne[pos:fin]))
        pos = fin
    if pos < len(ligne) and ligne[pos:].strip():
        morceaux.append((pos, len(ligne), ligne[pos:]))
    return morceaux


def _phrase_contenant(phrases: list[tuple[int, int, str]], pos: int) -> str:
    for debut, fin, phrase in phrases:
        if debut <= pos < fin:
            return phrase
    return ""


def _doute(phrase: str) -> str:
    return "incertain" if RE_DOUTE.search(phrase) else "affirme"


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
    """Liste blanche des dossards 01-78, appliquée EN SORTIE (jamais au prompt).

    **Deux chiffres au maximum.** Les dossards du Documentary Project vont de 01 à
    78 ; une valeur à trois chiffres est soit une plaque d'une autre course
    (constaté sur 005, 006, 007 — d'anciennes motos présentes le jour de
    l'arrivée), soit une mauvaise lecture. `int("005") = 5` passait la liste
    blanche et se résolvait vers le pilote n° 5 : une fausse identification.

    Une lecture écartée ici n'est pas perdue : elle devient candidate à la
    contre-analyse Gemini, qui pourrait par exemple corriger « 077 » en « 77 ».
    """
    for o in obs:
        if o["type"] == "dossard":
            v = o["valeur"]
            o["plausible"] = len(v) <= 2 and v.isdigit() and 1 <= int(v) <= 78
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
