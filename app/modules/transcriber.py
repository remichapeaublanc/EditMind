"""Gladia transcription — uploads extracted audio and retrieves transcription results.

Flow per file:
  1. Upload FLAC to Gladia /v2/upload
  2. Initiate transcription via /v2/pre-recorded
  3. Poll /v2/pre-recorded/{id} until done
  4. Save full JSON result + SRT to TRANSCRIPT/ directory
"""

import asyncio
import json
import logging
from pathlib import Path

import httpx

from core import config
from core import db

log = logging.getLogger("editmind.transcriber")

GLADIA_BASE = "https://api.gladia.io/v2"

# Running state
_running = False
_cancel_requested = False
_progress = {"total": 0, "done": 0, "current": "", "errors": []}


def get_progress() -> dict:
    return {**_progress, "running": _running, "cancel_requested": _cancel_requested}


def request_cancel():
    global _cancel_requested
    _cancel_requested = True
    log.info("Transcription cancellation requested")


async def _api_call_with_retry(coro_fn, max_retries=5):
    """Call an async function with retry on 429 (rate limit).

    Waits with exponential backoff: 60s, 120s, 240s, ...
    """
    for attempt in range(max_retries):
        resp = await coro_fn()
        if resp.status_code == 429:
            wait = 60 * (2 ** attempt)
            log.warning(f"Rate limited (429), waiting {wait}s "
                        f"(attempt {attempt + 1}/{max_retries})")
            await asyncio.sleep(wait)
            continue
        resp.raise_for_status()
        return resp
    raise RuntimeError("Rate limit exceeded after all retries")


async def _upload_file(client: httpx.AsyncClient, filepath: Path,
                       api_key: str) -> str:
    """Upload audio file to Gladia. Returns the audio_url."""
    headers = {"x-gladia-key": api_key}

    async def do_upload():
        with open(filepath, "rb") as f:
            files = {"audio": (filepath.name, f, "audio/flac")}
            return await client.post(
                f"{GLADIA_BASE}/upload",
                headers=headers,
                files=files,
                timeout=300.0,
            )

    resp = await _api_call_with_retry(do_upload)
    return resp.json()["audio_url"]


async def _start_transcription(client: httpx.AsyncClient, audio_url: str,
                               api_key: str, params: dict) -> tuple[str, str]:
    """Initiate transcription job. Returns (request_id, result_url)."""
    headers = {
        "x-gladia-key": api_key,
        "Content-Type": "application/json",
    }
    body = {"audio_url": audio_url, **params}
    log.info(f"Gladia request body keys: {list(body.keys())}")
    log.debug(f"Gladia request body: {json.dumps(body, indent=2)}")

    async def do_start():
        resp = await client.post(
            f"{GLADIA_BASE}/pre-recorded",
            headers=headers,
            json=body,
            timeout=30.0,
        )
        if resp.status_code >= 400:
            log.error(f"Gladia API error {resp.status_code}: {resp.text}")
        return resp

    resp = await _api_call_with_retry(do_start)
    data = resp.json()
    return data["id"], data["result_url"]


async def _poll_result(client: httpx.AsyncClient, result_url: str,
                       api_key: str) -> dict:
    """Poll Gladia until transcription is done. Returns full result."""
    headers = {"x-gladia-key": api_key}

    while True:
        resp = await client.get(result_url, headers=headers, timeout=30.0)
        resp.raise_for_status()
        data = resp.json()

        status = data.get("status")
        if status == "done":
            return data
        elif status == "error":
            error_msg = data.get("error_code", "unknown error")
            raise RuntimeError(f"Gladia error: {error_msg}")

        # queued or processing — wait and retry
        await asyncio.sleep(5)


def _save_results(result: dict, transcript_dir: Path,
                  rel_path: str) -> tuple[str, str | None]:
    """Save JSON result and SRT to TRANSCRIPT/ directory.

    Returns (transcript_rel_path, subtitle_rel_path or None).
    """
    # Mirror the source path structure
    source = Path(rel_path)
    stem = source.stem

    # Build path: TRANSCRIPT/{date}/{operator}/{card}/filename.json
    parts = source.parts[1:]  # Remove "RUSHES/" prefix
    transcript_rel = str(Path("TRANSCRIPT", *parts[:-1], stem + ".json"))
    transcript_path = transcript_dir / Path(*parts[:-1]) / (stem + ".json")

    transcript_path.parent.mkdir(parents=True, exist_ok=True)

    # Save full JSON
    with open(transcript_path, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)

    # Extract and save SRT if available
    srt_rel = None
    subtitles = (result.get("result", {}).get("transcription", {})
                 .get("subtitles", []))
    for sub in subtitles:
        if sub.get("format") == "srt":
            srt_rel = str(Path("TRANSCRIPT", *parts[:-1], stem + ".srt"))
            srt_path = transcript_dir / Path(*parts[:-1]) / (stem + ".srt")
            with open(srt_path, "w", encoding="utf-8") as f:
                f.write(sub["subtitles"])
            break

    return transcript_rel, srt_rel


async def transcribe_file(file_id: int, rel_path: str, extract_path: str,
                          lrt_root: Path, transcript_dir: Path,
                          api_key: str, params: dict,
                          client: httpx.AsyncClient) -> None:
    """Transcribe a single file through the full Gladia pipeline."""
    audio_path = lrt_root / extract_path

    if not audio_path.exists():
        raise FileNotFoundError(f"Extracted audio not found: {extract_path}")

    # Step 1: Upload
    with db.get_db() as conn:
        conn.execute(
            "UPDATE files SET transcript_status = 'uploading' WHERE id = ?",
            (file_id,))

    audio_url = await _upload_file(client, audio_path, api_key)
    log.info(f"Uploaded: {Path(rel_path).name}")

    # Step 2: Start transcription
    request_id, result_url = await _start_transcription(
        client, audio_url, api_key, params)

    with db.get_db() as conn:
        conn.execute("""
            UPDATE files SET transcript_request_id = ?,
                             transcript_status = 'processing'
            WHERE id = ?
        """, (request_id, file_id))

    log.info(f"Transcription started: {Path(rel_path).name} ({request_id})")

    # Step 3: Poll for result
    result = await _poll_result(client, result_url, api_key)

    # Step 4: Save results
    transcript_rel, srt_rel = _save_results(result, transcript_dir, rel_path)

    # Extract metadata from result
    transcription = result.get("result", {}).get("transcription", {})
    metadata = result.get("result", {}).get("metadata", {})

    full_transcript = transcription.get("full_transcript", "")
    preview = full_transcript[:500] if full_transcript else ""
    languages = transcription.get("languages", [])
    language = languages[0] if languages else None
    billed_duration = metadata.get("billing_time")

    with db.get_db() as conn:
        conn.execute("""
            UPDATE files SET
                status_transcribe = 'done',
                transcript_status = 'done',
                transcript_path = ?,
                subtitle_path = ?,
                transcript_preview = ?,
                transcript_duration_s = ?,
                transcript_language = ?,
                transcript_error = NULL,
                transcribed_at = datetime('now')
            WHERE id = ?
        """, (transcript_rel, srt_rel, preview, billed_duration,
              language, file_id))

    log.info(f"Transcribed: {Path(rel_path).name} "
             f"lang={language} dur={billed_duration}s")


async def run(file_ids: list[int] | None = None):
    """Run transcription on selected files (or all pending with extract done)."""
    global _running, _progress, _cancel_requested

    if _running:
        log.warning("Transcriber already running")
        return

    _running = True
    _cancel_requested = False
    _progress = {"total": 0, "done": 0, "current": "", "errors": []}

    try:
        cfg = config.reload()
        lrt_root = Path(cfg["paths"]["lrt_root"])
        transcript_dir = lrt_root / cfg["paths"]["transcript_dir"]
        api_key = cfg["gladia"]["api_key"]
        gladia_params = cfg["gladia"].get("params", {})
        max_concurrent = cfg["gladia"].get("max_concurrent", 3)
        delay_between = cfg["gladia"].get("delay_between_s", 5)

        if api_key == "YOUR_API_KEY_HERE" or not api_key:
            raise RuntimeError("Gladia API key not configured in config.yaml")

        with db.get_db() as conn:
            if file_ids:
                placeholders = ",".join("?" * len(file_ids))
                rows = conn.execute(f"""
                    SELECT id, rel_path, extract_path
                    FROM files
                    WHERE id IN ({placeholders})
                      AND status_extract = 'done'
                      AND extract_path IS NOT NULL
                    ORDER BY audio_priority, shoot_date
                """, file_ids).fetchall()
            else:
                rows = conn.execute("""
                    SELECT id, rel_path, extract_path
                    FROM files
                    WHERE status_extract = 'done'
                      AND status_transcribe = 'pending'
                      AND extract_path IS NOT NULL
                    ORDER BY audio_priority, shoot_date
                """).fetchall()

        files = [dict(r) for r in rows]
        _progress["total"] = len(files)
        log.info(f"Transcribing {len(files)} files "
                 f"(max {max_concurrent} concurrent)")

        async with httpx.AsyncClient() as client:
            for f in files:
                if _cancel_requested:
                    log.info("Transcription cancelled by user")
                    _cancel_requested = False
                    break

                fid = f["id"]
                rel = f["rel_path"]
                _progress["current"] = rel

                try:
                    await transcribe_file(
                        fid, rel, f["extract_path"],
                        lrt_root, transcript_dir,
                        api_key, gladia_params, client,
                    )
                except Exception as e:
                    log.error(f"Transcribe error {Path(rel).name}: {e}")
                    _progress["errors"].append(f"{Path(rel).name}: {e}")
                    with db.get_db() as conn:
                        conn.execute("""
                            UPDATE files SET
                                status_transcribe = 'error',
                                transcript_status = 'error',
                                transcript_error = ?,
                                transcribed_at = datetime('now')
                            WHERE id = ?
                        """, (str(e), fid))

                _progress["done"] += 1

                # Delay between jobs to respect rate limits
                await asyncio.sleep(delay_between)

        log.info(f"Transcription complete: "
                 f"{_progress['done']}/{_progress['total']}")

    except Exception as e:
        log.error(f"Transcriber fatal error: {e}")
        _progress["errors"].append(f"Fatal: {e}")
    finally:
        _running = False
        _progress["current"] = ""
