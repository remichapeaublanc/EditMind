#!/usr/bin/env python3
"""diagnostic_429.py — faire parler un 429 de l'API Google, un appel à la fois.

Pourquoi ce script existe : `bench_description.appeler` réessaie cinq fois et ne
montre que « HTTP 429 ». Or le corps de la réponse nomme EXPLICITEMENT la limite
touchée (`GenerateRequestsPerMinutePerProjectPerModel`,
`...PerDayPerProjectPerModel`, `GenerateContentInputTokensPerModelPerMinute`…).
Sans lui, on ne peut que supposer — et trois hypothèses successives se sont déjà
révélées fausses : le plafond journalier (le tableau de bord affiche 2/20), le
budget par minute (des 429 tombent 25 minutes après le dernier jeton consommé),
et les jetons brûlés par les réessais (le graphe des jetons d'entrée reste à zéro).

Ce script fait **UN SEUL appel**, sans aucune reprise, et montre tout :
le code HTTP, les en-têtes de quota s'ils existent, et le corps complet.

Usage :
    python3 diagnostic_429.py --file-id 3476          # envoie un proxy HQ existant
    python3 diagnostic_429.py --file-id 3476 --texte-seul   # aucune vidéo, texte nu
"""
from __future__ import annotations

import argparse
import json
import os
import sys

import requests

_ICI = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _ICI)

from bench_description import BASE, MODELES, televerser  # noqa: E402

MODELE = "gemini-3.6-flash"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--file-id", type=int, help="rush dont le proxy HQ est déjà encodé")
    p.add_argument("--budget", default="high", choices=["low", "medium", "high"])
    p.add_argument("--texte-seul", action="store_true",
                   help="n'envoie AUCUNE vidéo : isole le modèle de la Files API")
    a = p.parse_args(argv)

    cle = os.environ.get("GOOGLE_API_KEY", "").strip()
    if not cle:
        sys.exit("GOOGLE_API_KEY absent de l'environnement.")

    if a.texte_seul:
        # Une requête minuscule. Si elle passe alors qu'une requête vidéo échoue,
        # la limite ne porte pas sur le modèle mais sur l'envoi ou la taille.
        parties = [{"text": "Réponds simplement : bonjour."}]
        print("Requête TEXTE SEUL (aucune vidéo envoyée)")
    else:
        chemin = os.path.join(
            os.environ.get("VISION_DATA", "/data/vision"),
            "_experience", f"{a.file_id}_hq.mp4")
        if not os.path.exists(chemin):
            sys.exit(f"proxy absent : {chemin} — encode-le d'abord.")
        taille = os.path.getsize(chemin)
        print(f"Vidéo : {chemin} ({taille/1e6:.0f} Mo)")
        fichier = televerser(chemin, cle)
        parties = [{"file_data": {"mime_type": fichier["mimeType"],
                                  "file_uri": fichier["uri"]}},
                   {"text": "Décris cette vidéo en trois phrases."}]

    corps = {"contents": [{"parts": parties}],
             "generationConfig": {"maxOutputTokens": 512,
                                  "mediaResolution": f"MEDIA_RESOLUTION_{a.budget.upper()}"}}

    print(f"Modèle {MODELE}, budget MEDIA_RESOLUTION_{a.budget.upper()}")
    print("→ UN SEUL appel, aucune reprise.\n")

    r = requests.post(f"{BASE}/v1beta/models/{MODELE}:generateContent",
                      headers={"x-goog-api-key": cle,
                               "Content-Type": "application/json"},
                      json=corps, timeout=240)

    print(f"CODE HTTP : {r.status_code}\n")
    interessants = {k: v for k, v in r.headers.items()
                    if any(m in k.lower() for m in
                           ("quota", "ratelimit", "retry", "limit"))}
    print("EN-TÊTES de quota :", json.dumps(interessants, indent=2) if interessants
          else "(aucun — Google n'en renvoie pas sur cette route)")
    print("\nCORPS COMPLET DE LA RÉPONSE :")
    if r.status_code == 200:
        u = r.json().get("usageMetadata", {})
        print(json.dumps(u, indent=2, ensure_ascii=False))
    else:
        print(r.text[:4000])
    return 0


if __name__ == "__main__":
    sys.exit(main())
