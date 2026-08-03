"""Audio analyzer — RMS analysis, speech detection, and priority classification.

Analyzes a short audio sample from each video file to determine:
- Average RMS level (dB)
- Whether the file likely contains speech
- Priority for transcription (1=high to 5=low)

Analyzes each logical channel separately (handles both multi-stream and
multi-channel layouts), excludes LTC channels, and picks the best channel
for classification — same stream mapping logic as the extractor.
"""

import asyncio
import json
import logging
import re
from pathlib import Path

from core import config
from core import db
from modules.extractor import _build_channel_map, detect_ltc_channels

log = logging.getLogger("editmind.analyzer")

# Running state
_running = False
_progress = {"total": 0, "done": 0, "current": "", "errors": []}


def get_progress() -> dict:
    return {**_progress, "running": _running}


async def _volumedetect_channel(filepath: str, ch_map_entry: dict,
                                 start_s: float, duration: int) -> dict:
    """Run FFmpeg volumedetect on a single logical channel at a given position.

    Uses -map to select the correct audio stream, then pan if multi-channel.
    """
    a_stream = ch_map_entry["audio_stream"]
    ch_in = ch_map_entry["ch_in_stream"]
    stream_channels = ch_map_entry["stream_channels"]

    cmd = [
        "ffmpeg", "-v", "info",
        "-ss", str(round(start_s, 1)),
        "-i", filepath,
        "-map", f"0:a:{a_stream}",
        "-t", str(duration),
        "-vn",
    ]

    if stream_channels > 1:
        cmd += ["-af", f"pan=mono|c0=c{ch_in},volumedetect"]
    else:
        cmd += ["-af", "volumedetect"]

    cmd += ["-f", "null", "-"]

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    _, stderr = await proc.communicate()
    output = stderr.decode(errors="replace")

    result = {"mean_volume": None, "max_volume": None}

    mean_match = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", output)
    max_match = re.search(r"max_volume:\s*([-\d.]+)\s*dB", output)

    if mean_match:
        result["mean_volume"] = float(mean_match.group(1))
    if max_match:
        result["max_volume"] = float(max_match.group(1))

    return result


def _compute_segments(sample_duration: int, file_duration: float | None) -> list[float]:
    """Compute start positions for analysis segments (start, middle, end)."""
    if file_duration is None or file_duration < sample_duration * 2:
        return [0]

    segments = [0]

    mid = (file_duration / 2) - (sample_duration / 2)
    if mid > sample_duration:
        segments.append(mid)

    end = file_duration - sample_duration - 1
    if end > segments[-1] + sample_duration:
        segments.append(end)

    return segments


async def _analyze_audio(filepath: str, sample_duration: int,
                         file_duration: float | None,
                         audio_streams_json: str | None) -> dict:
    """Analyze audio per logical channel, return best channel's stats.

    1. Build channel map (same as extractor)
    2. Detect LTC channels and exclude them
    3. For each remaining channel, run volumedetect on multiple segments
    4. Keep the best segment per channel, then pick the best channel overall
    """
    try:
        streams = json.loads(audio_streams_json) if audio_streams_json else []
    except (json.JSONDecodeError, TypeError):
        streams = []

    channel_map = _build_channel_map(streams)
    if not channel_map:
        return {"mean_volume": None, "max_volume": None, "ltc_channels": []}

    # Detect LTC
    ltc_channels = await detect_ltc_channels(filepath, audio_streams_json or "[]")

    segments = _compute_segments(sample_duration, file_duration)

    # Analyze each non-LTC channel
    best_overall = {"mean_volume": None, "max_volume": None, "ltc_channels": ltc_channels}

    for entry in channel_map:
        logical_idx = entry["logical"]
        if logical_idx in ltc_channels:
            continue

        # Analyze multiple segments for this channel, keep best
        best_for_channel = {"mean_volume": None, "max_volume": None}

        for start_s in segments:
            result = await _volumedetect_channel(filepath, entry, start_s, sample_duration)

            if result["mean_volume"] is not None:
                if best_for_channel["mean_volume"] is None or result["mean_volume"] > best_for_channel["mean_volume"]:
                    best_for_channel = result

        # Compare this channel's best to overall best
        if best_for_channel["mean_volume"] is not None:
            if best_overall["mean_volume"] is None or best_for_channel["mean_volume"] > best_overall["mean_volume"]:
                best_overall["mean_volume"] = best_for_channel["mean_volume"]
                best_overall["max_volume"] = best_for_channel["max_volume"]

    return best_overall


def _classify_priority(mean_vol: float | None, max_vol: float | None,
                       audio_channels: int | None,
                       duration_s: float | None) -> tuple[int, bool]:
    """Classify file priority based on audio levels, dynamics, and quality.

    Returns (priority 1-5, has_speech bool).

    P1: voix certaine + bonne qualité (signal fort, dynamique, pas de saturation)
    P2: voix certaine + qualité moindre (saturation) ou voix probable + bonne qualité
    P3: voix incertaine, ou qualité potentiellement mauvaise
    P4: voix peu probable (signal très faible)
    P5: aucune voix ou audio absent

    Duration modifier: < 30s → +1 (clips courts moins utiles pour la transcription)
    """
    if not audio_channels:
        return 5, False

    if mean_vol is None:
        return 3, False

    dynamic_range = (max_vol - mean_vol) if max_vol is not None else 0
    peak_db = max_vol if max_vol is not None else -120
    saturated = peak_db >= -1

    # P5: silence
    if mean_vol <= -50:
        return 5, False

    # P4: signal très faible, voix peu probable
    if mean_vol <= -38:
        base = 4
        has_speech = False

    # P3: signal présent mais voix incertaine
    elif mean_vol <= -35 and dynamic_range <= 8:
        base = 3
        has_speech = False

    # Signal fort (mean > -35) ou dynamique de parole — on est dans P1-P3
    elif dynamic_range <= 5:
        # Signal fort mais constant → bruit, ambiance, moteur
        base = 3
        has_speech = False

    elif mean_vol > -30 and dynamic_range > 10 and not saturated:
        # P1: voix certaine + bonne qualité
        base = 1
        has_speech = True

    elif mean_vol > -30 and dynamic_range > 10 and saturated:
        # P2: voix certaine mais saturée
        base = 2
        has_speech = True

    elif mean_vol > -35 and dynamic_range > 8 and not saturated:
        # P2: voix probable + bonne qualité
        base = 2
        has_speech = True

    elif mean_vol > -35 and dynamic_range > 8 and saturated:
        # P3: voix probable mais saturée
        base = 3
        has_speech = True

    elif dynamic_range > 5:
        # P3: un peu de variation, voix incertaine
        base = 3
        has_speech = False

    else:
        base = 4
        has_speech = False

    # Duration modifier: clips courts moins utiles
    if duration_s is not None and duration_s < 30:
        base += 1

    priority = max(1, min(5, base))

    return priority, has_speech


async def run(file_ids: list[int] | None = None):
    """Run audio analysis on selected files (or all pending)."""
    global _running, _progress

    if _running:
        log.warning("Analyzer already running")
        return

    _running = True
    _progress = {"total": 0, "done": 0, "current": "", "errors": []}

    try:
        cfg = config.load()
        lrt_root = Path(cfg["paths"]["lrt_root"])
        sample_duration = cfg.get("analyze", {}).get("sample_duration_s", 30)
        workers = cfg.get("extract", {}).get("parallel_workers", 4)

        with db.get_db() as conn:
            if file_ids:
                placeholders = ",".join("?" * len(file_ids))
                rows = conn.execute(f"""
                    SELECT id, rel_path, camera, audio_channels, duration_s, audio_streams_json
                    FROM files
                    WHERE id IN ({placeholders})
                      AND status_index = 'done'
                    ORDER BY shoot_date, operator
                """, file_ids).fetchall()
            else:
                rows = conn.execute("""
                    SELECT id, rel_path, camera, audio_channels, duration_s, audio_streams_json
                    FROM files
                    WHERE status_index = 'done'
                      AND status_analyze = 'pending'
                    ORDER BY shoot_date, operator
                """).fetchall()

        files = [dict(r) for r in rows]
        _progress["total"] = len(files)
        log.info(f"Analyzing audio for {len(files)} files ({workers} workers)")

        sem = asyncio.Semaphore(workers)

        async def process_one(f):
            async with sem:
                fid = f["id"]
                rel = f["rel_path"]
                filepath = str(lrt_root / rel)
                _progress["current"] = rel

                try:
                    audio_channels = f["audio_channels"] or 0

                    if audio_channels == 0:
                        priority, has_speech = 5, False
                        mean_vol = None
                        ltc_channels = []
                    else:
                        file_dur = f.get("duration_s")
                        streams_json = f.get("audio_streams_json")
                        stats = await _analyze_audio(filepath, sample_duration, file_dur, streams_json)
                        mean_vol = stats["mean_volume"]
                        ltc_channels = stats.get("ltc_channels", [])
                        priority, has_speech = _classify_priority(
                            stats["mean_volume"], stats["max_volume"],
                            audio_channels, file_dur
                        )

                    with db.get_db() as conn:
                        conn.execute("""
                            UPDATE files SET
                                status_analyze = 'done',
                                has_ltc = ?,
                                audio_rms_db = ?,
                                audio_priority = ?,
                                audio_has_speech = ?,
                                analyzed_at = datetime('now')
                            WHERE id = ?
                        """, (1 if ltc_channels else 0, mean_vol, priority, 1 if has_speech else 0, fid))

                    rms_str = f"RMS={mean_vol:.1f}dB" if mean_vol is not None else "no-audio"
                    speech_str = "SPEECH" if has_speech else "no-speech"
                    ltc_str = f" [LTC ch {','.join(map(str, ltc_channels))}]" if ltc_channels else ""
                    log.info(f"Analyzed: {Path(rel).name}  {rms_str}  P{priority}  {speech_str}{ltc_str}")

                except Exception as e:
                    log.error(f"Analyze error {Path(rel).name}: {e}")
                    _progress["errors"].append(f"{Path(rel).name}: {e}")
                    with db.get_db() as conn:
                        conn.execute("""
                            UPDATE files SET status_analyze = 'error', analyzed_at = datetime('now')
                            WHERE id = ?
                        """, (fid,))

                _progress["done"] += 1

        tasks = [asyncio.create_task(process_one(f)) for f in files]
        await asyncio.gather(*tasks)

        log.info(f"Analysis complete: {_progress['done']}/{_progress['total']}")

    except Exception as e:
        log.error(f"Analyzer fatal error: {e}")
        _progress["errors"].append(f"Fatal: {e}")
    finally:
        _running = False
        _progress["current"] = ""
