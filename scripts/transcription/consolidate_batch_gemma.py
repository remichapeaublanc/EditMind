#!/usr/bin/env python3
"""consolidate_batch_gemma.py — Consolidation tri-source (Gladia + Whisper) via Gemma.

Portage Jalon 2 depuis EditMind_v0 (app/scripts/consolidate_batch_gemma.py).
Pipeline batch multi-segments par fichier, utilisant Gemma 3 27B (Google AI
Studio, palier gratuit — décision projet).

Note (2026-08) : la consolidation des ~61 000 segments existants est déjà
faite en base (cf. audit_archive/2_AUDIT.md §A). Ce script sert
désormais à la MAINTENANCE/REPRISE — fichiers ratés, quota interrompu, ou
nouveaux fichiers ingérés depuis — pas à un nouveau batch massif.

Stratégie de chunking :
  - Fichier ≤ chunk_size (défaut 18) → 1 chunk = fichier complet
  - Fichier > chunk_size → chunks contigus de chunk_size unités

Idempotence (correctif 2026-08, cf. AUDIT §A) :
  L'ancienne version excluait un fichier de la reprise dès qu'il avait NE
  SERAIT-CE QU'UNE ligne consolidée (sélection au fichier entier), donc un
  fichier interrompu à mi-chemin (crash, quota épuisé) restait éligible pour
  toujours à ses segments manquants. Cette version sélectionne les fichiers
  ayant des UNITÉS manquantes (comparaison COUNT attendu vs COUNT déjà fait,
  cf. select_target_files), ne rejoue que ces unités-là (cf. la boucle
  principale dans main()), et l'INSERT utilise
  ON CONFLICT (file_id, start_s, end_s) DO NOTHING (contrainte ajoutée par
  la migration 002_constraints_uniques.sql) comme filet de sécurité.

Robustesse :
  - Validation alignement output (N entrées = N segments envoyés)
  - Fallback automatique en single-segment si chunk désaligné
  - Logs structurés + reprise possible

Usage :
    GOOGLE_API_KEY=AIzaSy... python3 scripts/transcription/consolidate_batch_gemma.py \\
        --files 4148 --chunk-size 18 --commit

    # Reprise sur tous les fichiers ayant des unités manquantes :
    GOOGLE_API_KEY=AIzaSy... python3 scripts/transcription/consolidate_batch_gemma.py \\
        --all --chunk-size 18 --commit [--host HOST]
"""

import argparse
import json
import os
import socket
import sys
import time
from pathlib import Path

from editmind_client import get_db

# Timeout global socket Python : force timeout sur TOUS les sockets, même
# ceux que google-genai/httpx ne configure pas correctement.
# Anti-freeze : sockets HTTPS Google ESTABLISHED qui restent bloqués 1h+
# sans activité, malgré http_options.timeout.
socket.setdefaulttimeout(180)

# app/ est le répertoire monté en /app dans le container ; les modules
# `modules.consolidation.*` s'importent en top-level, identiquement en
# container et depuis ce script hors container (Mac / hôte NAS).
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "app"))

from modules.consolidation.prompt_builder import (  # noqa: E402
    build_system_prompt,
    build_user_message,
    build_user_message_multi,
)
from modules.consolidation.aligner import (  # noqa: E402
    build_consolidation_units,
    fetch_gladia_summary,
    FileMetaCache,
)
from modules.consolidation.llm_client_gemini import LLMClientGemini  # noqa: E402


INSERT_SQL = """
INSERT INTO transcription.consolidated_segment (
    file_id, speaker_id, start_s, end_s,
    text, language, text_source,
    gladia_text_raw, whisper_text_raw,
    sentiment, emotion,
    is_pepite, narrative_rating, tags, person_mentions,
    merge_confidence, decision_reason, decision_metadata, needs_review
) VALUES (
    ?, ?, ?, ?,
    ?, ?, ?,
    ?, ?,
    ?, ?,
    ?, ?, ?, ?,
    ?, ?, ?::jsonb, ?
)
ON CONFLICT (file_id, start_s, end_s) DO NOTHING
"""


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--files", help="Liste de file_id séparés par virgule")
    g.add_argument("--all", action="store_true", help="Tous les fichiers ayant des unités non encore consolidées")
    p.add_argument("--limit", type=int, default=0,
                   help="Limite de fichiers (avec --all)")
    p.add_argument("--model", default="gemma-3-27b-it",
                   help="Modèle Gemma (défaut gemma-3-27b-it)")
    p.add_argument("--chunk-size", type=int, default=18,
                   help="Nombre de segments par appel LLM (défaut 18)")
    p.add_argument("--rate-sleep", type=float, default=12.0,
                   help="Pause en s entre 2 appels (défaut 12s, anti TPM-15K Gemma 3)")
    p.add_argument("--commit", action="store_true",
                   help="Insérer en BDD (sinon dry-run)")
    p.add_argument("--print-only", action="store_true",
                   help="Print + dry-run, alias --no-commit")
    p.add_argument("--host", default=None,
                   help="hôte PostgreSQL (sinon PG_HOST de l'environnement)")
    p.add_argument("--verbose", action="store_true")
    return p.parse_args()


def classify_text_source(unit):
    g = (unit.get("gladia_text") or "").strip()
    w = (unit.get("whisper_text") or "").strip()
    if not g and not w:
        return "both_empty"
    if not g:
        return "whisper_only_source"
    if not w:
        return "gladia_only_source"
    return "ai_merge"


def select_target_files(conn, args):
    """Fichiers ayant au moins une unité de consolidation non encore insérée.

    Comparaison au niveau UNITÉ (COUNT attendu vs COUNT déjà consolidé en
    BDD pour ce fichier), pas au niveau fichier : un fichier interrompu à
    mi-chemin redevient éligible ici (cf. docstring du module — correctif
    idempotence). Les unités déjà présentes sont filtrées ensuite dans
    main() avant l'appel LLM (cf. fetch_already_consolidated_keys), et
    l'INSERT protège en plus avec ON CONFLICT DO NOTHING.
    """
    if args.files:
        return [int(x) for x in args.files.split(",") if x.strip()]
    sql = """
        WITH expected AS (
            SELECT file_id, COUNT(*) AS n_expected
            FROM public.speaker_segments
            GROUP BY file_id
            UNION ALL
            SELECT g.file_id, COUNT(*) AS n_expected
            FROM transcription.gladia_segment g
            WHERE NOT EXISTS (
                SELECT 1 FROM public.speaker_segments s WHERE s.file_id = g.file_id
            )
            GROUP BY g.file_id
        ), done AS (
            SELECT file_id, COUNT(*) AS n_done
            FROM transcription.consolidated_segment
            GROUP BY file_id
        )
        SELECT e.file_id
        FROM expected e
        LEFT JOIN done d USING (file_id)
        WHERE COALESCE(d.n_done, 0) < e.n_expected
        ORDER BY e.file_id
    """
    rows = conn.execute(sql).fetchall()
    file_ids = [r["file_id"] for r in rows]
    if args.limit > 0:
        file_ids = file_ids[:args.limit]
    return file_ids


def fetch_already_consolidated_keys(conn, file_id):
    """(start_s, end_s) déjà présents dans consolidated_segment pour ce fichier.

    Les unités sont construites depuis les mêmes lignes sources
    (speaker_segments / gladia_segment) qui ont servi à l'insertion
    initiale : mêmes valeurs float, comparaison exacte fiable.
    """
    rows = conn.execute(
        "SELECT start_s, end_s FROM transcription.consolidated_segment WHERE file_id = ?",
        (file_id,),
    ).fetchall()
    return {(r["start_s"], r["end_s"]) for r in rows}


def chunk_units(units, chunk_size):
    """Découpe les units en chunks contigus de chunk_size max."""
    return [units[i:i+chunk_size] for i in range(0, len(units), chunk_size)]


# ─── Insertion BDD ───────────────────────────────────────────────────

def insert_consolidated(conn, unit, llm_result, text_source, model_name):
    """Insère 1 unit consolidée dans BDD (avec ou sans LLM result).

    Retourne True si la ligne a effectivement été insérée, False si
    ON CONFLICT DO NOTHING l'a ignorée (déjà présente).
    """
    sentiment = unit.get("sentiment_hint")
    emotion = unit.get("emotion_hint")

    # Cas both_empty (skip LLM)
    if text_source == "both_empty":
        decision_metadata = {
            "n_gladia_overlapping": unit.get("n_gladia_overlapping"),
            "n_whisper_overlapping": unit.get("n_whisper_overlapping"),
            "has_pyannote": unit.get("has_pyannote"),
            "pyannote_segment_id": unit.get("pyannote_segment_id"),
            "model": "skip_no_llm",
        }
        result = conn.execute(INSERT_SQL, (
            unit["file_id"], unit.get("speaker_id"),
            unit["start_s"], unit["end_s"],
            None, None, "both_empty",
            None, None,
            None, None,
            False, 0, None, None,
            1.0, "both_sources_empty", json.dumps(decision_metadata), False,
        ))
        return bool(result.rowcount)

    r = llm_result or {}
    text = r.get("text")
    confidence = r.get("confidence")
    if confidence is not None:
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = None

    rating = r.get("narrative_rating")
    if rating is not None:
        try:
            rating = int(rating)
            if rating < 0 or rating > 5:
                rating = None
        except (TypeError, ValueError):
            rating = None

    tags = r.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    person_mentions = r.get("person_mentions") or []
    if not isinstance(person_mentions, list):
        person_mentions = []

    is_pepite = bool(rating is not None and rating >= 3)

    decision_metadata = {
        "n_gladia_overlapping": unit.get("n_gladia_overlapping"),
        "n_whisper_overlapping": unit.get("n_whisper_overlapping"),
        "has_pyannote": unit.get("has_pyannote"),
        "pyannote_segment_id": unit.get("pyannote_segment_id"),
        "model": model_name,
    }
    if r.get("_chunk_size"):
        decision_metadata["chunk_size"] = r["_chunk_size"]
    if r.get("_fallback_single"):
        decision_metadata["fallback_single"] = True
    if r.get("_error"):
        decision_metadata["llm_error"] = r["_error"]

    result = conn.execute(INSERT_SQL, (
        unit["file_id"], unit.get("speaker_id"),
        unit["start_s"], unit["end_s"],
        text,
        r.get("language"),
        text_source,
        unit.get("gladia_text") or None,
        unit.get("whisper_text") or None,
        sentiment, emotion,
        is_pepite, rating,
        tags if tags else None,
        person_mentions if person_mentions else None,
        confidence,
        r.get("reason"),
        json.dumps(decision_metadata),
        bool(r.get("needs_review", False)),
    ))
    return bool(result.rowcount)


# ─── Pipeline principal ──────────────────────────────────────────────

def process_chunk(llm, system_prompt, file_meta, gladia_summary,
                   chunk_units_list, args):
    """Traite 1 chunk de N units. Retourne liste de (unit, llm_result, text_source).

    Si chunk multi-seg échoue (désalignement / JSON / error), fallback en
    single-segment pour ce chunk.
    """
    # Filtrer les both_empty avant l'appel LLM
    llm_units = [u for u in chunk_units_list if classify_text_source(u) != "both_empty"]
    empty_units = [u for u in chunk_units_list if classify_text_source(u) == "both_empty"]

    results = [(u, None, "both_empty") for u in empty_units]

    if not llm_units:
        return results

    # Cas single-seg (chunk de 1 ou args.chunk_size=1)
    if len(llm_units) == 1:
        unit = llm_units[0]
        user_msg = build_user_message(
            file_meta=file_meta,
            segment_meta={
                "start_s": unit["start_s"],
                "end_s": unit["end_s"],
                "speaker_label": unit.get("speaker_label"),
            },
            gladia_text=unit.get("gladia_text"),
            whisper_text=unit.get("whisper_text"),
            sentiment_hint=unit.get("sentiment_hint"),
            emotion_hint=unit.get("emotion_hint"),
            gladia_summary=gladia_summary,
        )
        try:
            r = llm.consolidate(system_prompt, user_msg)
            r["_chunk_size"] = 1
            results.append((unit, r, classify_text_source(unit)))
        except Exception as e:
            print(f"  ❌ single-seg failed unit {unit['file_id']}@{unit['start_s']:.1f}: {e}")
            results.append((unit, {"_error": str(e), "_chunk_size": 1}, classify_text_source(unit)))
        return results

    # Cas multi-seg (chunk ≥ 2)
    user_msg = build_user_message_multi(file_meta, llm_units, gladia_summary)
    multi_resp = llm.consolidate_multi(system_prompt, user_msg, expected_n=len(llm_units))

    if "_error" in multi_resp:
        # Fallback en single-segment
        if args.verbose:
            print(f"  ⚠️ Chunk multi-seg failed ({multi_resp['_error']}), fallback single-seg")
        for unit in llm_units:
            user_msg_single = build_user_message(
                file_meta=file_meta,
                segment_meta={
                    "start_s": unit["start_s"],
                    "end_s": unit["end_s"],
                    "speaker_label": unit.get("speaker_label"),
                },
                gladia_text=unit.get("gladia_text"),
                whisper_text=unit.get("whisper_text"),
                sentiment_hint=unit.get("sentiment_hint"),
                emotion_hint=unit.get("emotion_hint"),
                gladia_summary=gladia_summary,
            )
            try:
                r = llm.consolidate(system_prompt, user_msg_single)
                r["_chunk_size"] = 1
                r["_fallback_single"] = True
                r["_orig_chunk_error"] = multi_resp.get("_error")
                results.append((unit, r, classify_text_source(unit)))
                if args.rate_sleep > 0:
                    time.sleep(args.rate_sleep)
            except Exception as e:
                print(f"  ❌ fallback single-seg failed: {e}")
                results.append((unit, {"_error": str(e), "_chunk_size": 1, "_fallback_single": True}, classify_text_source(unit)))
        return results

    # Multi-seg réussi : mapper chaque entrée par idx
    segments = multi_resp.get("segments", [])
    seg_by_idx = {s.get("idx"): s for s in segments}
    usage = multi_resp.get("_usage")

    for idx, unit in enumerate(llm_units):
        s = seg_by_idx.get(idx, {})
        s["_chunk_size"] = len(llm_units)
        if usage and idx == 0:
            # On attache l'usage à la 1ère unit pour stats
            s["_usage"] = usage
        results.append((unit, s, classify_text_source(unit)))

    return results


def main():
    args = parse_args()
    commit = args.commit and not args.print_only

    if not os.environ.get("GOOGLE_API_KEY") and not os.environ.get("GEMINI_API_KEY"):
        print("❌ GOOGLE_API_KEY non défini.")
        return 1

    with get_db(host=args.host) as conn:
        file_meta_cache = FileMetaCache(conn)

        print("[batch] Construction system prompt...")
        system_prompt = build_system_prompt(conn)
        print(f"[batch] System prompt = {len(system_prompt)} chars (~{len(system_prompt)//4} tokens)")
        print(f"[batch] Modèle : {args.model}")
        print(f"[batch] Chunk size : {args.chunk_size} segments/appel")
        print(f"[batch] Rate sleep : {args.rate_sleep}s entre appels")
        print(f"[batch] Mode : {'COMMIT BDD' if commit else 'DRY-RUN'}")

        target_files = select_target_files(conn, args)
        print(f"[batch] Fichiers cibles (unités manquantes) : {len(target_files)}")

        llm = LLMClientGemini(model=args.model)

        t0 = time.time()
        n_files_done = 0
        n_units_inserted = 0
        n_units_skipped_conflict = 0
        n_chunks_total = 0
        n_chunks_fallback = 0
        n_errors = 0
        rating_dist = {0: 0, 1: 0, 2: 0, 3: 0, 4: 0, 5: 0, "null": 0}
        total_in_tokens = 0
        total_out_tokens = 0

        for fi, fid in enumerate(target_files, 1):
            units = build_consolidation_units(conn, fid)
            if not units:
                continue

            # Correctif idempotence : ne rejoue que les unités absentes de
            # consolidated_segment pour ce fichier (reprise à l'unité, pas
            # au fichier entier).
            already_done = fetch_already_consolidated_keys(conn, fid)
            units = [u for u in units if (u["start_s"], u["end_s"]) not in already_done]
            if not units:
                continue

            file_meta = file_meta_cache.get(fid)
            gladia_summary = fetch_gladia_summary(conn, fid)

            chunks = chunk_units(units, args.chunk_size)
            if args.verbose:
                print(f"  [file {fi}/{len(target_files)}] file_id={fid} : "
                      f"{len(units)} units manquantes → {len(chunks)} chunks")

            for ci, chunk in enumerate(chunks, 1):
                n_chunks_total += 1
                try:
                    results = process_chunk(llm, system_prompt, file_meta,
                                             gladia_summary, chunk, args)
                    # Détection fallback
                    if any(r.get("_fallback_single") for _, r, _ in results if r):
                        n_chunks_fallback += 1

                    for unit, r, ts in results:
                        rating = (r or {}).get("narrative_rating")
                        if rating is None:
                            rating_dist["null"] += 1
                        else:
                            try:
                                rating_dist[int(rating)] = rating_dist.get(int(rating), 0) + 1
                            except (TypeError, ValueError):
                                rating_dist["null"] += 1

                        if r and "_usage" in r:
                            u = r["_usage"]
                            total_in_tokens += u.get("input_tokens") or 0
                            total_out_tokens += u.get("output_tokens") or 0

                        if commit:
                            inserted = insert_consolidated(conn, unit, r, ts, args.model)
                            if inserted:
                                n_units_inserted += 1
                            else:
                                n_units_skipped_conflict += 1

                    if args.rate_sleep > 0 and ci < len(chunks):
                        time.sleep(args.rate_sleep)

                except Exception as e:
                    n_errors += 1
                    print(f"  ❌ Erreur chunk file={fid} chunk={ci}/{len(chunks)}: {e}")

            if commit:
                conn.commit()
            n_files_done += 1

            if fi % 20 == 0 or args.verbose:
                elapsed = time.time() - t0
                print(f"  [progress] {fi}/{len(target_files)} files, "
                      f"{n_chunks_total} chunks, {n_units_inserted} units inserted "
                      f"({n_units_skipped_conflict} conflits ignorés), "
                      f"{n_chunks_fallback} fallback, {n_errors} errors, "
                      f"elapsed {elapsed/60:.1f} min")

        if commit:
            conn.commit()

        elapsed = time.time() - t0
        print()
        print("=== BATCH TERMINÉ ===")
        print(f"Durée            : {elapsed:.1f}s ({elapsed/60:.1f} min, {elapsed/3600:.2f}h)")
        print(f"Fichiers traités : {n_files_done}/{len(target_files)}")
        print(f"Chunks total     : {n_chunks_total}")
        print(f"  fallback single: {n_chunks_fallback}")
        print(f"Units insérées   : {n_units_inserted}")
        print(f"Units déjà présentes (ON CONFLICT ignoré) : {n_units_skipped_conflict}")
        print(f"Erreurs          : {n_errors}")
        print()
        print("Distribution narrative_rating :")
        for k in [0, 1, 2, 3, 4, 5, "null"]:
            v = rating_dist.get(k, 0)
            pct = (v / max(1, n_units_inserted)) * 100
            print(f"  {k}★  : {v:>6} ({pct:.2f}%)")
        print()
        print(f"Tokens input  : {total_in_tokens}")
        print(f"Tokens output : {total_out_tokens}")
        cost_in = total_in_tokens / 1e6 * 0.075
        cost_out = total_out_tokens / 1e6 * 0.30
        print(f"Coût estimé   : ${cost_in + cost_out:.4f} (free tier = $0)")

    return 0


if __name__ == "__main__":
    sys.exit(main())
