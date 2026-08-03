"""Consultation des transcriptions — porté depuis l'ancien routes/api.py (monolithe
EditMind_v0), sous-ensemble en lecture seule de la famille /transcriber/* :
/transcriber/summary, /transcriber/detail/{file_id}, /transcriber/usage.

Périmètre volontairement restreint (Jalon 1→2) :
- consolidated_segment / comparison_flag (schéma transcription.*) n'ont aujourd'hui
  AUCUN endpoint consommateur dans l'ancien monolithe (grep exhaustif de
  routes/api.py) — rien à porter ici pour ces deux tables, cf.
  audit_archive/2_AUDIT.md §A.
- /transcriber/progress, /transcriber/start, /transcriber/cancel et
  /transcriber/params (get+post) pilotent le déclenchement du pipeline Gladia
  (module `transcriber` de l'ancien projet, asynchrone, écrit dans files.*) —
  ils ne sont PAS portés ici : ce sont des endpoints de contrôle de pipeline,
  pas de consultation, et leur dépendance (le module `transcriber`) n'existe
  pas encore côté EditMind. À traiter avec le reste du pipeline fichiers
  (indexer/analyzer/extractor/transcriber forment une même famille dans
  l'ancien projet), hors périmètre de ce fichier.
"""

import json
import os

from fastapi import APIRouter

from core import config, db

router = APIRouter(prefix="/api", tags=["transcription"])


@router.get("/transcriber/summary")
def transcriber_summary(
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    file_ids: str | None = None,
):
    """Résumé des fichiers à transcrire (compte, durée, coût estimé) pour un filtre donné."""
    where = ["status_extract = 'done'", "extract_path IS NOT NULL"]
    params = []

    if file_ids:
        ids = [int(i) for i in file_ids.split(",") if i.strip().isdigit()]
        if ids:
            placeholders = ",".join("?" * len(ids))
            where.append(f"id IN ({placeholders})")
            params.extend(ids)
    else:
        if shoot_date:
            where.append("shoot_date = ?")
            params.append(shoot_date)
        if operator:
            where.append("operator = ?")
            params.append(operator)
        if camera:
            where.append("camera = ?")
            params.append(camera)

    where_clause = " AND ".join(where)

    with db.get_db() as conn:
        row = conn.execute(f"""
            SELECT COUNT(*) as count,
                   COALESCE(SUM(duration_s), 0) as duration,
                   SUM(CASE WHEN status_transcribe = 'done' THEN 1 ELSE 0 END) as already_done,
                   SUM(CASE WHEN status_transcribe = 'pending' THEN 1 ELSE 0 END) as pending,
                   SUM(CASE WHEN status_transcribe = 'error' THEN 1 ELSE 0 END) as errors
            FROM files WHERE {where_clause}
        """, params).fetchone()

    result = dict(row)
    # Estimation coût sur la durée (Gladia async : 0.000156 €/s)
    result["estimated_cost_eur"] = round(result["duration"] * 0.000156, 2)
    return result


@router.get("/transcriber/detail/{file_id}")
def transcriber_detail(file_id: int):
    """Détail de transcription d'un fichier (utterances, résumé, métadonnées Gladia)."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT filename, rel_path, extract_path, operator, camera, shoot_date, duration_s,
                   transcript_path, subtitle_path, transcript_preview,
                   transcript_language, transcript_duration_s,
                   status_transcribe, transcript_error
            FROM files WHERE id = ?
        """, (file_id,)).fetchone()

    if not row:
        return {"error": "File not found"}

    result = dict(row)

    # URL audio pour la lecture
    if row["extract_path"]:
        # extract_path = "EXTRACT/2026-02-02/.../file.flac"
        # mount = /audio -> EXTRACT/, donc on retire le préfixe
        ep = row["extract_path"]
        if ep.startswith("EXTRACT/"):
            result["audio_url"] = "/audio/" + ep[len("EXTRACT/"):]

    # Charge le JSON de transcription complet si disponible
    if row["transcript_path"]:
        cfg = config.load()
        lrt_root = cfg["paths"]["lrt_root"]
        json_path = f"{lrt_root}/{row['transcript_path']}"

        if os.path.exists(json_path):
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)

            transcription = data.get("result", {}).get("transcription", {})
            result["full_transcript"] = transcription.get("full_transcript", "")
            result["utterances"] = transcription.get("utterances", [])

            # Résumé — Gladia le place au niveau result, pas dans transcription
            summarization = data.get("result", {}).get("summarization")
            if summarization and summarization.get("success") and not summarization.get("is_empty"):
                result["summary"] = summarization.get("results", "")

            # Diarisation
            diarization = data.get("result", {}).get("diarization")
            if diarization and diarization.get("success"):
                result["diarization"] = diarization.get("results", [])

            # Analyse de sentiment
            sentiment = data.get("result", {}).get("sentiment_analysis")
            if sentiment and sentiment.get("success"):
                result["sentiment_analysis"] = sentiment.get("results", [])

            # Confiance de langue
            languages = transcription.get("languages", [])
            if languages and isinstance(languages[0], dict):
                result["language_confidence"] = languages[0].get("confidence")
            elif languages and isinstance(languages[0], str):
                # Gladia renvoie parfois juste des codes langue
                result["language_confidence"] = None

            # Nombre de speakers
            speakers = set()
            for u in result["utterances"]:
                if u.get("speaker") is not None:
                    speakers.add(u["speaker"])
            result["speaker_count"] = len(speakers)

            # Résumé sentiment global (calculé depuis sentiment_analysis)
            sa = result.get("sentiment_analysis", [])
            if sa:
                pos = sum(1 for s in sa if s.get("sentiment") == "positive")
                neg = sum(1 for s in sa if s.get("sentiment") == "negative")
                neu = sum(1 for s in sa if s.get("sentiment") == "neutral")
                total_s = pos + neg + neu
                if total_s > 0:
                    result["sentiment_global"] = {
                        "positive": pos,
                        "negative": neg,
                        "neutral": neu,
                        "total": total_s,
                        "score": round((pos - neg) / total_s, 2),
                    }

    return result


@router.get("/transcriber/usage")
def transcriber_usage():
    """Usage Gladia total (heures et coût facturés). Ne compte que les transcriptions réussies."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT COALESCE(SUM(transcript_duration_s), 0) as total_billed_s,
                   COUNT(*) as total_files
            FROM files
            WHERE status_transcribe = 'done'
              AND transcript_duration_s IS NOT NULL
        """).fetchone()

    total_s = row["total_billed_s"]
    total_h = total_s / 3600
    # Tarif Gladia async : 0.000156 €/s = 0.5616 €/h
    cost_eur = total_s * 0.000156

    return {
        "total_billed_s": total_s,
        "total_billed_h": round(total_h, 2),
        "total_files": row["total_files"],
        "cost_eur": round(cost_eur, 2),
        "rate_per_second_eur": 0.000156,
    }
