#!/usr/bin/env python3
"""whisper_batch.py — Transcription Whisper locale (side-source), MLX.

Portage Jalon 2 depuis EditMind_v0 (app/scripts/whisper_batch.py), tel quel.

⚠️ Ce script tourne SUR LE MAC (GPU Apple Silicon via MLX), PAS dans le
container EditMind. Aucune dépendance à editmind_client : il ne touche pas
la base, il lit/écrit uniquement des fichiers sur le partage NAS monté en
local (/Volumes/...). L'ingestion de ses sorties en BDD se fait ensuite via
scripts/transcription/ingest_whisper_to_db.py (celui-là tourne côté
container/BDD).

Lance Whisper (mlx-whisper large-v3-turbo) sur les fichiers extraits FLAC.
Écrit les JSON dans TRANSCRIPT_WHISPER_ROOT (partage NAS TEMP).

Modes :
  --mode empty  : seulement les fichiers où Gladia a rendu vide (PRIORITÉ : Batch A)
  --mode full   : seulement les fichiers où Gladia a rendu du texte (Batch B)
  --mode all    : tous les fichiers

Configuration Whisper validée (config B + auto-detect) :
  - Pas de --language (auto-detect)
  - --condition-on-previous-text False
  - --temperature 0
  - --hallucination-silence-threshold 2.0

Usage local Mac :
  source ~/.venvs/whisper-test/bin/activate
  python scripts/transcription/mac/whisper_batch.py --mode empty
  python scripts/transcription/mac/whisper_batch.py --mode full --limit 100
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import timedelta

# Paths Mac (script tourne sur Mac, partage NAS TEMP monté en local)
EXTRACT_ROOT = "/Volumes/TEMP/DEMO-SHOOT/EXTRACT"
TRANSCRIPT_GLADIA_ROOT = "/Volumes/TEMP/DEMO-SHOOT/TRANSCRIPT"
TRANSCRIPT_WHISPER_ROOT = "/Volumes/TEMP/DEMO-SHOOT/TRANSCRIPT_WHISPER"

WHISPER_MODEL = "mlx-community/whisper-large-v3-turbo"


def gladia_path_to_rel(gladia_json_path):
    """Convertit /Volumes/.../TRANSCRIPT/A/B.json → A/B (rel sans extension)."""
    rel = gladia_json_path[len(TRANSCRIPT_GLADIA_ROOT) + 1:]
    return os.path.splitext(rel)[0]


def is_gladia_empty(gladia_json_path):
    """Retourne True si le JSON Gladia est vide (full_transcript vide)."""
    try:
        with open(gladia_json_path) as f:
            d = json.load(f)
        ft = (d.get("result", {}).get("transcription", {}) or {}).get("full_transcript") or ""
        return not ft.strip()
    except Exception:
        return False


def collect_files(mode):
    """Retourne la liste des (rel_no_ext, flac_path, gladia_json_path) à traiter."""
    files = []
    for dirpath, _, filenames in os.walk(TRANSCRIPT_GLADIA_ROOT):
        for fn in filenames:
            if not fn.endswith(".json"):
                continue
            gladia_path = os.path.join(dirpath, fn)
            rel = gladia_path_to_rel(gladia_path)
            flac = os.path.join(EXTRACT_ROOT, rel + ".flac")
            if not os.path.exists(flac):
                continue
            empty = is_gladia_empty(gladia_path)
            if mode == "empty" and not empty:
                continue
            if mode == "full" and empty:
                continue
            files.append((rel, flac, gladia_path))
    return files


def whisper_output_path(rel_no_ext):
    return os.path.join(TRANSCRIPT_WHISPER_ROOT, rel_no_ext + ".json")


def run_whisper(flac_path, output_dir, output_name):
    """Lance mlx_whisper avec config B + auto-detect + word-timestamps.

    v2 : ajout de --word-timestamps True pour précision au mot. Les JSON
    incluent un champ `words` par segment avec start/end par mot (nécessaire
    pour le merge tri-source et pour le montage précis au mot près).
    """
    os.makedirs(output_dir, exist_ok=True)
    cmd = [
        "mlx_whisper", flac_path,
        "--model", WHISPER_MODEL,
        # Pas de --language → auto-detect
        "--output-format", "json",
        "--output-dir", output_dir,
        "--output-name", output_name,
        "--condition-on-previous-text", "False",
        "--temperature", "0",
        "--hallucination-silence-threshold", "2.0",
        "--word-timestamps", "True",    # granularité mot (précision montage + merge tri-source)
        "--verbose", "False",
    ]
    t0 = time.time()
    try:
        subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=600)
        return time.time() - t0, True, None
    except subprocess.CalledProcessError as e:
        return time.time() - t0, False, (e.stderr or "")[-300:]
    except subprocess.TimeoutExpired:
        return 600, False, "TIMEOUT"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["empty", "full", "all"], required=True)
    p.add_argument("--limit", type=int, default=0, help="Limite nombre de fichiers (0 = pas de limite)")
    p.add_argument("--start", type=int, default=0, help="Skip les N premiers fichiers (resume)")
    p.add_argument("--force", action="store_true", help="Re-traite même si JSON Whisper existe déjà")
    args = p.parse_args()

    print(f"[whisper_batch] mode={args.mode} limit={args.limit} start={args.start} force={args.force}")
    print("[whisper_batch] Collecte des fichiers...")
    all_files = collect_files(args.mode)
    print(f"[whisper_batch] → {len(all_files)} fichiers candidats en mode {args.mode}")

    # Resume + limit
    files = all_files[args.start:]
    if args.limit > 0:
        files = files[:args.limit]
    print(f"[whisper_batch] → {len(files)} fichiers à traiter (après start/limit)")

    # Output dir + skip déjà fait
    if not args.force:
        before = len(files)
        files = [f for f in files if not os.path.exists(whisper_output_path(f[0]))]
        skipped = before - len(files)
        if skipped > 0:
            print(f"[whisper_batch] → {skipped} fichiers skippés (Whisper JSON déjà présent)")

    print(f"[whisper_batch] → {len(files)} fichiers à transcrire effectivement")
    if not files:
        print("[whisper_batch] Rien à faire.")
        return 0

    # Batch
    t_global = time.time()
    n_ok, n_err, n_lang_other = 0, 0, 0
    lang_counts = {}
    for i, (rel, flac, gladia) in enumerate(files, 1):
        out_dir = os.path.join(TRANSCRIPT_WHISPER_ROOT, os.path.dirname(rel))
        out_name = os.path.basename(rel)
        wt, ok, err = run_whisper(flac, out_dir, out_name)
        if ok:
            n_ok += 1
            # Lecture rapide pour stats langue
            jp = os.path.join(out_dir, out_name + ".json")
            try:
                with open(jp) as f:
                    d = json.load(f)
                lang = d.get("language", "?")
                lang_counts[lang] = lang_counts.get(lang, 0) + 1
                if lang and lang != "fr":
                    n_lang_other += 1
            except Exception:
                pass
        else:
            n_err += 1
            print(f"  ❌ [{i}/{len(files)}] {rel} ({wt:.1f}s): {err[:100]}")

        # Progress + ETA toutes les 25 itérations
        if i % 25 == 0 or i == len(files):
            elapsed = time.time() - t_global
            rate = i / elapsed
            eta = (len(files) - i) / rate if rate > 0 else 0
            print(f"  [{i:>5}/{len(files)}] {rate:.2f} fichiers/s | ok={n_ok} err={n_err} non-fr={n_lang_other} | ETA: {timedelta(seconds=int(eta))}")

    total = time.time() - t_global
    print()
    print("=" * 70)
    print("=== BATCH TERMINÉ ===")
    print("=" * 70)
    print(f"Total wall-time : {timedelta(seconds=int(total))}")
    print(f"Fichiers OK     : {n_ok}/{len(files)}")
    print(f"Fichiers erreur : {n_err}")
    print("Langues détectées :")
    for lang, count in sorted(lang_counts.items(), key=lambda x: -x[1]):
        print(f"  {lang:<8}: {count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
