"""File indexer — scans RUSHES directory, extracts metadata via ffprobe, generates thumbnails."""

import asyncio
import json
import logging
import os
import re
import subprocess
from pathlib import Path

from core import config
from core import db

log = logging.getLogger("editmind.indexer")

# Video extensions to scan
VIDEO_EXTENSIONS = {".mp4", ".mov", ".mxf"}

# Card folder name pattern: {Name}_{Num}_{Camera}_{Operator}_{Date}
CARD_PATTERN = re.compile(
    r"^.+?_\d+_(?P<camera>[^_]+)_(?P<operator>[^_]+)_(?P<date>\d{4}-\d{2}-\d{2})$"
)

# Running state
_running = False
_progress = {"total": 0, "done": 0, "current": "", "errors": []}


def get_progress() -> dict:
    return {**_progress, "running": _running}


async def scan():
    """Scan RUSHES directory and index all video files."""
    global _running, _progress

    if _running:
        log.warning("Indexer already running")
        return

    _running = True
    _progress = {"total": 0, "done": 0, "current": "", "errors": []}

    try:
        cfg = config.load()
        lrt_root = Path(cfg["paths"]["lrt_root"])
        rushes_dir = lrt_root / cfg["paths"]["rushes_dir"]

        if not rushes_dir.exists():
            log.error(f"RUSHES directory not found: {rushes_dir}")
            _progress["errors"].append(f"Directory not found: {rushes_dir}")
            return

        # Collect all video files
        video_files = []
        for root, dirs, files in os.walk(rushes_dir):
            for f in files:
                if Path(f).suffix.upper() in {ext.upper() for ext in VIDEO_EXTENSIONS}:
                    video_files.append(Path(root) / f)

        _progress["total"] = len(video_files)
        log.info(f"Found {len(video_files)} video files to index")

        with db.get_db() as conn:
            for filepath in video_files:
                rel_path = str(filepath.relative_to(lrt_root))
                _progress["current"] = rel_path

                # Skip if already indexed
                existing = conn.execute(
                    "SELECT status_index FROM files WHERE rel_path = ?", (rel_path,)
                ).fetchone()
                if existing and existing["status_index"] == "done":
                    _progress["done"] += 1
                    continue

                try:
                    # Parse folder structure for metadata
                    meta = _parse_path(filepath, rushes_dir)

                    # Run ffprobe
                    probe = await _ffprobe(filepath)

                    # Generate thumbnail
                    thumb_rel = await _generate_thumbnail(filepath, rel_path, lrt_root)

                    # Insert or update
                    conn.execute("""
                        INSERT INTO files (
                            rel_path, filename, extension,
                            source_dir, shoot_date, operator, card_name, camera,
                            duration_s, file_size_bytes,
                            video_codec, video_resolution, video_fps,
                            audio_codec, audio_channels, audio_sample_rate,
                            audio_streams_json, has_ltc, creation_time,
                            thumbnail_path, status_index, indexed_at
                        ) VALUES (
                            ?, ?, ?,
                            ?, ?, ?, ?, ?,
                            ?, ?,
                            ?, ?, ?,
                            ?, ?, ?,
                            ?, ?, ?,
                            ?, 'done', datetime('now')
                        )
                        ON CONFLICT(rel_path) DO UPDATE SET
                            duration_s=excluded.duration_s,
                            file_size_bytes=excluded.file_size_bytes,
                            video_codec=excluded.video_codec,
                            video_resolution=excluded.video_resolution,
                            video_fps=excluded.video_fps,
                            audio_codec=excluded.audio_codec,
                            audio_channels=excluded.audio_channels,
                            audio_sample_rate=excluded.audio_sample_rate,
                            audio_streams_json=excluded.audio_streams_json,
                            has_ltc=excluded.has_ltc,
                            creation_time=excluded.creation_time,
                            thumbnail_path=excluded.thumbnail_path,
                            status_index='done',
                            indexed_at=datetime('now')
                    """, (
                        rel_path, filepath.name, filepath.suffix.lower(),
                        meta["source_dir"], meta["shoot_date"], meta["operator"],
                        meta["card_name"], meta["camera"],
                        probe["duration"], probe["file_size"],
                        probe["video_codec"], probe["video_resolution"], probe["video_fps"],
                        probe["audio_codec"], probe["audio_channels"], probe["audio_sample_rate"],
                        json.dumps(probe["audio_streams"]), probe["has_ltc"], probe["creation_time"],
                        thumb_rel,
                    ))
                    conn.commit()

                except Exception as e:
                    log.error(f"Error indexing {rel_path}: {e}")
                    _progress["errors"].append(f"{filepath.name}: {e}")
                    # Mark as error in DB
                    conn.execute("""
                        INSERT INTO files (rel_path, filename, extension, source_dir,
                                          shoot_date, operator, card_name, camera,
                                          status_index, indexed_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'error', datetime('now'))
                        ON CONFLICT(rel_path) DO UPDATE SET
                            status_index='error', indexed_at=datetime('now')
                    """, (
                        rel_path, filepath.name, filepath.suffix.lower(),
                        meta.get("source_dir", "RUSHES"), meta.get("shoot_date"),
                        meta.get("operator"), meta.get("card_name"), meta.get("camera"),
                    ))
                    conn.commit()

                _progress["done"] += 1

                # Yield control periodically
                if _progress["done"] % 10 == 0:
                    await asyncio.sleep(0)

        log.info(f"Indexing complete: {_progress['done']}/{_progress['total']} files")

    except Exception as e:
        log.error(f"Indexer fatal error: {e}")
        _progress["errors"].append(f"Fatal: {e}")
    finally:
        _running = False
        _progress["current"] = ""


def _parse_path(filepath: Path, rushes_dir: Path) -> dict:
    """Parse metadata from the file's position in the folder hierarchy.

    Expected structures:
      RUSHES/{date}/{operator}/{card_folder}/.../{file}   — standard
      RUSHES/{date}/{operator}/{file}                     — loose files
      RUSHES/PARTICIPANTS/.../{file}                      — special folder
    """
    try:
        rel = filepath.relative_to(rushes_dir)
    except ValueError:
        return {"source_dir": "RUSHES", "shoot_date": None, "operator": None,
                "card_name": None, "camera": None}

    parts = rel.parts
    result = {"source_dir": "RUSHES", "shoot_date": None, "operator": None,
              "card_name": None, "camera": None}

    if len(parts) < 2:
        return result

    # First level: date or special folder (e.g. PARTICIPANTS)
    first = parts[0]
    if re.match(r"\d{4}-\d{2}-\d{2}", first):
        result["shoot_date"] = first
    elif first.upper() == "PARTICIPANTS":
        # PARTICIPANTS/{participant}/{card_folder}/.../{file}
        # or PARTICIPANTS/{special_folder}/{file}  (loose files)
        if len(parts) >= 2:
            result["operator"] = parts[1]
        if len(parts) >= 4:
            card_folder = parts[2]
            result["card_name"] = card_folder
            m = CARD_PATTERN.match(card_folder)
            if m:
                result["camera"] = m.group("camera")
                result["shoot_date"] = m.group("date")
            else:
                result["camera"] = "Inconnu"
        else:
            result["camera"] = "Inconnu"
        return result
    else:
        result["shoot_date"] = first
        return result

    # Second level: operator
    if len(parts) >= 2:
        result["operator"] = parts[1]

    # Third level: card folder (or the file itself if loose)
    if len(parts) >= 4:
        # File is inside a card folder (possibly nested deeper)
        card_folder = parts[2]
        result["card_name"] = card_folder
        # Try to parse camera from card folder name
        m = CARD_PATTERN.match(card_folder)
        if m:
            result["camera"] = m.group("camera")
    # else: loose file at operator level, no card info

    return result


async def _ffprobe(filepath: Path) -> dict:
    """Run ffprobe and extract relevant metadata."""
    cmd = [
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        str(filepath)
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    stdout, stderr = await proc.communicate()

    result = {
        "duration": None, "file_size": None,
        "video_codec": None, "video_resolution": None, "video_fps": None,
        "audio_codec": None, "audio_channels": None, "audio_sample_rate": None,
        "audio_streams": [], "has_ltc": 0, "creation_time": None,
    }

    if proc.returncode != 0:
        log.warning(f"ffprobe failed for {filepath.name}: {stderr.decode()[:200]}")
        result["file_size"] = filepath.stat().st_size
        return result

    data = json.loads(stdout)

    # Format info
    fmt = data.get("format", {})
    result["duration"] = float(fmt["duration"]) if "duration" in fmt else None
    result["file_size"] = int(fmt.get("size", filepath.stat().st_size))
    tags = fmt.get("tags", {})
    result["creation_time"] = tags.get("creation_time", tags.get("com.apple.quicktime.creationdate"))

    # Streams
    video_stream = None
    audio_streams = []

    for stream in data.get("streams", []):
        codec_type = stream.get("codec_type")

        if codec_type == "video" and video_stream is None:
            video_stream = stream
            result["video_codec"] = stream.get("codec_name")
            w = stream.get("width")
            h = stream.get("height")
            if w and h:
                result["video_resolution"] = f"{w}x{h}"
            # Parse FPS from r_frame_rate (e.g. "25/1" or "30000/1001")
            rfr = stream.get("r_frame_rate", "")
            if "/" in rfr:
                num, den = rfr.split("/")
                try:
                    result["video_fps"] = round(int(num) / int(den), 3)
                except (ValueError, ZeroDivisionError):
                    pass

        elif codec_type == "audio":
            stream_info = {
                "index": stream.get("index"),
                "codec": stream.get("codec_name"),
                "channels": stream.get("channels", 0),
                "sample_rate": stream.get("sample_rate"),
                "channel_layout": stream.get("channel_layout", ""),
            }
            audio_streams.append(stream_info)

    result["audio_streams"] = audio_streams

    if audio_streams:
        # Use first audio stream for summary fields
        first = audio_streams[0]
        result["audio_codec"] = first["codec"]
        result["audio_channels"] = sum(s["channels"] for s in audio_streams)
        result["audio_sample_rate"] = int(first["sample_rate"]) if first["sample_rate"] else None

    # Note: LTC detection is deferred to the extractor module,
    # where actual audio signal analysis is performed per-channel.
    # tmcd/rtmd data streams are container timecode metadata, not LTC audio.

    return result


async def _generate_thumbnail(filepath: Path, rel_path: str, lrt_root: Path) -> str | None:
    """Generate a JPEG thumbnail at ~10s into the video."""
    # Store thumbnails in a flat structure using hash of rel_path
    thumb_dir = Path("/data/thumbnails")
    thumb_dir.mkdir(parents=True, exist_ok=True)

    # Create a safe filename from rel_path
    safe_name = rel_path.replace("/", "_").replace(" ", "_")
    # Truncate if too long, keep extension-like suffix
    if len(safe_name) > 200:
        safe_name = safe_name[:200]
    thumb_filename = Path(safe_name).stem + ".jpg"
    thumb_path = thumb_dir / thumb_filename

    if thumb_path.exists():
        return f"thumbnails/{thumb_filename}"

    cmd = [
        "ffmpeg", "-v", "quiet",
        "-ss", "10",               # Seek to 10s
        "-i", str(filepath),
        "-vframes", "1",           # Extract 1 frame
        "-vf", "scale=320:-1",     # 320px wide, keep aspect ratio
        "-q:v", "5",               # JPEG quality (2-31, lower=better)
        "-y",                      # Overwrite
        str(thumb_path)
    ]

    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
    )
    await proc.communicate()

    if proc.returncode != 0 or not thumb_path.exists():
        # Try at 1s for very short clips
        cmd[2] = "1"
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        await proc.communicate()

    if thumb_path.exists():
        return f"thumbnails/{thumb_filename}"

    log.warning(f"Thumbnail generation failed for {filepath.name}")
    return None
