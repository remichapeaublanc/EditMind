"""Video proxy transcoding utilities for EditMind_v0.

Encapsulates all logic for proxy transcode via ffmpeg with Intel VAAPI hardware acceleration.
Handles complex audio processing (multi-stream, LTC extraction), speaker segment compilation,
and intelligent VAAPI mode selection based on camera and codec.

Core responsibilities:
  - Fetch file profiles from PostgreSQL with VAAPI mode inference
  - Convert source paths to proxy paths with standardized naming
  - Parse Pyannote diarization JSON and extract speaker segments with context
  - Build ffmpeg commands for both full-file and multi-segment transcodes
  - Apply intelligent hardware acceleration (full VAAPI, hybrid, or software-only)
"""

import json
import logging
import os
import subprocess
from pathlib import Path
from typing import Optional, List, Dict, Any

# Configure module logger
logger = logging.getLogger(__name__)

# Base paths for source and proxy files
LRT_BASE_PATH = "/lrt"
RUSHES_DIR = "RUSHES"
PROXIES_DIR = "PROXIES"
EXTRACT_DIR = "EXTRACT"

# VAAPI device path (Intel integrated GPU, renderD128 is typically the Intel device)
VAAPI_DEVICE = "/dev/dri/renderD128"

# Proxy encoding parameters
PROXY_VIDEO_WIDTH = 1280
PROXY_AUDIO_BITRATE = "128k"
PROXY_VIDEO_QP = 23  # H.264 quantization parameter (quality)

# Segment fusion parameters
SEGMENT_FUSION_GAP_S = 0.5  # Fuse segments closer than 0.5 seconds (same speaker, near-continuous speech)
SEGMENT_CONTEXT_DEFAULT_S = -0.1  # Negative padding: trim 100ms from edges to ensure we're inside speaker speech


def get_file_profile(conn, file_id: int) -> Dict[str, Any]:
    """Fetch file profile from database with VAAPI mode inference.

    Queries the files table to get codec, duration, camera, and audio metadata.
    Infers vaapi_mode based on camera type and video codec:
      - 'full': VAAPI decode + encode (supported for most codecs)
      - 'hybrid': Software decode + VAAPI encode (needed for H.264 10-bit cameras)

    Args:
        conn: Database connection wrapper (from db.get_db())
        file_id: ID of the file in the files table

    Returns:
        dict with keys: id, rel_path, extract_path, video_codec, audio_codec,
        audio_channels, audio_streams_json, has_ltc, extract_best_channel,
        camera, duration_s, vaapi_mode

    Raises:
        Exception: If file not found or database query fails
    """
    sql = """
        SELECT
            id, rel_path, extract_path, video_codec, audio_codec, audio_channels,
            audio_streams_json, has_ltc, extract_best_channel, camera, duration_s
        FROM files
        WHERE id = ?
    """
    result = conn.execute(sql, (file_id,)).fetchone()

    if result is None:
        raise ValueError(f"File ID {file_id} not found in database")

    profile = dict(result)

    # Infer VAAPI mode based on camera and codec
    # H.264 10-bit cameras require hybrid mode (software decode + VAAPI encode)
    h264_10bit_cameras = {"Ronin4D", "A7S3", "A7SIII", "A7M4"}
    camera = profile.get("camera", "").strip() or "unknown"

    if profile.get("video_codec", "").lower() == "h264" and camera in h264_10bit_cameras:
        profile["vaapi_mode"] = "hybrid"
    else:
        profile["vaapi_mode"] = "full"

    logger.debug(
        f"File {file_id} ({camera}): codec={profile.get('video_codec')}, "
        f"vaapi_mode={profile['vaapi_mode']}"
    )

    return profile


def proxy_path_for(rel_path: str) -> str:
    """Convert source rel_path to proxy path.

    Transform RUSHES/... paths to PROXIES/... with _proxy.mp4 suffix.

    Args:
        rel_path: Source path like 'RUSHES/2026-02-07/SANDRO/.../FX6_TIGRE4152.MXF'

    Returns:
        Proxy path like 'PROXIES/2026-02-07/SANDRO/.../FX6_TIGRE4152_proxy.mp4'

    Example:
        >>> proxy_path_for('RUSHES/2026-02-07/SANDRO/FX6_TIGRE4152.MXF')
        'PROXIES/2026-02-07/SANDRO/FX6_TIGRE4152_proxy.mp4'
    """
    # Replace RUSHES with PROXIES
    if rel_path.startswith("RUSHES/"):
        rel_path = rel_path.replace("RUSHES/", "PROXIES/", 1)
    else:
        # Fallback: add PROXIES/ prefix if not already there
        rel_path = f"PROXIES/{rel_path}"

    # Remove original extension and add _proxy.mp4
    path_obj = Path(rel_path)
    proxy_name = f"{path_obj.stem}_proxy.mp4"
    return str(path_obj.parent / proxy_name)


def proxy_exists(rel_path: str) -> bool:
    """Check if proxy file exists on disk.

    Args:
        rel_path: Source rel_path (will be converted to proxy path)

    Returns:
        True if proxy file exists at /lrt/{proxy_path_for(rel_path)}
    """
    proxy_rel = proxy_path_for(rel_path)
    proxy_full_path = Path(LRT_BASE_PATH) / proxy_rel
    exists = proxy_full_path.exists()
    logger.debug(f"Proxy check: {proxy_full_path} → {exists}")
    return exists


def get_speaker_segments(
    extract_path: str,
    speaker_label: str,
    context_s: float = SEGMENT_CONTEXT_DEFAULT_S,
) -> List[Dict[str, float]]:
    """Extract speaker segments from Pyannote diarization JSON.

    Reads the .diar.json file corresponding to the extract_path, extracts all
    segments for the given speaker_label, fuses close segments (gap < 0.5s),
    applies context padding (negative = trim into speech), and fuses overlapping groups.

    The .diar.json path is derived from extract_path:
      extract_path: EXTRACT/2026-02-06/.../FX6_TIGRE4079.flac
      .diar.json:  EXTRACT/2026-02-06/.../FX6_TIGRE4079.diar.json

    Args:
        extract_path: Path to the audio file (e.g., 'EXTRACT/2026-02-06/.../file.flac')
        speaker_label: Speaker label to extract (e.g., 'SPEAKER_00')
        context_s: Padding in seconds. Positive = expand, negative = trim into speech.
            Default -0.1s ensures we start inside the speaker's actual speech.

    Returns:
        List of {"start": float, "end": float} dicts representing fused segment groups,
        bounded by 0 and file duration. Returns empty list if speaker not found or
        if .diar.json doesn't exist.

    Raises:
        json.JSONDecodeError: If .diar.json is malformed
        KeyError: If .diar.json doesn't contain expected keys
    """
    # Construct .diar.json path
    extract_path_obj = Path(extract_path)
    diar_path = extract_path_obj.parent / f"{extract_path_obj.stem}.diar.json"
    diar_full_path = Path(LRT_BASE_PATH) / diar_path

    if not diar_full_path.exists():
        logger.warning(f"Diarization file not found: {diar_full_path}")
        return []

    try:
        with open(diar_full_path, "r") as f:
            diar_data = json.load(f)
    except (json.JSONDecodeError, OSError) as e:
        logger.error(f"Failed to read diarization file {diar_full_path}: {e}")
        return []

    # Extract segments for the target speaker
    segments = []
    if "segments" in diar_data:
        for seg in diar_data["segments"]:
            if seg.get("speaker") == speaker_label:
                segments.append((seg["start"], seg["end"]))

    if not segments:
        logger.debug(f"No segments found for speaker {speaker_label} in {diar_full_path}")
        return []

    # Sort segments by start time
    segments.sort()

    # Phase 1: Fuse segments closer than SEGMENT_FUSION_GAP_S
    fused_segments = []
    for start, end in segments:
        if fused_segments and start - fused_segments[-1][1] < SEGMENT_FUSION_GAP_S:
            # Extend the last segment
            fused_segments[-1] = (fused_segments[-1][0], end)
        else:
            fused_segments.append((start, end))

    # Phase 2: Apply context padding (can be negative to trim edges)
    # Negative context_s means we trim into the segment to ensure we're inside speech
    padded_segments = []
    for s, e in fused_segments:
        new_s = max(0, s - context_s)  # context_s < 0 → s increases (trims start)
        new_e = e + context_s          # context_s < 0 → e decreases (trims end)
        if new_e > new_s + 0.2:        # Keep segment only if > 200ms after trimming
            padded_segments.append((new_s, new_e))

    # Phase 3: Fuse overlapping padded groups (still needed for positive context)
    final_segments = []
    for start, end in padded_segments:
        if final_segments and start <= final_segments[-1][1]:
            # Overlap: extend the last segment
            final_segments[-1] = (final_segments[-1][0], max(final_segments[-1][1], end))
        else:
            final_segments.append((start, end))

    # Get file duration from diar_data (if available) to bound the segments
    file_duration = diar_data.get("duration_s", None)
    if file_duration:
        final_segments = [(s, min(e, file_duration)) for s, e in final_segments]

    # Convert to list of dicts
    result = [{"start": s, "end": e} for s, e in final_segments]
    logger.debug(
        f"Speaker {speaker_label} ({diar_full_path}): "
        f"extracted {len(segments)} raw segments → {len(result)} fused groups"
    )

    return result


def build_segment_ffmpeg_cmd(
    source_path: str,
    output_path: str,
    profile: Dict[str, Any],
    segments: List[Dict[str, float]],
) -> List[str]:
    """Build ffmpeg command for multi-segment transcoding with concatenation.

    Constructs a command with multiple input streams (one per segment) using -ss seek
    before -i for each segment. This enables keyframe-based seeking which is much faster
    than software-decode trim filters for long files.

    Architecture:
      - Multiple `-ss X -to Y -i source` inputs (one per segment)
      - Each input feeds through hwupload after scaling
      - Video streams concatenated: [0:v][1:v][2:v]...concat=n=N:v=1:a=0
      - Audio streams concatenated per stream: [I:a:J] for each input I and stream J
      - VAAPI encode using h264_vaapi

    VAAPI behavior:
      - Software decode via -ss seeking (fast keyframe-based seek)
      - hwupload converts to VAAPI surfaces before encode
      - h264_vaapi handles encoding on GPU

    Audio handling for multi-stream files (e.g., FX6 with 4 mono channels):
      - Each input has its own audio streams [I:a:0], [I:a:1], ..., [I:a:J]
      - All segments per stream are concatenated: concat=n=N:v=0:a=1[aoutJ]
      - LTC extraction (if applicable) duplicates left channel via pan filter

    Args:
        source_path: Full path to source file (e.g., '/lrt/RUSHES/2026-02-07/.../file.MXF')
        output_path: Full path to output proxy (e.g., '/lrt/PROXIES/2026-02-07/.../file_proxy.mp4')
        profile: File profile dict (from get_file_profile)
        segments: List of {"start": float, "end": float} dicts

    Returns:
        List of command arguments for subprocess.run() or similar

    Raises:
        ValueError: If segments list is empty or contains invalid data
    """
    if not segments:
        raise ValueError("Segments list is empty")

    # Ensure output directory exists
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    n_audio_streams = _count_audio_streams(profile)
    n_segments = len(segments)
    vaapi_mode = profile.get("vaapi_mode", "full")

    # Determine if we can use VAAPI hardware decode
    # 'full' = VAAPI decode works (HEVC, H.264 8-bit, etc.)
    # 'hybrid' = VAAPI decode fails (H.264 10-bit) → software decode only
    use_hw_decode = (vaapi_mode == "full")

    # Start building the command
    cmd = [
        "ffmpeg",
        "-vaapi_device",
        VAAPI_DEVICE,
    ]

    # Add multiple inputs with seek-before-input for fast keyframe seeking
    for seg_idx, seg in enumerate(segments):
        start = seg["start"]
        end = seg["end"]
        if use_hw_decode:
            # VAAPI hardware decode: frames come out as VAAPI surfaces
            cmd.extend([
                "-hwaccel", "vaapi",
                "-hwaccel_output_format", "vaapi",
                "-ss", str(start), "-to", str(end),
                "-i", source_path,
            ])
        else:
            # Software decode (H.264 10-bit cameras)
            cmd.extend(["-ss", str(start), "-to", str(end), "-i", source_path])

    # Build filter_complex for video and audio concatenation
    filter_parts = []

    # Video processing per input
    video_filter_inputs = []
    for seg_idx in range(n_segments):
        if use_hw_decode:
            # VAAPI surfaces → scale_vaapi → hwdownload to CPU for concat
            filter_parts.append(
                f"[{seg_idx}:v]scale_vaapi=w={PROXY_VIDEO_WIDTH}:h=-2:format=nv12,hwdownload,format=nv12[v{seg_idx}]"
            )
        else:
            # Software frames → scale in CPU
            filter_parts.append(
                f"[{seg_idx}:v]scale={PROXY_VIDEO_WIDTH}:-2,format=nv12[v{seg_idx}]"
            )
        video_filter_inputs.append(f"[v{seg_idx}]")

    # Video concat filter (always in CPU/software space)
    video_concat_str = "".join(video_filter_inputs)
    filter_parts.append(f"{video_concat_str}concat=n={n_segments}:v=1:a=0[vout]")

    # hwupload AFTER concat for VAAPI encoding
    filter_parts.append(f"[vout]hwupload[v_ready]")

    # Audio concatenation for each stream (if audio exists)
    audio_concat_filters = []
    if n_audio_streams > 0:
        for stream_idx in range(n_audio_streams):
            audio_filter_inputs = []
            for seg_idx in range(n_segments):
                # Reference audio stream from each input
                audio_filter_inputs.append(f"[{seg_idx}:a:{stream_idx}]")

            # Concat this audio stream across all segments
            audio_concat_str = "".join(audio_filter_inputs)
            filter_parts.append(
                f"{audio_concat_str}concat=n={n_segments}:v=0:a=1[aout{stream_idx}]"
            )
            audio_concat_filters.append(f"[aout{stream_idx}]")

            # Apply LTC extraction if needed (single audio stream only)
            # has_ltc is boolean; extract_best_channel is 0-indexed channel with best audio.
            # Check "is not None" because extract_best_channel=0 is valid (left channel best).
            if profile.get("has_ltc") and profile.get("extract_best_channel") is not None and n_audio_streams == 1:
                best_ch = profile["extract_best_channel"]
                filter_parts.append(
                    f"[aout{stream_idx}]pan=stereo|c0=c{best_ch}|c1=c{best_ch}[aout{stream_idx}_ltc]"
                )

    # Join filter parts into filter_complex
    filter_complex = ";".join(filter_parts)

    # Add filter_complex to command
    cmd.extend(["-filter_complex", filter_complex])

    # Video output
    cmd.extend(["-c:v", "h264_vaapi", "-qp", str(PROXY_VIDEO_QP)])
    cmd.extend(["-map", "[v_ready]"])

    # Audio output (if audio exists)
    if n_audio_streams > 0:
        for stream_idx in range(n_audio_streams):
            # Check if LTC was applied
            if profile.get("has_ltc") and profile.get("extract_best_channel") is not None and n_audio_streams == 1:
                cmd.extend(["-map", f"[aout{stream_idx}_ltc]"])
            else:
                cmd.extend(["-map", f"[aout{stream_idx}]"])
            cmd.extend(["-c:a", "aac", "-b:a", PROXY_AUDIO_BITRATE])
    else:
        # No audio
        cmd.append("-an")

    # MP4 output options
    cmd.extend(["-movflags", "+faststart", "-y", output_path])

    logger.debug(f"Segment ffmpeg command: {' '.join(cmd)}")

    return cmd


def build_full_proxy_cmd(
    source_path: str,
    output_path: str,
    profile: Dict[str, Any],
) -> List[str]:
    """Build ffmpeg command for full-file transcoding with VAAPI acceleration.

    Constructs a command to transcode an entire source file to a proxy MP4.
    Uses intelligent VAAPI mode selection:
      - 'full': VAAPI decode + VAAPI encode (Intel iGPU handles both)
      - 'hybrid': Software decode + VAAPI encode (needed for H.264 10-bit)

    For H.264 10-bit files (Ronin4D, A7S3, A7SIII, A7M4), software decoding is
    required because VAAPI decode doesn't reliably handle 10-bit H.264 streams.

    Audio handling:
      - Multi-stream files (e.g., FX6 with 4 mono channels) are mapped as-is
      - LTC extraction (if has_ltc=1): duplicate left channel to both (stereo only)
      - All audio streams are encoded to AAC 128k

    Args:
        source_path: Full path to source file
        output_path: Full path to output proxy
        profile: File profile dict (from get_file_profile)

    Returns:
        List of command arguments for subprocess.run()

    Raises:
        ValueError: If profile is missing required keys
    """
    if not source_path or not output_path or not profile:
        raise ValueError("source_path, output_path, and profile are required")

    # Ensure output directory exists
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    n_audio_streams = _count_audio_streams(profile)
    vaapi_mode = profile.get("vaapi_mode", "full")

    # Start with ffmpeg and device initialization
    cmd = ["ffmpeg"]

    # Initialize VAAPI device for hwupload in hybrid mode
    if vaapi_mode == "hybrid":
        cmd.extend(["-vaapi_device", VAAPI_DEVICE])

    # Input file
    cmd.extend(["-i", source_path])

    # VAAPI acceleration setup (MUST be before -i for hwaccel flags)
    # For full VAAPI mode, we add hwaccel flags after input to simplify the command
    # Actually, hwaccel flags should go BEFORE -i for proper initialization
    # Rebuild command with correct order: ffmpeg [hwaccel flags] -i source [filters] [output]
    if vaapi_mode == "full":
        # Reorder: add hwaccel BEFORE input
        cmd = ["ffmpeg", "-hwaccel", "vaapi", "-hwaccel_device", VAAPI_DEVICE,
               "-hwaccel_output_format", "vaapi", "-i", source_path]

    # Build filter graph
    filter_parts = []

    # Video scaling
    if vaapi_mode == "full":
        # Full VAAPI: use scale_vaapi filter on VAAPI surfaces
        filter_parts.append(f"[0:v]scale_vaapi=w={PROXY_VIDEO_WIDTH}:h=-2:format=nv12[v_out]")
    else:
        # Hybrid or software: use scale + hwupload
        filter_parts.append(
            f"[0:v]scale={PROXY_VIDEO_WIDTH}:-2,format=nv12,hwupload[v_out]"
        )

    # Build filter complex string
    if filter_parts:
        filter_complex = ";".join(filter_parts)
        cmd.extend(["-filter_complex", filter_complex])

    # Video codec
    cmd.extend(["-c:v", "h264_vaapi", "-qp", str(PROXY_VIDEO_QP)])
    cmd.extend(["-map", "[v_out]"])

    # Audio codec mapping
    if n_audio_streams > 0:
        # Build audio filter parts for LTC extraction if needed
        audio_filter_parts = []

        if profile.get("has_ltc") and profile.get("extract_best_channel") is not None and n_audio_streams == 1:
            # Single stereo stream with LTC: duplicate best channel to both
            best_ch = profile["extract_best_channel"]
            audio_filter_parts.append(f"[0:a:0]pan=stereo|c0=c{best_ch}|c1=c{best_ch}[a_ltc]")

        # Map audio streams
        if audio_filter_parts:
            # If we have audio filters, build complete filter_complex
            filter_complex_str = ";".join(filter_parts + audio_filter_parts)
            # Replace the existing filter_complex in cmd
            if "-filter_complex" in cmd:
                idx = cmd.index("-filter_complex")
                cmd[idx + 1] = filter_complex_str
            else:
                cmd.extend(["-filter_complex", filter_complex_str])

            # Map the filtered audio
            cmd.extend(["-map", "[a_ltc]"])
        else:
            # Map audio streams as-is (no LTC extraction)
            for i in range(n_audio_streams):
                cmd.extend(["-map", f"0:a:{i}"])

        # Encode audio to AAC (one codec per stream)
        for _ in range(n_audio_streams):
            cmd.extend(["-c:a", "aac", "-b:a", PROXY_AUDIO_BITRATE])
    else:
        # No audio
        cmd.append("-an")

    # MP4 output
    cmd.extend(["-movflags", "+faststart", "-y", output_path])

    logger.debug(
        f"Full proxy ffmpeg command (mode={vaapi_mode}): {' '.join(cmd)}"
    )

    return cmd


def _count_audio_streams(profile: Dict[str, Any]) -> int:
    """Count the number of audio streams in a file profile.

    Parses audio_streams_json (JSON list of stream dicts) to count distinct
    audio streams. Falls back to intelligent inference from audio_channels if
    audio_streams_json is absent.

    The audio_channels field represents total number of channels, not streams.
    Inference logic:
      - audio_channels <= 2  : likely 1 stereo/mono stream
      - audio_channels == 4  : likely 4 mono streams (FX6-style)
      - audio_channels == 6  : likely 1 5.1 surround stream
      - otherwise            : default to 1 stream

    Args:
        profile: File profile dict with audio_streams_json and/or audio_channels

    Returns:
        Number of audio streams, or 0 if no audio
    """
    audio_streams_json = profile.get("audio_streams_json")
    audio_channels = profile.get("audio_channels")

    # Primary source: audio_streams_json (most reliable)
    if audio_streams_json:
        try:
            if isinstance(audio_streams_json, str):
                streams = json.loads(audio_streams_json)
            else:
                streams = audio_streams_json
            if isinstance(streams, list):
                return len(streams)
        except (json.JSONDecodeError, TypeError):
            pass

    # Fallback: infer from audio_channels
    if audio_channels:
        if audio_channels <= 2:
            # Mono or stereo = 1 stream
            return 1
        elif audio_channels == 4:
            # Likely FX6: 4 mono streams
            return 4
        elif audio_channels == 6:
            # 5.1 surround = 1 stream
            return 1
        else:
            # Unknown configuration: default to 1
            return 1

    return 0
