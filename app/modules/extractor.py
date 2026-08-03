"""Audio extractor — extracts the best audio channel from video files to FLAC.

Strategy per file (regardless of channel/stream layout):
  1. Build a channel map: logical channel → (audio_stream_index, ch_within_stream)
  2. Extract PCM per logical channel using correct FFmpeg mapping
  3. Detect and exclude LTC channels
  4. Score each remaining channel: RMS level + dynamic range + crest factor
  5. Extract only the best-scoring channel as mono FLAC

Handles all layouts:
  - N separate mono streams (e.g. FX3: 4x mono at stream indices 1,2,3,4)
  - 1 multi-channel stream (e.g. stereo, 5.1)
  - Mixed (e.g. 1 stereo + 2 mono streams)
"""

import asyncio
import json
import logging
import math
import struct
from pathlib import Path

from core import config
from core import db

log = logging.getLogger("editmind.extractor")

# Running state
_running = False
_progress = {"total": 0, "done": 0, "current": "", "errors": []}

# Analysis constants
SAMPLE_RATE = 48000
ANALYSIS_DURATION = 10  # seconds — enough to get stable stats
WINDOW_DURATION = 0.5   # seconds per RMS window
REF_AMPLITUDE = 32768.0  # 16-bit signed max


def get_progress() -> dict:
    return {**_progress, "running": _running}


# ─── Channel Mapping ────────────────────────────────────────────────────────

def _build_channel_map(streams: list[dict]) -> list[dict]:
    """Map each logical channel to its audio stream and position within that stream.

    Returns list of dicts, one per logical channel:
      {
        "logical": 0,           # logical channel index (0-based, across all streams)
        "audio_stream": 0,      # audio stream index (0-based among audio streams only)
        "ch_in_stream": 0,      # channel position within that stream
        "stream_channels": 1,   # total channels in that stream
      }

    Example — FX3 with 4 separate mono streams:
      Stream 0: 1ch → logical 0 = (audio_stream=0, ch=0, total=1)
      Stream 1: 1ch → logical 1 = (audio_stream=1, ch=0, total=1)
      Stream 2: 1ch → logical 2 = (audio_stream=2, ch=0, total=1)
      Stream 3: 1ch → logical 3 = (audio_stream=3, ch=0, total=1)

    Example — stereo file:
      Stream 0: 2ch → logical 0 = (audio_stream=0, ch=0, total=2)
                       logical 1 = (audio_stream=0, ch=1, total=2)
    """
    channel_map = []
    logical_idx = 0
    for audio_idx, stream in enumerate(streams):
        n_ch = stream.get("channels", 0)
        for ch in range(n_ch):
            channel_map.append({
                "logical": logical_idx,
                "audio_stream": audio_idx,
                "ch_in_stream": ch,
                "stream_channels": n_ch,
            })
            logical_idx += 1
    return channel_map


# ─── PCM Extraction ─────────────────────────────────────────────────────────

async def _extract_channel_pcm(filepath: str, ch_map_entry: dict,
                                duration: int) -> bytes:
    """Extract raw PCM from a single logical channel via FFmpeg.

    Uses -map to select the correct audio stream, then pan filter if the stream
    has multiple channels.
    """
    a_stream = ch_map_entry["audio_stream"]
    ch_in = ch_map_entry["ch_in_stream"]
    stream_channels = ch_map_entry["stream_channels"]

    cmd = [
        "ffmpeg", "-v", "quiet",
        "-i", filepath,
        "-map", f"0:a:{a_stream}",
        "-t", str(duration),
    ]

    # If the stream has multiple channels, use pan to isolate the one we want
    if stream_channels > 1:
        cmd += ["-af", f"pan=mono|c0=c{ch_in}"]
    # If mono stream, no filter needed — just output as-is

    cmd += [
        "-ar", str(SAMPLE_RATE),
        "-ac", "1",
        "-f", "s16le",
        "-acodec", "pcm_s16le",
        "pipe:1"
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, _ = await proc.communicate()
    return stdout if proc.returncode == 0 else b""


def _parse_pcm(raw: bytes) -> tuple:
    """Parse raw PCM bytes into samples tuple."""
    num_samples = len(raw) // 2
    if num_samples < SAMPLE_RATE:  # less than 1 second
        return ()
    return struct.unpack(f"<{num_samples}h", raw[:num_samples * 2])


# ─── LTC Detection ──────────────────────────────────────────────────────────

def _detect_ltc(samples: tuple) -> bool:
    """Check if samples contain LTC signal.

    LTC is a square wave timecode signal with three distinctive properties:
    1. High zero-crossing rate (ZCR > 2000/s) — clock-locked frequency
    2. Extremely stable ZCR across windows (zcr_cv < 0.04)
    3. Very low crest factor (< 6 dB) — near-square waveform

    Measured on 20 manually-verified files (2026-03-24):
      TRUE LTC (A7S3, A6700, A7M4):
        ZCR 2487-2805, zcr_cv 0.007-0.018, crest 0.7-3.9 dB
      FALSE POS (FX6, Ronin4D, DJI, Osmo — engine/wind noise):
        ZCR 1111-5590, zcr_cv 0.080-0.390, crest 10.9-26.3 dB

    All three criteria must pass. Margins are large (4x gap on zcr_cv,
    3x gap on crest_db) so false positives/negatives are unlikely.
    """
    num_samples = len(samples)
    if num_samples < SAMPLE_RATE:
        return False

    num_windows = 20
    window_size = num_samples // num_windows

    zcr_values = []
    rms_values = []
    peak_values = []

    for i in range(num_windows):
        start = i * window_size
        window = samples[start:start + window_size]

        # ZCR
        crossings = sum(
            1 for j in range(1, len(window))
            if (window[j] >= 0) != (window[j - 1] >= 0)
        )
        zcr_values.append(crossings / (window_size / SAMPLE_RATE))

        # RMS + peak (for crest factor)
        sq_sum = sum(s * s for s in window)
        rms_values.append(math.sqrt(sq_sum / len(window)))
        peak_values.append(max(abs(s) for s in window))

    # Criterion 1: high ZCR
    avg_zcr = sum(zcr_values) / len(zcr_values)
    if avg_zcr <= 2000:
        return False

    # Criterion 2: stable ZCR (zcr_cv < 0.04)
    zcr_variance = sum((z - avg_zcr) ** 2 for z in zcr_values) / len(zcr_values)
    zcr_cv = (zcr_variance ** 0.5) / avg_zcr if avg_zcr > 0 else 999
    if zcr_cv >= 0.04:
        return False

    # Criterion 3: low crest factor (< 6 dB)
    avg_rms = sum(rms_values) / len(rms_values)
    avg_peak = sum(peak_values) / len(peak_values)
    if avg_rms <= 0:
        return False
    crest = avg_peak / avg_rms
    crest_db = 20 * math.log10(crest) if crest > 0 else 0
    if crest_db >= 6:
        return False

    return True


async def detect_ltc_channels(filepath: str, audio_streams_json: str) -> list[int]:
    """Public API: detect LTC channels in a media file.

    Used by analyzer.py to exclude LTC from volume analysis.
    Returns list of logical channel indices that carry LTC.

    LTC is always recorded on the left channel (ch0) in our footage,
    so we only check ch_in_stream == 0 to avoid false positives.
    """
    try:
        streams = json.loads(audio_streams_json) if audio_streams_json else []
    except (json.JSONDecodeError, TypeError):
        streams = []

    channel_map = _build_channel_map(streams)
    if not channel_map:
        return []

    ltc = []
    for entry in channel_map:
        # LTC is always on the left channel (ch0 within its stream)
        if entry["ch_in_stream"] != 0:
            continue
        raw = await _extract_channel_pcm(filepath, entry, ANALYSIS_DURATION)
        samples = _parse_pcm(raw)
        if samples and _detect_ltc(samples):
            ltc.append(entry["logical"])

    return ltc


# ─── Channel Scoring ────────────────────────────────────────────────────────

def _score_channel(samples: tuple) -> dict:
    """Score a channel for speech quality (optimized for ASR/transcription).

    Returns dict with metrics + final score. Higher = better for transcription.

    Scoring priorities (clean signal > loud signal):
    1. NIVEAU  — signal entre -35 et -10 dB → 0 à +10 pts (proportionnel)
    2. SATURATION — peak > -1 dB → -30 pts (le plus pénalisant)
    3. DYNAMIQUE — variation naturelle de la parole → +5 pts
    4. CREST FACTOR — signal naturel vs compressé → +3 pts
    5. SILENCE — rms < -50 dB → -20 pts
    """
    num_samples = len(samples)
    if num_samples < SAMPLE_RATE:
        return {"score": -999, "rms_db": -999, "reason": "too_short"}

    # ── Per-window RMS analysis ──
    window_size = int(SAMPLE_RATE * WINDOW_DURATION)
    num_windows = num_samples // window_size
    if num_windows < 2:
        return {"score": -999, "rms_db": -999, "reason": "too_short"}

    window_rms = []
    for i in range(num_windows):
        start = i * window_size
        window = samples[start:start + window_size]
        mean_sq = sum(s * s for s in window) / len(window)
        rms = mean_sq ** 0.5
        window_rms.append(rms)

    # ── Global RMS (dB) ──
    global_mean_sq = sum(s * s for s in samples) / num_samples
    global_rms = global_mean_sq ** 0.5
    rms_db = 20 * math.log10(global_rms / REF_AMPLITUDE) if global_rms > 0 else -120

    # ── Silence check ──
    if rms_db < -60:
        return {"score": -200, "rms_db": rms_db, "reason": "silent"}

    # ── Dynamic range (dB) ──
    sorted_rms = sorted(window_rms)
    active_windows = [r for r in sorted_rms if r > 10]

    if len(active_windows) < 3:
        return {"score": -100, "rms_db": rms_db, "reason": "mostly_silent"}

    p10_idx = max(0, len(active_windows) // 10)
    p90_idx = min(len(active_windows) - 1, len(active_windows) * 9 // 10)
    p10_rms = active_windows[p10_idx]
    p90_rms = active_windows[p90_idx]

    if p10_rms > 0 and p90_rms > 0:
        dynamic_range_db = 20 * math.log10(p90_rms / p10_rms)
    else:
        dynamic_range_db = 0

    # ── Peak / Crest factor ──
    peak = max(abs(s) for s in samples)
    peak_db = 20 * math.log10(peak / REF_AMPLITUDE) if peak > 0 else -120
    crest_factor_db = peak_db - rms_db

    # ── Clipping detection ──
    clip_threshold = int(REF_AMPLITUDE * 0.98)
    clipped_samples = sum(1 for s in samples if abs(s) >= clip_threshold)
    clip_ratio = clipped_samples / num_samples

    # ═══ SCORING ═══
    score = 0

    # 1. NIVEAU — rms entre -35 et -10 dB donne 0 à +10 pts (proportionnel)
    level_clamped = max(-40, min(-10, rms_db))
    score += ((level_clamped + 40) / 30) * 10

    # 2. SATURATION — peak proche du plafond numérique = distorsion
    if peak_db > -1:
        score -= 30
    elif peak_db > -3:
        score -= 10

    if clip_ratio > 0.01:
        score -= 30
    elif clip_ratio > 0.001:
        score -= 15
    elif clip_ratio > 0.0001:
        score -= 5

    # 3. DYNAMIQUE — variation naturelle de la parole
    if 8 <= dynamic_range_db <= 30:
        score += 5
    elif dynamic_range_db < 3:
        score -= 10

    # 4. CREST FACTOR — signal naturel vs compressé (tolérant pour action cams)
    if 3 <= crest_factor_db <= 16:
        score += 3
    elif crest_factor_db < 1:
        score -= 5

    # 5. SILENCE — signal très faible
    if rms_db < -50:
        score -= 20

    return {
        "score": round(score, 1),
        "rms_db": round(rms_db, 1),
        "peak_db": round(peak_db, 1),
        "dynamic_range_db": round(dynamic_range_db, 1),
        "crest_factor_db": round(crest_factor_db, 1),
        "clip_ratio": round(clip_ratio, 4),
        "active_windows": len(active_windows),
        "total_windows": num_windows,
        "reason": "ok",
    }


# ─── Main extraction ────────────────────────────────────────────────────────

async def analyze_channels(filepath: str, audio_streams_json: str) -> dict:
    """Analyze all channels and return best channel index + scores.

    Returns {best_channel, channel_scores[], ltc_channels[], channel_map[], total_channels}.
    """
    try:
        streams = json.loads(audio_streams_json) if audio_streams_json else []
    except (json.JSONDecodeError, TypeError):
        streams = []

    channel_map = _build_channel_map(streams)
    if not channel_map:
        raise ValueError("No audio channels found")

    total_channels = len(channel_map)

    # Step 1: Extract PCM for all logical channels
    channel_data = []
    for entry in channel_map:
        raw = await _extract_channel_pcm(filepath, entry, ANALYSIS_DURATION)
        samples = _parse_pcm(raw)
        channel_data.append(samples)

    # Step 2: Detect LTC channels (only check left/ch0 within each stream)
    ltc_channels = []
    for i, samples in enumerate(channel_data):
        if channel_map[i]["ch_in_stream"] != 0:
            continue
        if samples and _detect_ltc(samples):
            ltc_channels.append(i)
            entry = channel_map[i]
            log.info(
                f"LTC detected on logical ch{i} "
                f"(stream {entry['audio_stream']}, ch {entry['ch_in_stream']}): "
                f"{Path(filepath).name}"
            )

    # Step 3: Score non-LTC channels
    channel_scores = []
    for i, samples in enumerate(channel_data):
        entry = channel_map[i]
        label = f"stream{entry['audio_stream']}"
        if entry["stream_channels"] > 1:
            label += f".ch{entry['ch_in_stream']}"

        if i in ltc_channels:
            channel_scores.append({
                "channel": i, "label": label,
                "score": -999, "rms_db": 0, "reason": "ltc",
            })
            continue

        if not samples:
            channel_scores.append({
                "channel": i, "label": label,
                "score": -999, "rms_db": -999, "reason": "no_data",
            })
            continue

        metrics = _score_channel(samples)
        metrics["channel"] = i
        metrics["label"] = label
        channel_scores.append(metrics)

    # Step 4: Pick best
    usable = [s for s in channel_scores if s["reason"] not in ("ltc", "no_data")]
    if not usable:
        # All channels are LTC or no_data (e.g. very short file)
        # Fallback: pick first non-LTC channel if any, otherwise first channel
        non_ltc = [s for s in channel_scores if s["reason"] != "ltc"]
        if non_ltc:
            best = non_ltc[0]
            log.warning(f"No scorable channels for {Path(filepath).name}, "
                        f"falling back to ch{best['channel']} (short file?)")
        else:
            raise ValueError("No usable audio channels (all LTC)")

        return {
            "best_channel": best["channel"],
            "channel_scores": channel_scores,
            "ltc_channels": ltc_channels,
            "channel_map": [dict(e) for e in channel_map],
            "total_channels": total_channels,
        }

    best = max(usable, key=lambda s: s["score"])

    return {
        "best_channel": best["channel"],
        "channel_scores": channel_scores,
        "ltc_channels": ltc_channels,
        "channel_map": [dict(e) for e in channel_map],
        "total_channels": total_channels,
    }


def _build_extract_cmd(filepath: str, ch_map_entry: dict,
                        sample_rate: int, compression: int,
                        out_path: str) -> list[str]:
    """Build the FFmpeg command to extract a single logical channel to FLAC."""
    a_stream = ch_map_entry["audio_stream"]
    ch_in = ch_map_entry["ch_in_stream"]
    stream_channels = ch_map_entry["stream_channels"]

    cmd = [
        "ffmpeg", "-v", "warning",
        "-i", filepath,
        "-map", f"0:a:{a_stream}",
        "-vn",
    ]

    if stream_channels > 1:
        # Multi-channel stream: isolate the target channel + resample
        cmd += ["-af", f"pan=mono|c0=c{ch_in},aresample={sample_rate}"]
    else:
        # Mono stream: just resample
        cmd += ["-af", f"aresample={sample_rate}"]

    cmd += [
        "-ac", "1",
        "-c:a", "flac",
        "-compression_level", str(compression),
        "-y",
        out_path,
    ]
    return cmd


async def extract_file(file_id: int, filepath: str, rel_path: str,
                       audio_streams_json: str) -> dict:
    """Extract the best audio channel from a video file to FLAC.

    1. Analyze all channels (LTC detection + quality scoring)
    2. Extract only the best channel as mono FLAC
    """
    cfg = config.load()
    lrt_root = Path(cfg["paths"]["lrt_root"])

    sample_rate = cfg["extract"]["sample_rate"]
    compression = cfg["extract"].get("compression_level", 5)

    # Build output path (mirror structure)
    rel_parts = Path(rel_path).parts
    if rel_parts[0].upper() in ("RUSHES", "SOUNDS", "PARTICIPANTS"):
        out_rel = Path("EXTRACT") / Path(*rel_parts[1:])
    else:
        out_rel = Path("EXTRACT") / Path(*rel_parts)
    out_path = lrt_root / out_rel.with_suffix(".flac")
    out_path.parent.mkdir(parents=True, exist_ok=True)

    # Analyze channels
    analysis = await analyze_channels(filepath, audio_streams_json)
    best_ch = analysis["best_channel"]
    scores = analysis["channel_scores"]
    ltc_chs = analysis["ltc_channels"]
    ch_map = analysis["channel_map"]

    best_score = next(s for s in scores if s["channel"] == best_ch)
    best_entry = ch_map[best_ch]
    log.info(
        f"Channel analysis {Path(rel_path).name}: "
        f"{analysis['total_channels']}ch across {len(set(e['audio_stream'] for e in ch_map))} streams, "
        f"LTC={ltc_chs or 'none'}, "
        f"best=ch{best_ch} ({best_score.get('label','?')}) "
        f"(score={best_score['score']}, rms={best_score.get('rms_db','?')}dB, "
        f"DR={best_score.get('dynamic_range_db','?')}dB, "
        f"crest={best_score.get('crest_factor_db','?')}dB)"
    )

    # Delete existing extract if re-extracting
    if out_path.exists():
        out_path.unlink()

    # Extract best channel using correct stream mapping
    cmd = _build_extract_cmd(filepath, best_entry, sample_rate, compression,
                              str(out_path))

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    _, stderr = await proc.communicate()

    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg failed: {stderr.decode()[:500]}")

    size = out_path.stat().st_size
    return {
        "path": str(out_rel.with_suffix(".flac")),
        "size": size,
        "ltc_channels": ltc_chs,
        "best_channel": best_ch,
        "channel_scores": scores,
    }


async def run(file_ids: list[int] | None = None):
    """Run extraction on selected files (or all pending)."""
    global _running, _progress

    if _running:
        log.warning("Extractor already running")
        return

    _running = True
    _progress = {"total": 0, "done": 0, "current": "", "errors": []}

    try:
        cfg = config.load()
        lrt_root = Path(cfg["paths"]["lrt_root"])
        workers = cfg["extract"].get("parallel_workers", 4)

        with db.get_db() as conn:
            if file_ids:
                placeholders = ",".join("?" * len(file_ids))
                rows = conn.execute(f"""
                    SELECT id, rel_path, audio_streams_json
                    FROM files
                    WHERE id IN ({placeholders})
                      AND status_index = 'done'
                      AND audio_channels > 0
                    ORDER BY shoot_date, operator
                """, file_ids).fetchall()
            else:
                rows = conn.execute("""
                    SELECT id, rel_path, audio_streams_json
                    FROM files
                    WHERE status_index = 'done'
                      AND status_extract = 'pending'
                      AND audio_channels > 0
                    ORDER BY shoot_date, operator
                """).fetchall()

        files = [dict(r) for r in rows]
        _progress["total"] = len(files)
        log.info(f"Extracting audio from {len(files)} files ({workers} workers)")

        # Process with semaphore for parallelism
        sem = asyncio.Semaphore(workers)

        async def process_one(f):
            async with sem:
                fid = f["id"]
                rel = f["rel_path"]
                filepath = str(lrt_root / rel)
                _progress["current"] = rel

                try:
                    result = await extract_file(
                        fid, filepath, rel, f["audio_streams_json"]
                    )

                    # Store channel analysis as JSON for future reference
                    scores_json = json.dumps(result["channel_scores"])

                    with db.get_db() as conn:
                        conn.execute("""
                            UPDATE files SET
                                status_extract = 'done',
                                extract_path = ?,
                                extract_format = 'flac',
                                extract_size_bytes = ?,
                                has_ltc = ?,
                                extract_best_channel = ?,
                                extract_channel_scores = ?,
                                extracted_at = datetime('now')
                            WHERE id = ?
                        """, (
                            result["path"],
                            result["size"],
                            1 if result["ltc_channels"] else 0,
                            result["best_channel"],
                            scores_json,
                            fid,
                        ))

                    log.info(
                        f"Extracted: {Path(rel).name} "
                        f"→ ch{result['best_channel']} "
                        f"({result['size'] // 1024}KB)"
                        f"{' [LTC ch ' + ','.join(map(str, result['ltc_channels'])) + ' excluded]' if result['ltc_channels'] else ''}"
                    )

                except Exception as e:
                    log.error(f"Extract error {Path(rel).name}: {e}")
                    _progress["errors"].append(f"{Path(rel).name}: {e}")
                    with db.get_db() as conn:
                        conn.execute("""
                            UPDATE files SET status_extract = 'error', extracted_at = datetime('now')
                            WHERE id = ?
                        """, (fid,))

                _progress["done"] += 1

        # Launch all tasks (semaphore controls concurrency)
        tasks = [asyncio.create_task(process_one(f)) for f in files]
        await asyncio.gather(*tasks)

        log.info(f"Extraction complete: {_progress['done']}/{_progress['total']}")

    except Exception as e:
        log.error(f"Extractor fatal error: {e}")
        _progress["errors"].append(f"Fatal: {e}")
    finally:
        _running = False
        _progress["current"] = ""
