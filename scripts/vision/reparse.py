#!/usr/bin/env python3
"""reparse.py — rejoue l'analyse du texte sur les descriptions déjà en base.

Pourquoi ce script existe : `vision_analyses.description` contient le texte
INTÉGRAL rendu par le modèle. Tout ce que `parse_description.py` en tire —
résumé, segments, observations, certitude, plausibilité — peut donc être
recalculé **sans un seul appel API**. Quand on corrige l'analyseur, on n'a pas
à repayer les heures d'extraction ni les appels au modèle : on rejoue.

Ce que le rejeu répare, mesuré sur la répétition du 11 août :
  - le résumé global, jeté sur les 198 descriptions (colonne `resume`, ajoutée
    par la migration 008) — 102 en portent un vrai ;
  - les plages de temps perdues quand le modèle écrit « De [00:00] à [01:08] »
    au lieu d'une puce horodatée ;
  - la certitude des lectures, faussée par un bug de fenêtre de phrase ;
  - les 8 fausses identifications dues aux valeurs à 3 chiffres (`int("005")`
    valait 5 et se résolvait vers le pilote n° 5).

Segments et observations sont RECRÉÉS (supprimés puis réinsérés) : ils sont
entièrement dérivés du texte, aucune information humaine n'y est saisie. Les
lignes de `vision_analyses` et les archives JSON, elles, ne sont jamais touchées.

Usage :
    python3 reparse.py --a-blanc          # mesure le avant/après, n'écrit rien
    python3 reparse.py                    # applique
    python3 reparse.py --moteur gemma-4-31b-it
"""

from __future__ import annotations

import argparse
import re
import os
import sys

_ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ICI)

from editmind_client import get_db  # noqa: E402  (règle n°2 du projet)

from parse_description import (  # noqa: E402
    ajouter_plausible,
    decouper_segments,
    extraire_observations,
    extraire_resume,
)


def resoudre_personne(conn, obs: dict):
    """Même règle que le worker : on ne résout QUE les lectures affirmées et
    plausibles. Une lecture douteuse ne doit pas créer d'identification — c'est
    précisément ce qui a produit les 8 fausses identifications en base."""
    if not (obs.get("plausible") and obs["certitude"] == "affirme"):
        return None
    if obs["type"] == "dossard":
        ligne = conn.execute("SELECT id FROM persons WHERE bib_number=%s LIMIT 1",
                             (int(obs["valeur"]),)).fetchone()
    else:
        # Même règle que le worker : réduire des DEUX côtés à lettres et chiffres.
        # Les plaques sont stockées avec des tirets (`AA-000-AA`) et lues avec des
        # espaces (`FB 793-HK`) — une comparaison exacte n'en rapproche aucune.
        # La réduction se fait dans la requête, jamais en base.
        reduite = re.sub(r"[^A-Z0-9]", "", (obs["valeur"] or "").upper())
        if len(reduite) < 5:
            return None
        ligne = conn.execute(
            "SELECT id FROM persons "
            "WHERE regexp_replace(upper(license_plate), '[^A-Z0-9]', '', 'g') "
            "    = regexp_replace(upper(%s),       '[^A-Z0-9]', '', 'g') "
            "LIMIT 1",
            (obs["valeur"],)).fetchone()
    return ligne["id"] if ligne else None


def analyser(texte: str) -> dict:
    observations = ajouter_plausible(extraire_observations(texte))
    return {
        "resume": extraire_resume(texte),
        "segments": decouper_segments(texte),
        "observations": observations,
    }


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--a-blanc", action="store_true",
                   help="mesure le avant/après sans rien écrire")
    p.add_argument("--moteur", default=None, help="ne rejouer qu'un moteur")
    p.add_argument("--host", default=None, help="hôte PostgreSQL (sinon PG_HOST)")
    a = p.parse_args(argv)

    with get_db(a.host) as conn:
        analyses = conn.execute(
            "SELECT a.id, a.file_id, a.moteur, a.description, a.resume, f.filename "
            "FROM vision_analyses a JOIN files f ON f.id = a.file_id "
            "WHERE (%s IS NULL OR a.moteur = %s) ORDER BY a.id",
            (a.moteur, a.moteur)).fetchall()

        avant = conn.execute(
            "SELECT (SELECT count(*) FROM vision_segments)          AS segments, "
            "       (SELECT count(*) FROM vision_observations)      AS observations, "
            "       (SELECT count(*) FROM vision_observations "
            "         WHERE certitude='incertain')                  AS incertaines, "
            "       (SELECT count(*) FROM vision_observations "
            "         WHERE person_id IS NOT NULL)                  AS resolues, "
            "       (SELECT count(*) FROM vision_analyses "
            "         WHERE resume IS NOT NULL)                     AS resumes").fetchone()

    print(f"{len(analyses)} analyses à rejouer\n")
    print(f"{'':22} {'avant':>8} {'après':>8}")

    apres = {"segments": 0, "observations": 0, "incertaines": 0,
             "resolues": 0, "resumes": 0}
    resultats = []
    with get_db(a.host) as conn:
        for ligne in analyses:
            texte = ligne["description"] or ""
            if not texte.strip():
                continue
            r = analyser(texte)
            for o in r["observations"]:
                o["person_id"] = resoudre_personne(conn, o)
            apres["segments"] += len(r["segments"])
            apres["observations"] += len(r["observations"])
            apres["incertaines"] += sum(1 for o in r["observations"]
                                        if o["certitude"] == "incertain")
            apres["resolues"] += sum(1 for o in r["observations"] if o["person_id"])
            apres["resumes"] += 1 if r["resume"] else 0
            resultats.append((ligne, r))

    for cle in ("resumes", "segments", "observations", "incertaines", "resolues"):
        print(f"{cle:22} {avant[cle]:>8} {apres[cle]:>8}")

    if a.a_blanc:
        print("\n(à blanc : rien n'a été écrit)")
        return 0

    with get_db(a.host) as conn:
        for ligne, r in resultats:
            conn.execute("UPDATE vision_analyses SET resume=%s WHERE id=%s",
                         (r["resume"], ligne["id"]))
            conn.execute("DELETE FROM vision_segments WHERE analyse_id=%s",
                         (ligne["id"],))
            conn.execute("DELETE FROM vision_observations WHERE analyse_id=%s",
                         (ligne["id"],))
            for s in r["segments"]:
                conn.execute(
                    "INSERT INTO vision_segments (analyse_id, file_id, t_debut_s, "
                    "                             t_fin_s, texte) "
                    "VALUES (%s,%s,%s,%s,%s)",
                    (ligne["id"], ligne["file_id"], s["t_debut_s"], s.get("t_fin_s"),
                     s["texte"]))
            for o in r["observations"]:
                conn.execute(
                    "INSERT INTO vision_observations (analyse_id, file_id, type, "
                    "        valeur, certitude, t_debut_s, person_id, plausible) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                    (ligne["id"], ligne["file_id"], o["type"], o["valeur"],
                     o["certitude"], o.get("t_debut_s"), o["person_id"],
                     bool(o.get("plausible"))))
    print(f"\n{len(resultats)} analyses rejouées et écrites.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
