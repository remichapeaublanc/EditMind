#!/usr/bin/env python3
"""
ingest_gladia_to_db.py — Ingestion des transcriptions Gladia en BDD.

Portage Jalon 2 depuis EditMind_v0 (app/scripts/ingest_gladia_to_db.py).
Lit les JSON Gladia sur le partage NAS et les insère en BDD :
  - transcription.gladia_segment (1 ligne par utterance Gladia avec sentiment + emotion)
  - transcription.gladia_summary (1 ligne par fichier avec résumé)

Usage :
    python3 scripts/transcription/ingest_gladia_to_db.py [--host HOST] [--limit N] [--force]

Idempotent : skippe les file_id dont les utterances Gladia sont déjà ingérées
(UNIQUE constraint sur (file_id, segment_idx) + ON CONFLICT DO NOTHING).
"""

import argparse
import json
import os
import sys
from collections import Counter

from editmind_client import get_db

# Path côté container Docker (cf. docker-compose.yaml : /lrt/TRANSCRIPT:rw)
GLADIA_ROOT = "/lrt/TRANSCRIPT"

# Marqueurs de bug Gladia : si le résumé contient une de ces signatures,
# le marquer is_valid=FALSE (le LLM a renvoyé sa consigne au lieu du résumé).
# Découverts empiriquement sur ~1050 cas.
SUMMARY_BUG_MARKERS = (
    "summary should be created",        # "A summary should be created in English"
    "summary should be brief",          # "A summary should be brief and in English"
    "summary should be written",        # "A summary should be written in English"
    "summary should be a",              # "A summary should be a brief restatement..."
    "summary should capture",           # variante
    "response should be",               # "A response should be..."
    "should be brief and in english",
    "should be in english",
    "a brief response",
    "a summary in english",
    "a summary in french",
)


def load_files_for_gladia(conn):
    """Retourne [(file_id, rel_path)] pour tous les fichiers ayant un rel_path."""
    rows = conn.execute("""
        SELECT id, rel_path
        FROM public.files
        WHERE rel_path IS NOT NULL
        ORDER BY id
    """).fetchall()
    return [(r["id"], r["rel_path"]) for r in rows]


def rel_to_gladia_path(rel_path):
    """Convertit rel_path BDD → path JSON Gladia.

    Ex : 'RUSHES/2026-02-06/JULES/.../J015C036_260206OV.MXF'
       → '/lrt/TRANSCRIPT/2026-02-06/JULES/.../J015C036_260206OV.json'
    """
    rp = rel_path
    if rp.startswith("RUSHES/"):
        rp = rp[len("RUSHES/"):]
    return os.path.join(GLADIA_ROOT, os.path.splitext(rp)[0] + ".json")


def find_sentiment_for_utterance(utterance, sentiment_results):
    """Cherche le résultat sentiment_analysis qui couvre la même fenêtre TC.

    Stratégie :
    1. Match exact start/end (cas standard — Gladia génère 1-1)
    2. Sinon : max overlap (filet de sécurité)

    Retourne (sentiment, emotion) ou (None, None).
    """
    if not sentiment_results:
        return None, None

    u_start = utterance.get("start", 0)
    u_end = utterance.get("end", 0)

    # Match exact
    for s in sentiment_results:
        if abs(s.get("start", 0) - u_start) < 0.01 and abs(s.get("end", 0) - u_end) < 0.01:
            return s.get("sentiment"), s.get("emotion")

    # Max overlap
    best = None
    best_overlap = 0
    for s in sentiment_results:
        s_start = s.get("start", 0)
        s_end = s.get("end", 0)
        overlap = max(0, min(u_end, s_end) - max(u_start, s_start))
        if overlap > best_overlap:
            best_overlap = overlap
            best = s

    if best and best_overlap > 0:
        return best.get("sentiment"), best.get("emotion")

    return None, None


def detect_summary_validity(summary_obj):
    """Retourne (text, is_valid). Détecte les bugs Gladia connus."""
    if not summary_obj or not isinstance(summary_obj, dict):
        return None, False

    if summary_obj.get("is_empty") is True:
        return None, False

    if summary_obj.get("success") is False:
        return summary_obj.get("results"), False

    text = summary_obj.get("results")
    if not text or not isinstance(text, str):
        return None, False

    text = text.strip()
    if len(text) < 5:
        return text, False

    # Bug typique Gladia : le LLM retourne sa consigne au lieu du résumé
    for marker in SUMMARY_BUG_MARKERS:
        if marker.lower() in text.lower():
            return text, False

    return text, True


def insert_gladia_segments(conn, rows):
    """Insère les segments un par un (ON CONFLICT DO NOTHING pour l'idempotence)."""
    n = 0
    for row in rows:
        conn.execute("""
            INSERT INTO transcription.gladia_segment
              (file_id, segment_idx, start_s, end_s, text, language,
               speaker, channel, sentiment, emotion, confidence, words)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (file_id, segment_idx) DO NOTHING
        """, row)
        n += 1
    return n


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--host", default=None, help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    p.add_argument("--limit", type=int, default=0, help="Limiter à N fichiers (test)")
    p.add_argument("--force", action="store_true",
                   help="Re-ingestion même si déjà présent (DELETE + reINSERT)")
    p.add_argument("--verbose", action="store_true", help="Logs par fichier")
    args = p.parse_args()

    print(f"[gladia-ingest] limit={args.limit} force={args.force}")

    with get_db(host=args.host) as conn:
        # Index files
        print("[gladia-ingest] Chargement index files...")
        files = load_files_for_gladia(conn)
        print(f"[gladia-ingest] → {len(files)} files en BDD")

        # Skip set
        already_ingested = set()
        already_summary = set()
        if not args.force:
            already_ingested = {r["file_id"] for r in conn.execute(
                "SELECT DISTINCT file_id FROM transcription.gladia_segment"
            ).fetchall()}
            already_summary = {r["file_id"] for r in conn.execute(
                "SELECT file_id FROM transcription.gladia_summary"
            ).fetchall()}
            print(f"[gladia-ingest] → {len(already_ingested)} file_id déjà ingérés segments")
            print(f"[gladia-ingest] → {len(already_summary)} file_id déjà ingérés summaries")

        if args.limit > 0:
            files = files[:args.limit]
            print(f"[gladia-ingest] → limité à {len(files)} pour test")

        # Stats
        n_files_processed = 0
        n_files_no_json = 0
        n_files_invalid_json = 0
        n_files_empty_utterances = 0
        n_files_skipped_segments = 0
        n_files_skipped_summary = 0
        n_segments_inserted = 0
        n_summaries_valid = 0
        n_summaries_invalid = 0
        sentiment_counts = Counter()
        emotion_counts = Counter()

        for i, (file_id, rel_path) in enumerate(files, 1):
            gladia_path = rel_to_gladia_path(rel_path)
            if not os.path.exists(gladia_path):
                n_files_no_json += 1
                continue

            try:
                with open(gladia_path) as f:
                    doc = json.load(f)
            except Exception as e:
                n_files_invalid_json += 1
                print(f"  ❌ JSON invalide {gladia_path}: {e}")
                continue

            result = doc.get("result") or {}
            transcription = result.get("transcription") or {}
            utterances = transcription.get("utterances") or []
            sentiment_results = ((result.get("sentiment_analysis") or {}).get("results")) or []
            summary_obj = result.get("summarization") or {}

            # ─── Segments ───────────────────────────────────────────────
            do_segments = (file_id not in already_ingested) or args.force

            if not utterances:
                n_files_empty_utterances += 1

            if do_segments and utterances:
                # Si --force, on supprime d'abord les anciennes lignes
                if args.force:
                    conn.execute("DELETE FROM transcription.gladia_segment WHERE file_id = ?", (file_id,))

                rows = []
                for idx, u in enumerate(utterances):
                    u_text = (u.get("text") or "").strip()
                    u_lang = u.get("language")
                    u_start = u.get("start")
                    u_end = u.get("end")
                    u_speaker = u.get("speaker")
                    u_channel = u.get("channel")
                    u_conf = u.get("confidence")
                    u_words = u.get("words")

                    if u_start is None or u_end is None:
                        continue

                    sentiment, emotion = find_sentiment_for_utterance(u, sentiment_results)
                    if sentiment:
                        sentiment_counts[sentiment] += 1
                    if emotion:
                        emotion_counts[emotion] += 1

                    rows.append((
                        file_id, idx,
                        float(u_start), float(u_end),
                        u_text or None,
                        u_lang,
                        int(u_speaker) if u_speaker is not None else None,
                        int(u_channel) if u_channel is not None else None,
                        sentiment, emotion,
                        float(u_conf) if u_conf is not None else None,
                        json.dumps(u_words) if u_words is not None else None,
                    ))

                if rows:
                    n_segments_inserted += insert_gladia_segments(conn, rows)
            elif file_id in already_ingested:
                n_files_skipped_segments += 1

            # ─── Summary ────────────────────────────────────────────────
            do_summary = (file_id not in already_summary) or args.force

            if do_summary:
                text, is_valid = detect_summary_validity(summary_obj)
                exec_time = summary_obj.get("exec_time")
                # Langue : Gladia ne la donne pas explicitement pour le summary,
                # on prend la langue majoritaire des utterances comme proxy
                lang_counts = Counter(u.get("language") for u in utterances if u.get("language"))
                summary_lang = lang_counts.most_common(1)[0][0] if lang_counts else None

                if text or summary_obj:
                    if args.force:
                        conn.execute("DELETE FROM transcription.gladia_summary WHERE file_id = ?", (file_id,))
                    conn.execute("""
                        INSERT INTO transcription.gladia_summary
                          (file_id, summary_text, summary_language, is_valid, exec_time)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT (file_id) DO NOTHING
                    """, (file_id, text, summary_lang, is_valid,
                          float(exec_time) if exec_time is not None else None))
                    if is_valid:
                        n_summaries_valid += 1
                    else:
                        n_summaries_invalid += 1
            else:
                n_files_skipped_summary += 1

            n_files_processed += 1

            if i % 200 == 0:
                conn.commit()
                print(f"  [{i:>5}/{len(files)}] segments_ins={n_segments_inserted} "
                      f"sum_valid={n_summaries_valid} sum_invalid={n_summaries_invalid} "
                      f"no_json={n_files_no_json}")

            if args.verbose:
                print(f"  fid={file_id} utts={len(utterances)} sentiments={len(sentiment_results)}")

        conn.commit()
        print()
        print("=== INGESTION GLADIA TERMINÉE ===")
        print(f"Fichiers traités       : {n_files_processed}")
        print(f"Fichiers sans JSON     : {n_files_no_json}")
        print(f"Fichiers JSON invalide : {n_files_invalid_json}")
        print(f"Fichiers utterances=0  : {n_files_empty_utterances}")
        print(f"Fichiers skip segments : {n_files_skipped_segments}")
        print(f"Fichiers skip summary  : {n_files_skipped_summary}")
        print()
        print(f"Segments insérés       : {n_segments_inserted}")
        print(f"Summaries valides      : {n_summaries_valid}")
        print(f"Summaries invalides    : {n_summaries_invalid}")
        print()
        print("Distribution sentiments (top 10) :")
        for s, c in sentiment_counts.most_common(10):
            print(f"  {s:<20}: {c}")
        print()
        print("Distribution emotions (top 20) :")
        for e, c in emotion_counts.most_common(20):
            print(f"  {e:<20}: {c}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
