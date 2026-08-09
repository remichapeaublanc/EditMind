"""Domaine fichiers/média — porté depuis le monolithe source `app/routes/api.py`
(6285 lignes, EditMind_v0_2026-08-01) : familles stats, files, indexer,
analyzer/analyze, extractor/extract, transcriber/transcribe (gestion des jobs
Gladia), export, corpus, vignettes/preview vidéo/proxy.

Portage chirurgical : mêmes chemins, mêmes réponses, seuls les imports sont
adaptés (`import config`/`import db` → `from core import config, db`).

Endpoints explicitement HORS PÉRIMÈTRE (autres lots, non portés ici) :
  /api/voice/*, /api/clusters/*, /api/cluster-groups/*, /api/persons/*,
  /api/voice-id/*, /api/selfies/*, /api/gps/*, /api/trophy/*,
  /api/transcriptions/search (recherche).

Décisions de classement (voir rapport de portage) :
  - `/validate/count` et `/claims/{id}/validate` sont inclus ici (et non dans
    le lot Claims/GPS) car ce sont les seuls consommateurs de
    `/files/{id}/claims` : l'onglet "Claims" du panneau de détail fichier
    serait cassé (lecture sans action) sans eux. Vérifié via
    static/js/components.js (renderClaimsTab → validateClaim) dans la source.
  - `/proxy/segment` et `/proxy/file/{id}` sont inclus car construits sur
    `proxy_utils.py` (propriété de ce lot) et relèvent explicitement de la
    famille "endpoints vignettes/preview vidéo/proxy" du mandat, même si
    `/proxy/segment` prend un paramètre `speaker_label` (compilation de
    segments pour la validation vocale) — l'infrastructure ffmpeg/proxy est
    fichiers/média, pas voix.

Endpoints NON portés car morts (aucune référence dans templates/static de la
source, vérifié par grep exhaustif) :
  - `GET /validate/claims`, `GET /validate/summary`, `POST /claims` (création
    manuelle de claim) — zéro appel fetch() dans tout app/templates et
    app/static/js de la source.

Endpoints NON portés car hors domaine malgré le préfixe suggestif :
  - `GET /validate/queue` — malgré le préfixe "/validate", opère uniquement
    sur `speaker_clusters`/`speaker_cluster_members`/`persons.voice_centroid`
    (confirmé : seul appelant est templates/validate.html, page de validation
    des clusters vocaux). Domaine voix, pas fichiers.
  - `GET/POST/GET /claude/*` — assistant Claude Code NAS/tmux (RESULTS.md,
    LOCK.md), fonctionnalité méta-projet obsolète (cf. session 18 du CLAUDE.md
    source), sans rapport avec le domaine média.

Couture (recollage post-portage par domaines) — ajoutés en fin de fichier :
  - `GET /dashboard` — agrège files + persons + speaker_clusters + gps_tracks
    (home.html) ; cross-domaine, placé ici par défaut (files.py est le seul
    des 3 routers dont le domaine — files — figure dans l'agrégat). Toutes
    les tables lues (files, persons, speaker_clusters, gps_tracks) existent
    dans migrations/001_baseline.sql.
  - `GET /timing/days`, `GET /timing/day/{day_label}` — timeline Premiere
    (premiere_sequences + file_timing_resolved), rattachée au domaine
    fichiers/média. Tables vérifiées présentes dans
    migrations/001_baseline.sql.
"""

import asyncio
import json
import logging
import subprocess
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Query

from core import config
from core import db
from modules import analyzer, exporter, extractor, indexer, transcriber

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["files"])


# --- Stats ---

@router.get("/stats")
def get_stats():
    """Global statistics for the dashboard."""
    with db.get_db() as conn:
        total = conn.execute("SELECT COUNT(*) as c FROM files").fetchone()["c"]
        indexed = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_index='done'").fetchone()["c"]
        analyzed = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_analyze='done'").fetchone()["c"]
        extracted = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_extract='done'").fetchone()["c"]
        transcribed = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_transcribe='done'").fetchone()["c"]
        errors = conn.execute("SELECT COUNT(*) as c FROM files WHERE status_index='error'").fetchone()["c"]

        total_size = conn.execute("SELECT COALESCE(SUM(file_size_bytes), 0) as s FROM files").fetchone()["s"]
        total_duration = conn.execute("SELECT COALESCE(SUM(duration_s), 0) as d FROM files WHERE duration_s IS NOT NULL").fetchone()["d"]

        # Breakdown by operator
        operators = conn.execute("""
            SELECT operator, COUNT(*) as count,
                   COALESCE(SUM(duration_s), 0) as duration,
                   COALESCE(SUM(file_size_bytes), 0) as size
            FROM files WHERE operator IS NOT NULL
            GROUP BY operator ORDER BY operator
        """).fetchall()

        # Breakdown by date
        dates = conn.execute("""
            SELECT shoot_date, COUNT(*) as count,
                   COALESCE(SUM(duration_s), 0) as duration
            FROM files WHERE shoot_date IS NOT NULL
              AND shoot_date ~ '^[0-9]{4}-'
            GROUP BY shoot_date ORDER BY shoot_date
        """).fetchall()

    return {
        "total": total,
        "indexed": indexed,
        "analyzed": analyzed,
        "extracted": extracted,
        "transcribed": transcribed,
        "errors": errors,
        "total_size_bytes": total_size,
        "total_duration_s": total_duration,
        "operators": [dict(row) for row in operators],
        "dates": [dict(row) for row in dates],
    }


# GET /stats/claims — porté par persons.py (domaine claims)


# --- Files ---

@router.get("/files")
def get_files(
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    status: str | None = None,
    priority: int | None = None,
    search: str | None = None,
    sort: str = "rel_path",
    order: str = "asc",
    limit: int = Query(default=100, le=10000),
    offset: int = 0,
):
    """List files with filters and search."""
    allowed_sorts = {"rel_path", "filename", "shoot_date", "operator", "camera",
                     "duration_s", "file_size_bytes", "audio_priority", "created_at",
                     "status_index", "status_analyze", "status_extract", "status_transcribe",
                     "audio_rms_db", "audio_has_speech", "transcript_language"}
    if sort not in allowed_sorts:
        sort = "rel_path"
    if order not in ("asc", "desc"):
        order = "asc"

    where = []
    params = []

    if search and search.strip():
        # Search in filename, rel_path, operator, camera, card_name
        term = f"%{search.strip()}%"
        where.append("(filename ILIKE ? OR rel_path ILIKE ? OR operator ILIKE ? OR camera ILIKE ? OR card_name ILIKE ?)")
        params.extend([term, term, term, term, term])
    if shoot_date:
        where.append("shoot_date = ?")
        params.append(shoot_date)
    if operator:
        where.append("operator = ?")
        params.append(operator)
    if camera:
        where.append("camera = ?")
        params.append(camera)
    if priority is not None and priority in (1, 2, 3, 4, 5):
        where.append("audio_priority = ?")
        params.append(priority)
    if status:
        # status can be comma-separated: "extract_done,transcribe_pending"
        for status_item in status.split(","):
            status_item = status_item.strip()
            parts = status_item.split("_", 1)
            if len(parts) == 2:
                col = f"status_{parts[0]}"
                if col in ("status_index", "status_analyze", "status_extract", "status_transcribe"):
                    where.append(f"{col} = ?")
                    params.append(parts[1])

    where_clause = " AND ".join(where) if where else "1=1"

    with db.get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) as c FROM files WHERE {where_clause}", params
        ).fetchone()["c"]

        rows = conn.execute(
            f"""SELECT id, rel_path, filename, extension, source_dir,
                       shoot_date, operator, card_name, camera,
                       duration_s, file_size_bytes, video_resolution, video_fps,
                       audio_channels, has_ltc,
                       thumbnail_path,
                       status_index, status_analyze, status_extract, status_transcribe,
                       audio_rms_db, audio_priority, audio_has_speech,
                       user_priority, tags, transcript_preview,
                       extract_path, transcript_language
                FROM files
                WHERE {where_clause}
                ORDER BY {sort} {order}
                LIMIT ? OFFSET ?""",
            params + [limit, offset]
        ).fetchall()

    return {
        "total": total,
        "files": [dict(row) for row in rows],
    }


# --- Indexer ---

@router.get("/indexer/progress")
def indexer_progress():
    """Get indexer progress for polling."""
    return indexer.get_progress()


@router.post("/indexer/start")
async def start_indexer():
    """Start the indexer scan."""
    progress = indexer.get_progress()
    if progress["running"]:
        return {"status": "already_running"}

    asyncio.create_task(indexer.scan())
    return {"status": "started"}


@router.get("/filters")
def get_filters():
    """Get available filter values."""
    with db.get_db() as conn:
        operators = [r["operator"] for r in conn.execute(
            "SELECT DISTINCT operator FROM files WHERE operator IS NOT NULL ORDER BY operator"
        ).fetchall()]

        dates = [r["shoot_date"] for r in conn.execute(
            "SELECT DISTINCT shoot_date FROM files WHERE shoot_date IS NOT NULL AND shoot_date ~ '^[0-9]' ORDER BY shoot_date"
        ).fetchall()]

        cameras = [r["camera"] for r in conn.execute(
            "SELECT DISTINCT camera FROM files WHERE camera IS NOT NULL ORDER BY camera"
        ).fetchall()]

        languages = [r["transcript_language"] for r in conn.execute(
            "SELECT DISTINCT transcript_language FROM files WHERE transcript_language IS NOT NULL ORDER BY transcript_language"
        ).fetchall()]

        max_speakers = conn.execute(
            "SELECT MAX(speaker_count) as m FROM files WHERE speaker_count IS NOT NULL"
        ).fetchone()["m"] or 0

    return {"operators": operators, "dates": dates, "cameras": cameras,
            "languages": languages, "max_speakers": max_speakers}


# --- Analyzer ---

@router.get("/analyzer/progress")
def analyzer_progress():
    """Get analyzer progress for polling."""
    return analyzer.get_progress()


@router.post("/analyzer/start")
async def start_analyzer(file_ids: list[int] | None = Body(default=None)):
    """Start analysis on selected files, or all pending if no IDs given."""
    progress = analyzer.get_progress()
    if progress["running"]:
        return {"status": "already_running"}

    asyncio.create_task(analyzer.run(file_ids))
    return {"status": "started"}


@router.post("/analyzer/re-analyze")
async def re_analyze(file_ids: list[int] | None = Body(default=None)):
    """Reset analysis status and re-analyze selected files (or all done)."""
    progress = analyzer.get_progress()
    if progress["running"]:
        return {"status": "already_running"}

    with db.get_db() as conn:
        if file_ids:
            placeholders = ",".join("?" * len(file_ids))
            conn.execute(f"""
                UPDATE files SET status_analyze = 'pending',
                    audio_rms_db = NULL, audio_priority = NULL,
                    audio_has_speech = NULL, has_ltc = 0
                WHERE id IN ({placeholders})
            """, file_ids)
            count = len(file_ids)
        else:
            cursor = conn.execute("""
                UPDATE files SET status_analyze = 'pending',
                    audio_rms_db = NULL, audio_priority = NULL,
                    audio_has_speech = NULL, has_ltc = 0
                WHERE status_analyze IN ('done', 'error') AND audio_channels > 0
            """)
            count = cursor.rowcount

    asyncio.create_task(analyzer.run(file_ids))
    return {"status": "started", "reset_count": count}


@router.get("/analyzer/summary")
def analyzer_summary(
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
):
    """Get analysis summary stats."""
    where = ["status_index = 'done'"]
    params = []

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
            SELECT COUNT(*) as total,
                   SUM(CASE WHEN status_analyze = 'done' THEN 1 ELSE 0 END) as analyzed,
                   SUM(CASE WHEN status_analyze = 'pending' THEN 1 ELSE 0 END) as pending,
                   SUM(CASE WHEN status_analyze = 'error' THEN 1 ELSE 0 END) as errors
            FROM files WHERE {where_clause}
        """, params).fetchone()

        # Priority breakdown (only analyzed files)
        priorities = conn.execute(f"""
            SELECT audio_priority, COUNT(*) as count,
                   SUM(CASE WHEN audio_has_speech = 1 THEN 1 ELSE 0 END) as with_speech,
                   COALESCE(SUM(duration_s), 0) as duration
            FROM files
            WHERE status_analyze = 'done'
              {"AND " + " AND ".join(where[1:]) if len(where) > 1 else ""}
            GROUP BY audio_priority ORDER BY audio_priority
        """, params[0:] if len(where) > 1 else []).fetchall()

    return {
        **dict(row),
        "priorities": [dict(p) for p in priorities],
    }


# --- Extractor ---

@router.get("/extractor/progress")
def extractor_progress():
    """Get extractor progress for polling."""
    return extractor.get_progress()


@router.post("/extractor/start")
async def start_extractor(file_ids: list[int] | None = Body(default=None)):
    """Start extraction on selected files, or all pending if no IDs given."""
    progress = extractor.get_progress()
    if progress["running"]:
        return {"status": "already_running"}

    asyncio.create_task(extractor.run(file_ids))
    return {"status": "started"}


@router.post("/extractor/re-extract")
async def re_extract(file_ids: list[int] | None = Body(default=None)):
    """Reset extraction status and re-extract selected files (or all done)."""
    progress = extractor.get_progress()
    if progress["running"]:
        return {"status": "already_running"}

    with db.get_db() as conn:
        if file_ids:
            placeholders = ",".join("?" * len(file_ids))
            conn.execute(f"""
                UPDATE files SET status_extract = 'pending',
                    extract_path = NULL, extract_size_bytes = NULL,
                    extract_best_channel = NULL, extract_channel_scores = NULL
                WHERE id IN ({placeholders})
            """, file_ids)
            count = len(file_ids)
        else:
            cursor = conn.execute("""
                UPDATE files SET status_extract = 'pending',
                    extract_path = NULL, extract_size_bytes = NULL,
                    extract_best_channel = NULL, extract_channel_scores = NULL
                WHERE status_extract IN ('done', 'error') AND audio_channels > 0
            """)
            count = cursor.rowcount

    asyncio.create_task(extractor.run(file_ids))
    return {"status": "started", "reset_count": count}


@router.get("/extractor/summary")
def extractor_summary(
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    file_ids: str | None = None,
):
    """Get summary of files to extract (count, duration, size) for confirmation."""
    where = ["status_index = 'done'", "audio_channels > 0"]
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
                   COALESCE(SUM(file_size_bytes), 0) as size,
                   SUM(CASE WHEN status_extract = 'done' THEN 1 ELSE 0 END) as already_done,
                   SUM(CASE WHEN status_extract = 'pending' THEN 1 ELSE 0 END) as pending,
                   SUM(CASE WHEN status_extract = 'error' THEN 1 ELSE 0 END) as errors
            FROM files WHERE {where_clause}
        """, params).fetchone()

    return dict(row)


# --- Transcriber ---

@router.get("/transcriber/progress")
def transcriber_progress():
    """Get transcriber progress for polling."""
    return transcriber.get_progress()


@router.post("/transcriber/start")
async def start_transcriber(file_ids: list[int] | None = Body(default=None)):
    """Start transcription on selected files, or all pending if no IDs given."""
    progress = transcriber.get_progress()
    if progress["running"]:
        return {"status": "already_running"}

    asyncio.create_task(transcriber.run(file_ids))
    return {"status": "started"}


@router.post("/transcriber/cancel")
def cancel_transcriber():
    """Cancel active transcription after current file finishes."""
    progress = transcriber.get_progress()
    if not progress["running"]:
        return {"status": "not_running"}
    transcriber.request_cancel()
    return {"status": "cancel_requested"}


# GET /transcriber/summary — porté par transcription.py
# GET /transcriber/detail/{file_id} — porté par transcription.py
# GET /transcriber/usage — porté par transcription.py

@router.get("/transcriber/params")
def get_transcriber_params():
    """Get current Gladia transcription parameters from config."""
    cfg = config.reload()
    gladia = cfg.get("gladia", {})
    return {
        "params": gladia.get("params", {}),
        "gladia": {
            "delay_between_s": gladia.get("delay_between_s", 5),
            "max_concurrent": gladia.get("max_concurrent", 3),
        },
    }


@router.post("/transcriber/params")
def set_transcriber_params(body: dict = Body(...)):
    """Update Gladia transcription parameters in config."""
    cfg = config.load()

    if "params" in body:
        cfg.setdefault("gladia", {})["params"] = body["params"]
    if "delay_between_s" in body:
        cfg.setdefault("gladia", {})["delay_between_s"] = body["delay_between_s"]

    config.save(cfg)
    return {"status": "ok"}


# --- Single file detail ---

@router.get("/files/{file_id}")
def get_file_detail(file_id: int):
    """Get a single file by ID."""
    with db.get_db() as conn:
        row = conn.execute("SELECT * FROM files WHERE id = ?", (file_id,)).fetchone()
    if not row:
        return {"error": "File not found"}
    return dict(row)


# --- Claims (scopées au panneau de détail fichier — voir docstring du module) ---

@router.get("/files/{file_id}/claims")
def get_file_claims(file_id: int):
    """Get all claims for a file, grouped by claim_type."""
    with db.get_db() as conn:
        claims = conn.execute("""
            SELECT id, claim_type, value_text, value_int, value_float, value_json,
                   confidence, aggregated_confidence, source_type, source_model,
                   status, notes, created_at
            FROM claims
            WHERE entity_type = 'file' AND entity_id = ?
              AND status != 'superseded'
            ORDER BY claim_type, confidence DESC
        """, (file_id,)).fetchall()

    grouped = {}
    for c in claims:
        ct = c["claim_type"]
        if ct not in grouped:
            grouped[ct] = []
        grouped[ct].append(dict(c))

    return {"file_id": file_id, "groups": grouped, "total": len(claims)}


# POST /claims/{claim_id}/validate — porté par persons.py (domaine claims)


# --- Exporter ---

@router.get("/export/formats")
def export_formats():
    """List available export formats."""
    return {"formats": exporter.FORMATS}


@router.get("/export/summary")
def export_summary_endpoint(
    file_ids: str | None = None,
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    priority: int | None = None,
    search: str | None = None,
    language: str | None = None,
    min_speakers: int | None = None,
):
    """Get summary of files that would be exported."""
    ids = None
    if file_ids:
        ids = [int(i) for i in file_ids.split(",") if i.strip().isdigit()]
    return exporter.export_summary(
        file_ids=ids, shoot_date=shoot_date, operator=operator,
        camera=camera, priority=priority, search=search,
        language=language, min_speakers=min_speakers,
    )


@router.get("/export/preview")
def export_preview(
    fmt: str = Query(default="md_summary"),
    mode: str = Query(default="single"),
    file_ids: str | None = None,
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    priority: int | None = None,
    search: str | None = None,
    language: str | None = None,
    min_speakers: int | None = None,
    max_chars: int = Query(default=10000, le=100000),
):
    """Preview the export (truncated). Returns text content + token estimate."""
    ids = None
    if file_ids:
        ids = [int(i) for i in file_ids.split(",") if i.strip().isdigit()]

    result = exporter.generate(
        fmt, file_ids=ids, mode=mode, shoot_date=shoot_date, operator=operator,
        camera=camera, priority=priority, search=search,
        language=language, min_speakers=min_speakers,
    )

    if "error" in result:
        return result

    content = result["content"]
    if isinstance(content, bytes):
        return {
            "preview": "(fichier binaire — téléchargement direct)",
            "truncated": False,
            "tokens": 0,
            "file_count": result["file_count"],
            "filename": result["filename"],
        }

    truncated = len(content) > max_chars
    return {
        "preview": content[:max_chars],
        "truncated": truncated,
        "total_chars": len(content),
        "tokens": result["tokens"],
        "file_count": result["file_count"],
        "filename": result["filename"],
    }


@router.get("/export/project-context")
def export_project_context(download: str = Query(None)):
    """Get PROJECT_CONTEXT.md — as download (default) or raw JSON for editor."""
    from fastapi.responses import Response

    content = exporter.get_project_context()
    if not content:
        return {"error": "PROJECT_CONTEXT.md non trouvé."}

    if download == "0":
        # Return raw content for the editor popup
        return {"content": content}

    return Response(
        content=content.encode("utf-8"),
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="PROJECT_CONTEXT.md"'},
    )


@router.put("/export/project-context")
def save_project_context(body: dict = Body(...)):
    """Save updated PROJECT_CONTEXT.md content."""
    content = body.get("content", "")
    if not content or not content.strip():
        return {"error": "Contenu vide."}
    try:
        path = exporter.save_project_context(content)
        return {"ok": True, "path": path, "chars": len(content)}
    except OSError as e:
        return {"error": str(e)}


# GET /validate/count — déplacé vers persons.py (domaine claims/validation)


# --- Corpus ────────────────────────────────────────────────

@router.get("/corpus/filter-options")
def corpus_filter_options():
    """Get available persons and rush_types from claims."""
    with db.get_db() as conn:
        persons = conn.execute("""
            SELECT DISTINCT value_text FROM claims
            WHERE claim_type = 'person_present'
            AND status != 'rejected' AND value_text IS NOT NULL
            ORDER BY value_text
        """).fetchall()
        rush_types = conn.execute("""
            SELECT DISTINCT value_text FROM claims
            WHERE claim_type = 'rush_type'
            AND status != 'rejected' AND value_text IS NOT NULL
            ORDER BY value_text
        """).fetchall()
    return {
        "persons": [r["value_text"] for r in persons],
        "rush_types": [r["value_text"] for r in rush_types],
    }


@router.get("/corpus")
def get_corpus(
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    priority: int | None = None,
    search: str | None = None,
    person: str | None = None,
    rush_type: str | None = None,
    min_score: int | None = None,
    min_confidence: float | None = None,
    human_validated: bool = False,
    sort: str = "shoot_date",
    order: str = "asc",
    limit: int = Query(default=50, le=10000),
    offset: int = 0,
):
    """List files with aggregated claims data for the Corpus view."""
    allowed_sorts = {"filename", "shoot_date", "operator", "camera", "duration_s",
                     "audio_priority", "status_transcribe"}
    if sort not in allowed_sorts:
        sort = "shoot_date"
    if order not in ("asc", "desc"):
        order = "asc"

    where = []
    params = []
    joins = []

    if search and search.strip():
        term = f"%{search.strip()}%"
        where.append("(f.filename ILIKE ? OR f.rel_path ILIKE ? OR f.operator ILIKE ?)")
        params.extend([term, term, term])
    if shoot_date:
        where.append("f.shoot_date = ?")
        params.append(shoot_date)
    if operator:
        where.append("f.operator = ?")
        params.append(operator)
    if camera:
        where.append("f.camera = ?")
        params.append(camera)
    if priority is not None and priority in (1, 2, 3, 4, 5):
        where.append("f.audio_priority = ?")
        params.append(priority)
    if person:
        where.append("""f.id IN (
            SELECT DISTINCT s.file_id FROM speakers s
            JOIN speaker_cluster_members scm ON scm.speaker_id = s.id
            JOIN speaker_clusters sc ON sc.id = scm.cluster_id
            JOIN persons p ON p.id = sc.person_id
            WHERE p.name ILIKE ?
        )""")
        params.append(f"%{person}%")
    if rush_type:
        joins.append("""
            JOIN claims cr ON cr.entity_type='file' AND cr.entity_id=f.id
            AND cr.claim_type='rush_type' AND cr.value_text = ?
            AND cr.status != 'rejected'
        """)
        params.append(rush_type)
    if min_score is not None and min_score > 0:
        joins.append("""
            JOIN claims cs ON cs.entity_type='file' AND cs.entity_id=f.id
            AND cs.claim_type='narrative_score' AND cs.value_int >= ?
            AND cs.status != 'rejected'
        """)
        params.append(min_score)
    if min_confidence is not None and min_confidence > 0:
        joins.append("""
            JOIN claims cc ON cc.entity_type='file' AND cc.entity_id=f.id
            AND cc.status != 'rejected' AND cc.confidence >= ?
        """)
        params.append(min_confidence)
    if human_validated:
        joins.append("""
            JOIN claims ch ON ch.entity_type='file' AND ch.entity_id=f.id
            AND ch.status = 'confirmed'
        """)

    join_clause = " ".join(joins)
    where_clause = " AND ".join(where) if where else "1=1"

    with db.get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(DISTINCT f.id) as c FROM files f {join_clause} WHERE {where_clause}",
            params
        ).fetchone()["c"]

        rows = conn.execute(
            f"""SELECT DISTINCT f.id, f.rel_path, f.filename, f.shoot_date, f.operator,
                       f.camera, f.duration_s, f.audio_priority, f.thumbnail_path,
                       f.status_transcribe, f.status_extract, f.status_analyze,
                       f.status_index, f.video_resolution, f.video_fps,
                       f.audio_channels, f.has_ltc, f.file_size_bytes,
                       f.extract_path, f.transcript_language, f.audio_rms_db,
                       f.audio_has_speech, f.transcript_preview
                FROM files f {join_clause}
                WHERE {where_clause}
                ORDER BY f.{sort} {order}
                LIMIT ? OFFSET ?""",
            params + [limit, offset]
        ).fetchall()

        # Fetch claims summary for each file
        file_ids = [r["id"] for r in rows]
        files = []
        for row in rows:
            f = dict(row)
            fid = f["id"]
            # Persons
            persons_rows = conn.execute("""
                SELECT value_text as name,
                       MAX(confidence) as confidence
                FROM claims
                WHERE entity_type='file' AND entity_id=?
                AND claim_type='person_present' AND status != 'rejected'
                GROUP BY value_text ORDER BY confidence DESC
            """, (fid,)).fetchall()
            # Rush type
            rt = conn.execute("""
                SELECT value_text as value, confidence
                FROM claims
                WHERE entity_type='file' AND entity_id=?
                AND claim_type='rush_type' AND status != 'rejected'
                ORDER BY confidence DESC LIMIT 1
            """, (fid,)).fetchone()
            # Narrative score
            ns = conn.execute("""
                SELECT value_int as value, confidence
                FROM claims
                WHERE entity_type='file' AND entity_id=?
                AND claim_type='narrative_score' AND status != 'rejected'
                ORDER BY confidence DESC LIMIT 1
            """, (fid,)).fetchone()
            # Aggregated confidence
            agg = conn.execute("""
                SELECT AVG(confidence) as avg_conf
                FROM claims
                WHERE entity_type='file' AND entity_id=?
                AND status != 'rejected'
            """, (fid,)).fetchone()

            f["claims_summary"] = {
                "persons": [{"name": p["name"], "confidence": p["confidence"]} for p in persons_rows],
                "rush_type": {"value": rt["value"], "confidence": rt["confidence"]} if rt else None,
                "narrative_score": {"value": ns["value"], "confidence": ns["confidence"]} if ns else None,
                "aggregated_confidence": round(agg["avg_conf"], 2) if agg and agg["avg_conf"] else None,
            }
            files.append(f)

    return {"total": total, "files": files}


@router.get("/export/download")
def export_download(
    fmt: str = Query(default="md_full"),
    mode: str = Query(default="single"),
    file_ids: str | None = None,
    shoot_date: str | None = None,
    operator: str | None = None,
    camera: str | None = None,
    priority: int | None = None,
    search: str | None = None,
    language: str | None = None,
    min_speakers: int | None = None,
):
    """Download the full export file."""
    from fastapi.responses import Response

    ids = None
    if file_ids:
        ids = [int(i) for i in file_ids.split(",") if i.strip().isdigit()]

    result = exporter.generate(
        fmt, file_ids=ids, mode=mode, shoot_date=shoot_date, operator=operator,
        camera=camera, priority=priority, search=search,
        language=language, min_speakers=min_speakers,
    )

    if "error" in result:
        return {"error": result["error"]}

    content = result["content"]
    if isinstance(content, bytes):
        media_type = result["mime"]
        return Response(
            content=content,
            media_type=media_type,
            headers={"Content-Disposition": f'attachment; filename="{result["filename"]}"'},
        )

    return Response(
        content=content.encode("utf-8"),
        media_type=result["mime"] + "; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{result["filename"]}"'},
    )


# --- Thumbnails / preview vidéo ---

@router.get("/files/{file_id}/thumbnail")
def file_thumbnail(file_id: int):
    """Generate and serve a thumbnail for a video file."""
    import subprocess
    from fastapi.responses import FileResponse

    with db.get_db() as conn:
        row = conn.execute(
            "SELECT rel_path, thumbnail_path FROM files WHERE id = ?", (file_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Fichier introuvable")

    thumb_rel = row["thumbnail_path"] or f"thumbnails/{file_id}.jpg"
    # /app is read-only; use /data for generated thumbnails
    thumb_path = Path("/data") / thumb_rel

    if not thumb_path.exists():
        thumb_path.parent.mkdir(parents=True, exist_ok=True)
        video_path = Path("/lrt") / row["rel_path"]
        if video_path.exists():
            try:
                subprocess.run([
                    "ffmpeg", "-ss", "5", "-i", str(video_path),
                    "-frames:v", "1", "-q:v", "4", "-vf", "scale=320:-1",
                    "-update", "1", str(thumb_path), "-y"
                ], capture_output=True, timeout=20)
            except Exception:
                pass

    if thumb_path.exists():
        return FileResponse(
            str(thumb_path), media_type="image/jpeg",
            headers={"Cache-Control": "public, max-age=86400"},
        )
    raise HTTPException(status_code=404, detail="Thumbnail unavailable")


@router.get("/files/{file_id}/stream")
def file_stream(file_id: int):
    """Stream a video file for playback."""
    from fastapi.responses import FileResponse

    with db.get_db() as conn:
        row = conn.execute(
            "SELECT rel_path, filename FROM files WHERE id = ?", (file_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Fichier introuvable")

    video_path = Path("/lrt") / row["rel_path"]
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Fichier vidéo non accessible")

    ext = video_path.suffix.lower()
    media_type = {".mov": "video/quicktime", ".mp4": "video/mp4",
                  ".mxf": "video/mxf", ".avi": "video/x-msvideo"}.get(ext, "video/mp4")
    return FileResponse(
        str(video_path), media_type=media_type,
        headers={"Accept-Ranges": "bytes"},
    )


# --- Proxy vidéo (transcodage ffmpeg/VAAPI, via proxy_utils.py) ---

@router.get("/proxy/segment")
def proxy_segment(
    file_id: int = Query(..., description="ID du fichier source"),
    speaker_label: str = Query(..., description="Label du speaker (ex: SPEAKER_01)"),
    context_s: float = Query(-0.1, description="Padding autour des segments en secondes (négatif = trim)"),
):
    """
    Sert une compilation vidéo des segments d'un speaker à la demande.

    Logique :
    1. Valider les paramètres
    2. Récupérer les infos du fichier source
    3. Vérifier que le fichier source existe
    4. Servir le full proxy pré-généré s'il existe (timeline absolue, zéro ffmpeg)
    5. Sinon, récupérer les segments du speaker depuis le .diar.json
    6. Construire un chemin temporaire (cache court terme)
    7. Si le fichier existe déjà, le servir
    8. Sinon, construire la commande ffmpeg, l'exécuter
    9. Servir le résultat
    """
    import hashlib
    from fastapi.responses import FileResponse
    from proxy_utils import (
        get_file_profile,
        get_speaker_segments,
        build_segment_ffmpeg_cmd,
        proxy_path_for,
    )

    # Validation basique des paramètres
    if context_s < -5:
        raise HTTPException(status_code=400, detail="context_s ne peut pas être inférieur à -5")

    # Récupérer le profil du fichier
    try:
        with db.get_db() as conn:
            file_profile = get_file_profile(conn, file_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Fichier non trouvé")

    # Vérifier que le fichier source existe
    rel_path = file_profile.get("rel_path")
    source_path = Path("/lrt") / rel_path.lstrip("/")

    if not source_path.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Fichier source introuvable: {source_path}"
        )

    # Sert le full proxy existant directement quand il existe (timeline absolue,
    # lecture fluide, zéro ffmpeg). C'est le chemin normal : les proxies sont
    # pré-générés dans /lrt/PROXIES (voy. proxy_utils.proxy_path_for). Le
    # transcodage à la volée qui suit n'est qu'un repli quand le proxy manque.
    full_proxy_path = Path("/lrt") / proxy_path_for(rel_path.lstrip("/"))
    if full_proxy_path.exists():
        logger.debug(
            "proxy_segment: sert le full proxy existant %s (pas de transcodage)",
            full_proxy_path,
        )
        return FileResponse(
            str(full_proxy_path),
            media_type="video/mp4",
            headers={
                "Accept-Ranges": "bytes",
                "Content-Disposition": "inline",
                "Cache-Control": "public, max-age=86400",
            },
        )

    # Aucun proxy complet : repli sur la compilation des segments à la volée.
    logger.warning(
        "proxy_segment: proxy complet absent pour %s (%s) — transcodage à la volée",
        rel_path,
        full_proxy_path,
    )

    # Récupérer les segments du speaker depuis le .diar.json (Pyannote)
    extract_path = file_profile.get("extract_path")
    segments = get_speaker_segments(extract_path, speaker_label, context_s)

    if not segments:
        raise HTTPException(
            status_code=404,
            detail=f"Aucun segment trouvé pour le speaker {speaker_label} dans le fichier {file_id}"
        )

    # Fusion adaptative — ffmpeg ouvre 1 décodeur par segment ; sur HEVC 4K, 58+
    # segments consomment >20 GB RAM et sont SIGKILL par OOM. On fusionne avec un
    # gap plus large jusqu'à tomber à ≤ MAX_SEGMENTS_SAFE. Cas typique : gros DJI
    # de 20 min où le speaker parle en ~60 micro-segments.
    MAX_SEGMENTS_SAFE = 30
    if len(segments) > MAX_SEGMENTS_SAFE:
        for extra_gap in [2.0, 5.0, 10.0, 20.0, 60.0]:
            fused = []
            for seg in segments:
                if fused and seg["start"] - fused[-1]["end"] < extra_gap:
                    fused[-1]["end"] = max(fused[-1]["end"], seg["end"])
                else:
                    fused.append({"start": seg["start"], "end": seg["end"]})
            if len(fused) <= MAX_SEGMENTS_SAFE:
                segments = fused
                break
        else:
            # Dernier recours : prendre les MAX_SEGMENTS_SAFE plus longs
            segments = sorted(segments, key=lambda s: s["end"] - s["start"], reverse=True)[:MAX_SEGMENTS_SAFE]
            segments.sort(key=lambda s: s["start"])

    # Construire un hash basé sur les segments pour le cache
    segments_str = json.dumps(segments, sort_keys=True)
    segments_hash = hashlib.md5(segments_str.encode()).hexdigest()[:8]

    # Chemin temporaire avec cache court terme
    tmp_path = Path(f"/tmp/proxy_segment_{file_id}_{speaker_label}_{segments_hash}.mp4")

    # Si le fichier existe déjà en cache, le servir
    if tmp_path.exists():
        return FileResponse(
            str(tmp_path),
            media_type="video/mp4",
            headers={
                "Accept-Ranges": "bytes",
                "Content-Disposition": "inline",
                "Cache-Control": "public, max-age=3600",
            },
        )

    # Construire la commande ffmpeg — source brute uniquement (aucun full proxy,
    # le cas a déjà été servi directement plus haut).
    ffmpeg_cmd = build_segment_ffmpeg_cmd(
        source_path=str(source_path),
        output_path=str(tmp_path),
        profile=file_profile,
        segments=segments,
    )

    # Timeout dynamique basé sur la durée du fichier — proportionnel sans plafond
    # pour couvrir les gros fichiers (ex: INSTA360 60 min qui nécessitent ~30 min
    # d'encodage software sur VAAPI). Garde-fou minimal (5 min) pour petits fichiers.
    # Avant 2026-04-20 : plafond dur à 600s → gros fichiers tués systématiquement.
    file_duration = file_profile.get("duration_s", 300)
    timeout_s = max(300, int(file_duration * 3) + 120)

    try:
        result = subprocess.run(
            ffmpeg_cmd,
            capture_output=True,
            text=True,
            timeout=timeout_s,
        )
    except subprocess.TimeoutExpired:
        # Cleanup : un tmp_path partiel corrompu aurait été servi tel quel au prochain
        # appel via le check `if tmp_path.exists()` plus haut → on le supprime.
        try:
            if tmp_path.exists(): tmp_path.unlink()
        except Exception:
            pass
        raise HTTPException(
            status_code=500,
            detail=f"Timeout ffmpeg (> {timeout_s}s) — fichier {file_duration:.0f}s trop long ou ffmpeg bloqué"
        )
    except Exception as e:
        try:
            if tmp_path.exists(): tmp_path.unlink()
        except Exception:
            pass
        raise HTTPException(
            status_code=500,
            detail=f"Erreur lors de l'exécution ffmpeg: {str(e)}"
        )

    if result.returncode != 0:
        try:
            if tmp_path.exists(): tmp_path.unlink()
        except Exception:
            pass
        # stderr ffmpeg : on prend les 5000 DERNIERS caractères (le message d'erreur
        # réel est toujours à la fin ; les premiers ne contenaient que l'en-tête de
        # configuration ffmpeg + le mapping des streams, inutile pour diagnostiquer).
        stderr_tail = result.stderr[-5000:] if len(result.stderr) > 5000 else result.stderr
        raise HTTPException(
            status_code=500,
            detail=f"Erreur ffmpeg: {stderr_tail}"
        )

    # Vérifier que le fichier temporaire a été créé
    if not tmp_path.exists():
        raise HTTPException(
            status_code=500,
            detail="Le fichier compilé n'a pas pu être créé"
        )

    # Servir le fichier
    return FileResponse(
        str(tmp_path),
        media_type="video/mp4",
        headers={
            "Accept-Ranges": "bytes",
            "Content-Disposition": "inline",
            "Cache-Control": "public, max-age=3600",
        },
    )


@router.get("/proxy/file/{file_id}")
def proxy_file(file_id: int):
    """Serve a complete video proxy file with intelligent transcoding.

    Retrieves the file profile from the database, checks if a proxy already exists,
    and if not, transcodes the source file using ffmpeg with VAAPI acceleration.

    Returns the proxy as a streaming video response with appropriate headers.

    Args:
        file_id: ID of the file in the database

    Returns:
        FileResponse with video/mp4 media type

    Raises:
        404: If file not found, source file missing, or proxy transcoding fails
        500: If ffmpeg transcoding fails or times out
    """
    from fastapi.responses import FileResponse
    from proxy_utils import get_file_profile, proxy_path_for, build_full_proxy_cmd

    try:
        with db.get_db() as conn:
            profile = get_file_profile(conn, file_id)
    except ValueError:
        raise HTTPException(status_code=404, detail=f"File ID {file_id} not found")
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Database error: {str(e)}")

    # Get paths
    rel_path = profile.get("rel_path", "")
    source_path = str(Path("/lrt") / rel_path)
    proxy_rel = proxy_path_for(rel_path)
    proxy_full = str(Path("/lrt") / proxy_rel)

    # Verify source file exists
    if not Path(source_path).exists():
        raise HTTPException(status_code=404, detail=f"Source file not found: {source_path}")

    # Check if proxy already exists
    if not Path(proxy_full).exists():
        # Build and run ffmpeg command
        try:
            cmd = build_full_proxy_cmd(source_path, proxy_full, profile)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to build ffmpeg command: {str(e)}")

        # Timeout proportionnel à la durée source — sans plafond dur pour ne plus
        # tuer les gros fichiers (ex: INSTA360 60 min, DJI long). Avant 2026-04-20 :
        # timeout=600 → fichiers >20 min jamais transcodés → player bloqué.
        src_duration = profile.get("duration_s") or 300
        proxy_timeout_s = max(300, int(src_duration * 3) + 120)

        try:
            result = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=proxy_timeout_s
            )

            if result.returncode != 0:
                # Cleanup : proxy partiel corrompu → supprimé pour permettre une
                # nouvelle tentative à l'appel suivant.
                try:
                    if Path(proxy_full).exists(): Path(proxy_full).unlink()
                except Exception:
                    pass
                stderr_truncated = result.stderr[-2000:] if len(result.stderr) > 2000 else result.stderr
                raise HTTPException(
                    status_code=500,
                    detail=f"FFmpeg transcoding failed: {stderr_truncated}"
                )
        except subprocess.TimeoutExpired:
            try:
                if Path(proxy_full).exists(): Path(proxy_full).unlink()
            except Exception:
                pass
            raise HTTPException(status_code=500, detail=f"Timeout ffmpeg (> {proxy_timeout_s}s) — fichier {src_duration:.0f}s")
        except Exception as e:
            if isinstance(e, HTTPException):
                raise
            raise HTTPException(status_code=500, detail=f"FFmpeg execution error: {str(e)}")

    # Serve the proxy file
    return FileResponse(
        proxy_full,
        media_type="video/mp4",
        headers={
            "Accept-Ranges": "bytes",
            "Content-Disposition": "inline",
            "Cache-Control": "public, max-age=86400"
        }
    )


# --- Dashboard (couture cross-domaine, voir docstring) ---

@router.get("/dashboard")
def dashboard():
    """Stats globales + progression des 9 phases du projet."""
    with db.get_db() as conn:
        total = conn.execute("SELECT COUNT(*) AS n FROM files").fetchone()["n"]
        extracted = conn.execute("SELECT COUNT(*) AS n FROM files WHERE status_extract = 'done'").fetchone()["n"]
        transcribed = conn.execute("SELECT COUNT(*) AS n FROM files WHERE status_transcribe = 'done'").fetchone()["n"]
        persons_count = conn.execute("SELECT COUNT(*) AS n FROM persons").fetchone()["n"]
        clusters_total = conn.execute("SELECT COUNT(*) AS n FROM speaker_clusters").fetchone()["n"]
        clusters_identified = conn.execute("SELECT COUNT(*) AS n FROM speaker_clusters WHERE status = 'validated'").fetchone()["n"]
        gps_tracks_count = conn.execute("SELECT COUNT(*) AS n FROM gps_tracks").fetchone()["n"]
        duration_row = conn.execute("SELECT COALESCE(SUM(duration_s), 0) AS d FROM files").fetchone()

    total_duration_s = duration_row["d"] if duration_row else 0

    def pct(a, b):
        return round(a / b * 100) if b > 0 else 0

    phases = [
        {"name": "Préparation", "icon": "📁", "percent": pct(extracted, total),
         "color": "#6b7280", "detail": f"{extracted} / {total} fichiers analysés"},
        {"name": "Transcription", "icon": "📝", "percent": pct(transcribed, total),
         "color": "#3b82f6", "detail": f"{transcribed} / {total} transcrits"},
        {"name": "Empreinte vocale", "icon": "🎙️", "percent": pct(clusters_identified, clusters_total),
         "color": "#8b5cf6", "detail": f"{clusters_identified} / {clusters_total} clusters identifiés"},
        {"name": "GPS Owaka", "icon": "🗺️", "percent": 100 if gps_tracks_count > 0 else 0,
         "color": "#10b981", "detail": f"{gps_tracks_count} tracks importées"},
        {"name": "Timeline Premiere", "icon": "⏱️", "percent": -1, "color": "#6b7280", "detail": ""},
        {"name": "OCR", "icon": "👁️", "percent": -1, "color": "#6b7280", "detail": ""},
        {"name": "Vision", "icon": "🔭", "percent": -1, "color": "#6b7280", "detail": ""},
        {"name": "Narratif", "icon": "📖", "percent": -1, "color": "#6b7280", "detail": ""},
        {"name": "Export", "icon": "📤", "percent": pct(transcribed, total),
         "color": "#3b82f6", "detail": f"{transcribed} fichiers exportables"},
    ]

    return {
        "stats": {
            "total_files": total,
            "total_duration_s": total_duration_s,
            "total_persons": persons_count,
            "total_clusters": clusters_total,
            "clusters_to_identify": clusters_total - clusters_identified,
        },
        "phases": phases,
    }


# --- Timeline Premiere (couture, voir docstring) ---

@router.get("/timing/days")
def timing_days():
    """Returns available day_labels with shoot_date."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT ps.day_label, ps.shoot_date::text,
                   COUNT(ftr.file_id) as n_files
            FROM premiere_sequences ps
            LEFT JOIN files f ON f.shoot_date::date = ps.shoot_date
            LEFT JOIN file_timing_resolved ftr ON ftr.file_id = f.id
                AND ftr.wall_clock_start IS NOT NULL
            GROUP BY ps.day_label, ps.shoot_date
            ORDER BY ps.shoot_date
        """).fetchall()
    return [dict(r) for r in rows]


@router.get("/timing/day/{day_label}")
def timing_day(day_label: str):
    """Returns per-file timing data for a given day, grouped by camera/operator rows."""
    import re as _re
    from datetime import datetime, timezone

    if not _re.match(r'^J-?\d+$', day_label):
        raise HTTPException(status_code=400, detail="Invalid day_label")

    with db.get_db() as conn:
        seq = conn.execute(
            "SELECT shoot_date::text FROM premiere_sequences WHERE day_label = ?",
            (day_label,)
        ).fetchone()
        if not seq:
            raise HTTPException(status_code=404, detail="Day not found")
        shoot_date = seq["shoot_date"]  # e.g. '2026-02-01'

        rows = conn.execute("""
            SELECT
                f.id,
                f.filename,
                f.camera,
                f.operator,
                f.duration_s,
                EXTRACT(EPOCH FROM ftr.wall_clock_start) AS start_epoch,
                EXTRACT(EPOCH FROM ftr.wall_clock_end)   AS end_epoch,
                -- Full datetime in Morocco local time (UTC+1 in winter)
                to_char(ftr.wall_clock_start AT TIME ZONE 'Africa/Casablanca',
                        'YYYY-MM-DD HH24:MI:SS') AS start_local_dt,
                to_char(ftr.wall_clock_end   AT TIME ZONE 'Africa/Casablanca',
                        'YYYY-MM-DD HH24:MI:SS') AS end_local_dt,
                to_char(ftr.wall_clock_start AT TIME ZONE 'Africa/Casablanca',
                        'HH24:MI:SS') AS start_local,
                to_char(ftr.wall_clock_end   AT TIME ZONE 'Africa/Casablanca',
                        'HH24:MI:SS') AS end_local,
                ftr.confidence,
                ftr.method
            FROM file_timing_resolved ftr
            JOIN files f ON ftr.file_id = f.id
            WHERE f.shoot_date::date = ?::date
              AND ftr.wall_clock_start IS NOT NULL
            ORDER BY f.camera, f.operator, ftr.wall_clock_start
        """, (shoot_date,)).fetchall()

    # Compute allowed epoch window: -4h to +28h from midnight UTC of shoot_date
    # This filters out files with truly wrong wall_clock (e.g. DJI shoot_date bug)
    day_midnight_utc = int(datetime.strptime(shoot_date, '%Y-%m-%d')
                           .replace(tzinfo=timezone.utc).timestamp())
    epoch_min = day_midnight_utc - 4 * 3600   # 4h before midnight UTC = ~21h Morocco prev day
    epoch_max = day_midnight_utc + 28 * 3600  # 28h after = ~05h Morocco next day

    # Group by camera + operator, filtering outliers
    from collections import defaultdict
    groups = defaultdict(list)
    outlier_count = 0

    for r in rows:
        start_ep = r["start_epoch"]
        if start_ep and (float(start_ep) < epoch_min or float(start_ep) > epoch_max):
            outlier_count += 1
            continue  # skip extreme outliers (wrong shoot_date DJI issue etc.)
        key = (r["camera"] or "?", r["operator"] or "?")
        groups[key].append({
            "id": r["id"],
            "filename": r["filename"],
            "duration_s": r["duration_s"],
            "start_epoch": r["start_epoch"],
            "end_epoch": r["end_epoch"],
            "start_local": r["start_local"],
            "end_local": r["end_local"],
            "start_local_dt": r["start_local_dt"],
            "end_local_dt": r["end_local_dt"],
            "confidence": r["confidence"],
            "method": r["method"],
        })

    # Build rows sorted by total file count desc
    timeline_rows = []
    for (camera, operator), files in sorted(groups.items(), key=lambda x: (x[0][1] or "", x[0][0] or "")):
        timeline_rows.append({
            "camera": camera,
            "operator": operator,
            "n_files": len(files),
            "files": files,
        })

    all_starts = [float(f["start_epoch"]) for row in timeline_rows for f in row["files"] if f["start_epoch"]]
    all_ends   = [float(f["end_epoch"])   for row in timeline_rows for f in row["files"] if f["end_epoch"]]
    day_min_epoch = min(all_starts) if all_starts else None
    day_max_epoch = max(all_ends)   if all_ends   else None

    return {
        "day_label": day_label,
        "shoot_date": shoot_date,
        "day_min_epoch": day_min_epoch,
        "day_max_epoch": day_max_epoch,
        "n_rows": len(timeline_rows),
        "n_files": sum(r["n_files"] for r in timeline_rows),
        "n_outliers": outlier_count,
        "rows": timeline_rows,
    }
