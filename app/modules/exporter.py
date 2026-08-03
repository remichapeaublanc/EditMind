"""Export module — generates transcription exports in multiple formats.

Formats:
  - md_llm:     Markdown optimized for LLM analysis (context, sentiment, confidence, speaker IDs)
  - md_full:    Markdown with metadata + summary + full transcription (enriched)
  - md_summary: Markdown with metadata + summary only (no transcription detail)
  - md_digest:  Condensed Markdown table, one line per file
  - json:       Structured JSON export
  - csv:        CSV table (one row per file or per utterance)
  - srt:        Grouped SRT subtitle files (zip)

Modes:
  - single: All files merged into one export file
  - multi:  One file per rush, all packed into a ZIP archive
"""

import csv
import io
import json
import logging
import zipfile
from collections import Counter
from pathlib import Path

from core import config
from core import db

log = logging.getLogger("editmind_legacy.exporter")

PRIORITY_LABELS = {1: "P1", 2: "P2", 3: "P3", 4: "P4", 5: "P5"}

# ---------------------------------------------------------------------------
# Confidence thresholds — adapted to Gladia reality (mean ~0.677)
# ---------------------------------------------------------------------------
CONFIDENCE_DISPLAY_THRESHOLD = 0.85  # show annotation if conf < 85%
CONFIDENCE_LOW_THRESHOLD     = 0.50  # add warning if conf < 50%
CONFIDENCE_EXCLUDE_THRESHOLD = 0.35  # exclude from md_llm if conf < 35%

# ---------------------------------------------------------------------------
# MD LLM configuration
# ---------------------------------------------------------------------------
MD_LLM_MAX_FILES = 25
MD_LLM_TOKEN_WARNING = 600_000

# ---------------------------------------------------------------------------
# Emotion labels — French translation (Gladia emotion vocabulary)
# ---------------------------------------------------------------------------
EMOTION_LABELS_FR = {
    'contentment':       'contentement',
    'triumph':           'triomphe',
    'confusion':         'confusion',
    'amusement':         'amusement',
    'fear':              'peur',
    'disappointment':    'deception',
    'disgust':           'degout',
    'awe':               'emerveillement',
    'elation':           'joie intense',
    'relief':            'soulagement',
    'sadness':           'tristesse',
    'distress':          'detresse',
    'positive_surprise': 'surprise positive',
    'negative_surprise': 'surprise negative',
    'interest':          'interet',
    'embarrassment':     'gene',
    'ecstatic':          'extase',
    'anger':             'colere',
    'contempt':          'mepris',
    'sympathy':          'sympathie',
    'desire':            'desir',
    'neutral':           'neutre',
    'joy':               'joie',
}

SENTIMENT_EMOJI = {
    'positive': '+',
    'negative': '-',
    'neutral':  None,   # don't display
    'mixed':    '~',
}


# ===================================================================
# Formatting helpers
# ===================================================================

def _fmt_tc(seconds):
    """Format seconds as HH:MM:SS."""
    if seconds is None:
        return "00:00:00"
    s = int(seconds)
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


def _fmt_duration(seconds):
    """Format duration as Xh XXm or Xm XXs."""
    if not seconds:
        return "0s"
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h}h{m:02d}m"
    if m > 0:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def _estimate_tokens(text):
    """Rough token estimate: ~4 chars per token for French text."""
    return len(text) // 4


def _speaker_label(speaker_int):
    """Convert Gladia speaker int to readable label."""
    return f"speaker_{speaker_int}"


def _ms_to_timestamp(ms):
    """Convert milliseconds to HH:MM:SS."""
    s = int(ms) // 1000
    return f"{s // 3600:02d}:{(s % 3600) // 60:02d}:{s % 60:02d}"


# ===================================================================
# Project context
# ===================================================================

_project_context_cache = None


def _load_project_context():
    """Load PROJECT_CONTEXT.md content (cached).

    Priority: /data/ (writable, editable via UI) > /app/ (read-only mount) > relative paths.
    """
    global _project_context_cache
    if _project_context_cache is not None:
        return _project_context_cache

    for path in [
        Path("/data/PROJECT_CONTEXT.md"),
        Path("/app/PROJECT_CONTEXT.md"),
        Path(__file__).parent.parent / "PROJECT_CONTEXT.md",
        Path(__file__).parent.parent.parent / "PROJECT_CONTEXT.md",
    ]:
        if path.exists():
            _project_context_cache = path.read_text(encoding="utf-8")
            return _project_context_cache
    _project_context_cache = ""
    return ""


# ===================================================================
# Gladia JSON extraction
# ===================================================================

def _load_transcript_data(transcript_path, lrt_root):
    """Load full Gladia JSON result for a file."""
    json_path = lrt_root / transcript_path
    if not json_path.exists():
        return None
    with open(json_path, "r", encoding="utf-8") as fp:
        return json.load(fp)


def _extract_gladia_fields(data):
    """Extract useful fields from Gladia result JSON."""
    result = data.get("result", {})
    transcription = result.get("transcription", {})
    metadata = result.get("metadata", {})

    # Summary — filter hallucinated Gladia summaries on empty transcripts
    summarization = result.get("summarization", {})
    summary = ""
    if summarization.get("success") and not summarization.get("is_empty"):
        raw = summarization.get("results", "")
        _garbage = ("a summary", "summary should", "in english", "encouraging message")
        if raw and not any(g in raw.lower() for g in _garbage):
            summary = raw

    utterances = transcription.get("utterances", [])

    # Sentiment — flat list of {text, sentiment, emotion, start, end, speaker}
    sentiment_obj = result.get("sentiment_analysis", {})
    sentiment_results = []
    if sentiment_obj.get("success") and not sentiment_obj.get("is_empty"):
        sentiment_results = sentiment_obj.get("results", [])

    speakers = set()
    for u in utterances:
        if u.get("speaker") is not None:
            speakers.add(u["speaker"])

    return {
        "full_transcript": transcription.get("full_transcript", ""),
        "summary": summary,
        "utterances": utterances,
        "sentiment": sentiment_results,
        "speakers": sorted(speakers),
        "speaker_count": len(speakers),
        "languages": transcription.get("languages", []),
        "audio_duration": metadata.get("audio_duration"),
    }


# ===================================================================
# Enrichment utility functions
# ===================================================================

def _compute_utterance_confidence(utterance):
    """
    Compute utterance confidence.
    Uses mean of words[].confidence if available and non-trivial
    (not all zeros), else falls back to utterance.confidence.
    """
    words = utterance.get('words', [])
    if words:
        word_confs = [w.get('confidence', 0) for w in words]
        avg = sum(word_confs) / len(word_confs)
        # If all words are at 0, fallback to utterance.confidence
        if avg > 0:
            return round(avg, 4)
    return utterance.get('confidence', 0)


def _match_sentiment(utterance, sentiment_results):
    """
    Find the best-overlapping sentiment segment for an utterance.
    Returns the full sentiment dict or None.
    """
    if not sentiment_results:
        return None
    u_start = utterance.get('start', 0)
    u_end = utterance.get('end', 0)
    best = None
    best_overlap = 0
    for s in sentiment_results:
        s_start = s.get('start', 0)
        s_end = s.get('end', 0)
        overlap = min(u_end, s_end) - max(u_start, s_start)
        if overlap > best_overlap:
            best_overlap = overlap
            best = s
    return best if best_overlap > 0 else None


def _compute_sentiment_summary(sentiment_results):
    """
    Compute global sentiment distribution for a file.
    Returns dict with pcts, dominant_sentiment, dominant_emotion, score.
    Returns None if no results.
    """
    if not sentiment_results:
        return None
    sentiments = Counter(s.get('sentiment', 'neutral') for s in sentiment_results)
    emotions = Counter(
        s.get('emotion', 'neutral') for s in sentiment_results
        if s.get('emotion') and s['emotion'] != 'neutral'
    )
    total = sum(sentiments.values())
    if total == 0:
        return None
    pos = sentiments.get('positive', 0)
    neg = sentiments.get('negative', 0)
    neu = sentiments.get('neutral', 0)
    mix = sentiments.get('mixed', 0)
    dominant_emotion = emotions.most_common(1)[0][0] if emotions else None
    return {
        'positive_pct':       int(pos / total * 100),
        'negative_pct':       int(neg / total * 100),
        'neutral_pct':        int(neu / total * 100),
        'mixed_pct':          int(mix / total * 100),
        'dominant_sentiment':  sentiments.most_common(1)[0][0],
        'dominant_emotion':    dominant_emotion,
        'score':              round((pos - neg) / total, 2),
        'total':              total,
    }


# ===================================================================
# DB resolution functions
# ===================================================================

def _resolve_speakers_from_db(file_id, utterances):
    """
    Build speaker profiles for a file.
    Computes stats from utterances and looks up identities in claims.
    Returns dict keyed by speaker int.
    """
    # Compute stats per speaker
    stats = {}
    for u in utterances:
        sp = u.get('speaker', 0)
        if sp not in stats:
            stats[sp] = {'count': 0, 'duration': 0.0}
        stats[sp]['count'] += 1
        stats[sp]['duration'] += u.get('end', 0) - u.get('start', 0)

    # Lookup speaker identity claims
    claims_by_speaker = {}
    try:
        with db.get_db() as conn:
            rows = conn.execute("""
                SELECT c.value_text, c.value_ref_id, c.confidence,
                       c.value_json, c.status,
                       p.name as person_name, p.role as person_role,
                       p.bib_number
                FROM claims c
                LEFT JOIN persons p ON p.id = c.value_ref_id
                WHERE c.entity_type = 'file'
                  AND c.entity_id = ?
                  AND c.claim_type = 'speaker_identity'
                  AND c.status != 'rejected'
                ORDER BY
                  CASE c.status WHEN 'confirmed' THEN 0 ELSE 1 END,
                  c.confidence DESC
            """, (file_id,)).fetchall()

            for r in rows:
                # Extract speaker label from value_json
                vj = r.get("value_json")
                label = None
                if isinstance(vj, dict):
                    label = vj.get("speaker_label")
                elif isinstance(vj, str):
                    try:
                        parsed = json.loads(vj)
                        label = parsed.get("speaker_label")
                    except (json.JSONDecodeError, AttributeError):
                        pass
                if label and label not in claims_by_speaker:
                    claims_by_speaker[label] = r
    except Exception:
        pass

    # Build resolved dict
    resolved = {}
    for sp_int, s in stats.items():
        sp_label = _speaker_label(sp_int)
        claim = claims_by_speaker.get(sp_label)
        resolved[sp_int] = {
            'label': sp_label,
            'person_name': (claim['person_name']
                            if claim and claim.get('person_name') else None),
            'person_id': claim['value_ref_id'] if claim else None,
            'confidence': (float(claim['confidence'])
                           if claim and claim.get('confidence') is not None
                           else None),
            'utterance_count': s['count'],
            'duration_s': round(s['duration'], 1),
        }
    return resolved


_operator_cache = {}


def _resolve_operator_from_db(file_id):
    """Resolve camera operator identity from claims by file_id."""
    try:
        with db.get_db() as conn:
            row = conn.execute("""
                SELECT p.name, p.role, p.bib_number, p.description,
                       c.confidence
                FROM claims c
                JOIN persons p ON p.id = c.value_ref_id
                WHERE c.entity_type = 'file'
                  AND c.entity_id = ?
                  AND c.claim_type = 'camera_operator'
                  AND c.status != 'rejected'
                ORDER BY c.confidence DESC
                LIMIT 1
            """, (file_id,)).fetchone()
            return dict(row) if row else None
    except Exception:
        return None


def _resolve_operator_cached(file_id, operator):
    """Cached operator resolution (one DB query per distinct operator)."""
    if operator and operator in _operator_cache:
        return _operator_cache[operator]
    result = _resolve_operator_from_db(file_id)
    if operator:
        _operator_cache[operator] = result
    return result


# ===================================================================
# Query helpers
# ===================================================================

def query_files(file_ids=None, shoot_date=None, operator=None,
                camera=None, priority=None, search=None,
                language=None, min_speakers=None):
    """Query transcribed files matching filters."""
    where = ["status_transcribe = 'done'", "transcript_path IS NOT NULL"]
    params = []

    if file_ids:
        placeholders = ",".join("?" * len(file_ids))
        where.append(f"id IN ({placeholders})")
        params.extend(file_ids)
    if shoot_date:
        where.append("shoot_date = ?")
        params.append(shoot_date)
    if operator:
        where.append("operator = ?")
        params.append(operator)
    if camera:
        where.append("camera = ?")
        params.append(camera)
    if priority is not None:
        where.append("audio_priority = ?")
        params.append(priority)
    if language:
        where.append("transcript_language = ?")
        params.append(language)
    if min_speakers is not None and min_speakers > 0:
        where.append("speaker_count >= ?")
        params.append(min_speakers)
    if search:
        term = f"%{search.strip()}%"
        where.append("(filename ILIKE ? OR rel_path ILIKE ? OR transcript_preview ILIKE ?)")
        params.extend([term, term, term])

    where_clause = " AND ".join(where)

    with db.get_db() as conn:
        rows = conn.execute(f"""
            SELECT id, rel_path, filename, shoot_date, operator, card_name,
                   camera, duration_s, file_size_bytes, audio_priority,
                   transcript_path, subtitle_path, transcript_preview,
                   transcript_language, transcript_duration_s, speaker_count
            FROM files
            WHERE {where_clause}
            ORDER BY shoot_date, operator, rel_path
        """, params).fetchall()

    return [dict(r) for r in rows]


def export_summary(file_ids=None, **filters):
    """Return summary stats for an export selection."""
    files = query_files(file_ids=file_ids, **filters)
    total_duration = sum(f["duration_s"] or 0 for f in files)
    return {
        "count": len(files),
        "total_duration_s": total_duration,
        "total_duration_fmt": _fmt_duration(total_duration),
        "operators": sorted(set(f["operator"] for f in files if f["operator"])),
        "dates": sorted(set(f["shoot_date"] for f in files if f["shoot_date"])),
    }


# ===================================================================
# Enriched Markdown rendering
# ===================================================================

def _render_file_header_md(f, operator_info, speaker_resolved,
                           sentiment_summary, gladia_summary):
    """Render enriched header block for a file."""
    lines = []

    # Title with ID
    lines.append(f"# [ID:{f['id']}] {f['rel_path']}")
    lines.append("")

    # Metadata
    lines.append("## Metadonnees")
    prio = PRIORITY_LABELS.get(f.get("audio_priority"), "---")
    lines.append(f"- **Date :** {f.get('shoot_date') or '---'}")
    lines.append(f"- **Duree :** {_fmt_duration(f.get('duration_s'))}")
    lines.append(f"- **Camera :** {f.get('camera') or '---'}")
    lines.append(f"- **Langue :** {f.get('transcript_language') or '---'}")
    lines.append(f"- **Priorite :** {prio}")
    nb_speakers = (len(speaker_resolved) if speaker_resolved
                   else f.get('speaker_count', '---'))
    lines.append(f"- **Speakers :** {nb_speakers}")
    lines.append("")

    # Camera operator
    lines.append("## Operateur camera")
    if operator_info:
        lines.append(f"- **Nom :** {operator_info['name']}")
        lines.append(f"- **Role :** {operator_info['role']}")
        if operator_info.get('bib_number'):
            lines.append(f"- **Dossard :** {operator_info['bib_number']}")
        if operator_info['role'] == 'participant':
            lines.append(
                "- **Note :** GoPro embarquee --- "
                "l'operateur est aussi le sujet filme"
            )
        else:
            desc = operator_info.get('description', '')
            if desc:
                short_desc = desc.split('.')[0] + '.'
                lines.append(f"- **Note :** {short_desc}")
    else:
        op_name = f.get('operator', '---')
        lines.append(f"- **Identifiant :** {op_name}")
        if op_name in ("Rushes Pilotes Divers", "Whatsapp"):
            lines.append("- **Note :** Source collective, pas d'operateur unique identifie")
        else:
            lines.append("- **Role :** Non resolu en base")
    lines.append("")

    # Gladia summary
    if gladia_summary:
        lines.append("## Resume Gladia")
        lines.append(gladia_summary.strip())
        lines.append("")

    # Sentiment global
    if sentiment_summary:
        lines.append("## Sentiment global")
        score = sentiment_summary['score']
        tone = ("positif" if score > 0.15
                else "negatif" if score < -0.15
                else "neutre")
        parts = [f"positif {sentiment_summary['positive_pct']}%",
                 f"neutre {sentiment_summary['neutral_pct']}%",
                 f"negatif {sentiment_summary['negative_pct']}%"]
        if sentiment_summary['mixed_pct'] > 0:
            parts.append(f"mixte {sentiment_summary['mixed_pct']}%")
        lines.append(
            f"- **Ton :** {tone} (score {score:+.2f}) | "
            + " | ".join(parts)
        )
        if sentiment_summary.get('dominant_emotion'):
            em = sentiment_summary['dominant_emotion']
            em_fr = EMOTION_LABELS_FR.get(em, em)
            lines.append(f"- **Emotion dominante :** {em_fr}")
        lines.append("")

    # Speakers
    if speaker_resolved:
        lines.append("## Speakers")
        for sp_int in sorted(speaker_resolved.keys()):
            sp = speaker_resolved[sp_int]
            dur = _fmt_duration(sp['duration_s'])
            base = (f"- **speaker_{sp_int}** : "
                    f"{sp['utterance_count']} segments ({dur})")
            if sp['person_name']:
                conf_str = ""
                if sp['confidence'] is not None:
                    conf_str = f" --- confiance {int(sp['confidence'] * 100)}%"
                lines.append(f"{base} -> **{sp['person_name']}**{conf_str}")
            else:
                lines.append(f"{base} -> identite inconnue")
        lines.append("")

    lines.append("## Transcription")
    return "\n".join(lines)


def _render_utterance_md(utterance, sentiment_results, speaker_resolved):
    """Format a single utterance with enrichment annotations."""
    start_ms = int(utterance.get('start', 0) * 1000)
    end_ms = int(utterance.get('end', 0) * 1000)
    sp_int = utterance.get('speaker', 0)
    text = utterance.get('text', '').strip()

    # Confidence
    conf = _compute_utterance_confidence(utterance)

    # Sentiment
    sent_match = _match_sentiment(utterance, sentiment_results)
    sentiment = sent_match.get('sentiment') if sent_match else None
    emotion = sent_match.get('emotion') if sent_match else None

    # Speaker name if resolved
    sp_info = speaker_resolved.get(sp_int, {}) if speaker_resolved else {}
    if sp_info.get('person_name'):
        sp_display = f"**{sp_info['person_name']}** (speaker_{sp_int})"
    else:
        sp_display = f"**speaker_{sp_int}**"

    # Timestamp
    ts = f"[{_ms_to_timestamp(start_ms)} -> {_ms_to_timestamp(end_ms)}]"
    header = f"{ts} {sp_display}"

    # Confidence annotation (display if < 85%)
    if conf < CONFIDENCE_DISPLAY_THRESHOLD:
        header += f" | conf: {int(conf * 100)}%"

    # Sentiment marker (skip neutral)
    emoji = SENTIMENT_EMOJI.get(sentiment)
    if emoji:
        header += f" | [{emoji}]"
        # Precise emotion if available and not neutral
        if emotion and emotion != 'neutral':
            em_fr = EMOTION_LABELS_FR.get(emotion, emotion)
            header += f" {em_fr}"

    # Low confidence warning
    if conf < CONFIDENCE_LOW_THRESHOLD:
        header += " [!]"

    return f"{header}\n> {text}"


def _render_file_enriched_md(f, lrt_root, exclude_confidence_below=0.0):
    """
    Render one file as enriched Markdown.
    Used by md_full and md_llm formats.
    """
    # Load Gladia data
    gladia = None
    if f.get("transcript_path"):
        data = _load_transcript_data(f["transcript_path"], lrt_root)
        if data:
            gladia = _extract_gladia_fields(data)

    # Resolve operator (cached by operator string)
    operator_info = _resolve_operator_cached(f["id"], f.get("operator"))

    # Resolve speakers & sentiment
    speaker_resolved = None
    sentiment_summary = None
    sentiment_results = []
    gladia_summary = None

    if gladia:
        speaker_resolved = _resolve_speakers_from_db(f["id"], gladia["utterances"])
        sentiment_results = gladia["sentiment"]
        sentiment_summary = _compute_sentiment_summary(sentiment_results)
        gladia_summary = gladia["summary"]

    # Render header
    header = _render_file_header_md(
        f, operator_info, speaker_resolved,
        sentiment_summary, gladia_summary
    )

    lines = [header, ""]

    if gladia and gladia["utterances"]:
        if exclude_confidence_below > 0:
            # md_llm mode: group excluded low-confidence utterances
            omitted_count = 0
            for u in gladia["utterances"]:
                conf = _compute_utterance_confidence(u)
                if conf < exclude_confidence_below:
                    omitted_count += 1
                    continue
                # Flush omitted count if any
                if omitted_count > 0:
                    pl = "s" if omitted_count > 1 else ""
                    lines.append(
                        f"> [*{omitted_count} utterance{pl} "
                        f"peu fiable{pl} omise{pl}*]"
                    )
                    lines.append("")
                    omitted_count = 0
                lines.append(_render_utterance_md(
                    u, sentiment_results, speaker_resolved))
                lines.append("")
            # Trailing omissions
            if omitted_count > 0:
                pl = "s" if omitted_count > 1 else ""
                lines.append(
                    f"> [*{omitted_count} utterance{pl} "
                    f"peu fiable{pl} omise{pl}*]"
                )
                lines.append("")
        else:
            # Standard mode: render all utterances
            for u in gladia["utterances"]:
                lines.append(_render_utterance_md(
                    u, sentiment_results, speaker_resolved))
                lines.append("")
    elif f.get("transcript_preview"):
        lines.append(f["transcript_preview"])
        lines.append("")

    return "\n".join(lines)


# ===================================================================
# Markdown Full
# ===================================================================

def to_md_full(files, lrt_root):
    """Export as Markdown Full: enriched metadata + transcription."""
    parts = [f"# EditMind_v0 --- Export complet ({len(files)} fichiers)\n"]
    for f in files:
        parts.append("\n---\n")
        parts.append(_render_file_enriched_md(f, lrt_root))
    return "\n".join(parts)


# ===================================================================
# Markdown LLM
# ===================================================================

def to_md_llm(files, lrt_root):
    """Export as Markdown LLM: project context + enriched transcriptions."""
    parts = []

    # Inject project context
    ctx = _load_project_context()
    if ctx:
        parts.append("---")
        parts.append("# CONTEXTE PROJET --- A lire avant d'analyser\n")
        parts.append(ctx.strip())
        parts.append("\n---\n")

    parts.append(f"# FICHIERS A ANALYSER ({len(files)} fichiers)\n")

    for f in files:
        parts.append("\n---\n")
        parts.append(_render_file_enriched_md(
            f, lrt_root,
            exclude_confidence_below=CONFIDENCE_EXCLUDE_THRESHOLD
        ))

    content = "\n".join(parts)

    # Token warning
    tokens = _estimate_tokens(content)
    if tokens > MD_LLM_TOKEN_WARNING:
        warning = (
            f"\n\n> **AVERTISSEMENT** : Cet export est estime a "
            f"~{tokens:,} tokens, ce qui depasse le seuil recommande "
            f"de {MD_LLM_TOKEN_WARNING:,}. Envisagez de reduire le "
            f"nombre de fichiers ou d'utiliser des filtres.\n"
        )
        parts.insert(0, warning)
        content = "\n".join(parts)

    return content


# ===================================================================
# Markdown Summary
# ===================================================================

def to_md_summary(files, lrt_root):
    """Export as Markdown Summary: metadata + summary only, no utterances."""
    parts = [f"# EditMind_v0 --- Resumes ({len(files)} fichiers)\n"]
    for f in files:
        parts.append("\n---\n")
        parts.append(_render_one_md_summary(f, lrt_root))
    return "\n".join(parts)


# ===================================================================
# Markdown Digest
# ===================================================================

def to_md_digest(files, lrt_root):
    """Export as Markdown Digest: condensed table, one line per file."""
    parts = []
    parts.append(f"# EditMind_v0 --- Digest ({len(files)} fichiers)\n")
    parts.append("| Fichier | Date | Op. | Camera | Duree | Prio | Langue | Speakers | Resume |")
    parts.append("|---------|------|-----|--------|-------|------|--------|----------|--------|")

    for f in files:
        prio = PRIORITY_LABELS.get(f["audio_priority"], "---")
        duration = _fmt_duration(f["duration_s"])
        lang = f["transcript_language"] or "---"

        summary = ""
        speaker_count = "---"
        if f["transcript_path"]:
            data = _load_transcript_data(f["transcript_path"], lrt_root)
            if data:
                gladia = _extract_gladia_fields(data)
                speaker_count = str(gladia["speaker_count"])
                if gladia["summary"]:
                    summary = gladia["summary"][:120].replace("\n", " ").replace("|", "/")
                elif f["transcript_preview"]:
                    summary = f["transcript_preview"][:120].replace("\n", " ").replace("|", "/")
        elif f["transcript_preview"]:
            summary = f["transcript_preview"][:120].replace("\n", " ").replace("|", "/")

        parts.append(
            f"| {f['filename']} | {f['shoot_date'] or '---'} | "
            f"{f['operator'] or '---'} | {f['camera'] or '---'} | "
            f"{duration} | {prio} | {lang} | {speaker_count} | {summary} |"
        )

    return "\n".join(parts)


# ===================================================================
# JSON
# ===================================================================

def to_json(files, lrt_root):
    """Export as structured JSON."""
    export = []
    for f in files:
        entry = {
            "id": f["id"],
            "rel_path": f["rel_path"],
            "filename": f["filename"],
            "shoot_date": f["shoot_date"],
            "operator": f["operator"],
            "camera": f["camera"],
            "duration_s": f["duration_s"],
            "priority": PRIORITY_LABELS.get(f["audio_priority"], None),
            "language": f["transcript_language"],
        }
        if f["transcript_path"]:
            data = _load_transcript_data(f["transcript_path"], lrt_root)
            if data:
                gladia = _extract_gladia_fields(data)
                entry["speaker_count"] = gladia["speaker_count"]
                entry["summary"] = gladia["summary"]
                entry["utterances"] = [
                    {
                        "start": u.get("start"),
                        "end": u.get("end"),
                        "speaker": u.get("speaker"),
                        "text": u.get("text", "").strip(),
                    }
                    for u in gladia["utterances"]
                ]
        export.append(entry)
    return json.dumps(export, ensure_ascii=False, indent=2)


# ===================================================================
# CSV
# ===================================================================

def to_csv(files, lrt_root):
    """Export as CSV --- one row per utterance."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "file", "date", "operator", "camera", "duration",
        "priority", "language", "speaker", "start", "end", "text"
    ])
    for f in files:
        prio = PRIORITY_LABELS.get(f["audio_priority"], "")
        if f["transcript_path"]:
            data = _load_transcript_data(f["transcript_path"], lrt_root)
            if data:
                gladia = _extract_gladia_fields(data)
                for u in gladia["utterances"]:
                    writer.writerow([
                        f["filename"], f["shoot_date"] or "", f["operator"] or "",
                        f["camera"] or "", _fmt_duration(f["duration_s"]), prio,
                        f["transcript_language"] or "", u.get("speaker", ""),
                        _fmt_tc(u.get("start")), _fmt_tc(u.get("end")),
                        u.get("text", "").strip(),
                    ])
    return output.getvalue()


# ===================================================================
# SRT (zip of all SRT files)
# ===================================================================

def to_srt_zip(files, lrt_root):
    """Export as ZIP containing all SRT files."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            if not f["subtitle_path"]:
                continue
            srt_path = lrt_root / f["subtitle_path"]
            if srt_path.exists():
                arcname = (f"{f['shoot_date'] or 'unknown'}/"
                           f"{f['operator'] or 'unknown'}/"
                           f"{Path(f['filename']).stem}.srt")
                zf.write(srt_path, arcname)
    return buf.getvalue()


# ===================================================================
# Per-file rendering (used by multi-file ZIP mode)
# ===================================================================

def _render_one_md_summary(f, lrt_root):
    """Render a single file as Markdown Summary."""
    parts = []
    prio = PRIORITY_LABELS.get(f["audio_priority"], "---")
    duration = _fmt_duration(f["duration_s"])

    parts.append(f"## {f['rel_path']}")
    parts.append(
        f"- **Date:** {f['shoot_date'] or '---'} | "
        f"**Operateur:** {f['operator'] or '---'} | "
        f"**Duree:** {duration}"
    )
    parts.append(
        f"- **Camera:** {f['camera'] or '---'} | "
        f"**Langue:** {f['transcript_language'] or '---'} | "
        f"**Priorite:** {prio}"
    )

    gladia = None
    if f["transcript_path"]:
        data = _load_transcript_data(f["transcript_path"], lrt_root)
        if data:
            gladia = _extract_gladia_fields(data)

    if gladia:
        parts.append(f"- **Speakers:** {gladia['speaker_count']}")
        if gladia["summary"]:
            parts.append(f"\n### Resume\n{gladia['summary']}")
        elif f["transcript_preview"]:
            parts.append(f"\n### Apercu\n{f['transcript_preview']}")
    elif f["transcript_preview"]:
        parts.append(f"\n### Apercu\n{f['transcript_preview']}")

    return "\n".join(parts)


def _render_one_json(f, lrt_root):
    """Render a single file as JSON."""
    entry = {
        "id": f["id"],
        "rel_path": f["rel_path"],
        "filename": f["filename"],
        "shoot_date": f["shoot_date"],
        "operator": f["operator"],
        "camera": f["camera"],
        "duration_s": f["duration_s"],
        "priority": PRIORITY_LABELS.get(f["audio_priority"], None),
        "language": f["transcript_language"],
    }
    if f["transcript_path"]:
        data = _load_transcript_data(f["transcript_path"], lrt_root)
        if data:
            gladia = _extract_gladia_fields(data)
            entry["speaker_count"] = gladia["speaker_count"]
            entry["summary"] = gladia["summary"]
            entry["utterances"] = [
                {"start": u.get("start"), "end": u.get("end"),
                 "speaker": u.get("speaker"), "text": u.get("text", "").strip()}
                for u in gladia["utterances"]
            ]
    return json.dumps(entry, ensure_ascii=False, indent=2)


def _render_one_csv(f, lrt_root):
    """Render a single file as CSV."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        "file", "date", "operator", "camera", "duration",
        "priority", "language", "speaker", "start", "end", "text"
    ])
    prio = PRIORITY_LABELS.get(f["audio_priority"], "")
    if f["transcript_path"]:
        data = _load_transcript_data(f["transcript_path"], lrt_root)
        if data:
            gladia = _extract_gladia_fields(data)
            for u in gladia["utterances"]:
                writer.writerow([
                    f["filename"], f["shoot_date"] or "", f["operator"] or "",
                    f["camera"] or "", _fmt_duration(f["duration_s"]), prio,
                    f["transcript_language"] or "", u.get("speaker", ""),
                    _fmt_tc(u.get("start")), _fmt_tc(u.get("end")),
                    u.get("text", "").strip(),
                ])
    return output.getvalue()


def _file_arcname(f, ext):
    """Build a clean archive path for a file inside a ZIP."""
    stem = Path(f["filename"]).stem
    date = f["shoot_date"] or "unknown"
    op = f["operator"] or "unknown"
    return f"{date}/{op}/{stem}.{ext}"


# ===================================================================
# Multi-file ZIP export
# ===================================================================

_MULTI_RENDERERS = {
    "md_full": ("md", lambda f, r: _render_file_enriched_md(f, r)),
    "md_llm": ("md", lambda f, r: _render_file_enriched_md(
        f, r, exclude_confidence_below=CONFIDENCE_EXCLUDE_THRESHOLD)),
    "md_summary": ("md", _render_one_md_summary),
    "json": ("json", _render_one_json),
    "csv": ("csv", _render_one_csv),
}


def to_multi_zip(fmt, files, lrt_root):
    """Export each file separately, packed into a ZIP."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        if fmt == "srt":
            for f in files:
                if not f["subtitle_path"]:
                    continue
                srt_path = lrt_root / f["subtitle_path"]
                if srt_path.exists():
                    zf.write(srt_path, _file_arcname(f, "srt"))
        elif fmt in _MULTI_RENDERERS:
            ext, renderer = _MULTI_RENDERERS[fmt]
            for f in files:
                content = renderer(f, lrt_root)
                zf.writestr(_file_arcname(f, ext),
                            content.encode("utf-8"))
    return buf.getvalue()


# ===================================================================
# Project context export
# ===================================================================

def get_project_context():
    """Return PROJECT_CONTEXT.md content for standalone export."""
    return _load_project_context()


def save_project_context(content: str) -> str:
    """Save new PROJECT_CONTEXT.md content and clear cache.

    Writes to /data/ (writable Docker volume). Returns the path where saved.
    """
    global _project_context_cache
    path = Path("/data/PROJECT_CONTEXT.md")
    try:
        path.write_text(content, encoding="utf-8")
        _project_context_cache = content
        log.info("PROJECT_CONTEXT.md saved to %s (%d chars)", path, len(content))
        return str(path)
    except OSError:
        pass
    # Fallback: try relative paths (for local dev)
    for fallback in [
        Path(__file__).parent.parent / "PROJECT_CONTEXT.md",
        Path(__file__).parent.parent.parent / "PROJECT_CONTEXT.md",
    ]:
        try:
            fallback.write_text(content, encoding="utf-8")
            _project_context_cache = content
            log.info("PROJECT_CONTEXT.md saved to %s (%d chars)", fallback, len(content))
            return str(fallback)
        except OSError:
            continue
    raise OSError("Could not write PROJECT_CONTEXT.md to any known path")


# ===================================================================
# Main export dispatcher
# ===================================================================

FORMATS = {
    "md_llm":     {"label": "Markdown LLM", "ext": "md", "mime": "text/markdown"},
    "md_full":    {"label": "Markdown Full", "ext": "md", "mime": "text/markdown"},
    "md_summary": {"label": "Markdown Summary", "ext": "md", "mime": "text/markdown"},
    "md_digest":  {"label": "Markdown Digest", "ext": "md", "mime": "text/markdown"},
    "json":       {"label": "JSON", "ext": "json", "mime": "application/json"},
    "csv":        {"label": "CSV", "ext": "csv", "mime": "text/csv"},
    "srt":        {"label": "SRT (ZIP)", "ext": "zip", "mime": "application/zip"},
}

MULTI_CAPABLE = {"md_full", "md_llm", "md_summary", "json", "csv", "srt"}


def generate(fmt, file_ids=None, mode="single", **filters):
    """Generate export in the requested format."""
    files = query_files(file_ids=file_ids, **filters)
    if not files:
        return {"error": "Aucun fichier transcrit trouve pour cette selection."}

    cfg = config.load()
    lrt_root = Path(cfg["paths"]["lrt_root"])

    fmt_info = FORMATS.get(fmt)
    if not fmt_info:
        return {"error": f"Format inconnu: {fmt}"}

    # Enforce max files for md_llm
    if fmt == "md_llm" and len(files) > MD_LLM_MAX_FILES:
        files = files[:MD_LLM_MAX_FILES]

    count = len(files)

    # --- Multi-file ZIP mode ---
    if mode == "multi" and fmt in MULTI_CAPABLE:
        content = to_multi_zip(fmt, files, lrt_root)
        return {
            "content": content,
            "filename": f"editmind_legacy_{fmt}_{count}files.zip",
            "mime": "application/zip",
            "tokens": 0,
            "file_count": count,
        }

    # --- Single merged file mode ---
    filename = f"editmind_legacy_{fmt}_{count}files.{fmt_info['ext']}"

    if fmt == "md_llm":
        content = to_md_llm(files, lrt_root)
    elif fmt == "md_full":
        content = to_md_full(files, lrt_root)
    elif fmt == "md_summary":
        content = to_md_summary(files, lrt_root)
    elif fmt == "md_digest":
        content = to_md_digest(files, lrt_root)
    elif fmt == "json":
        content = to_json(files, lrt_root)
    elif fmt == "csv":
        content = to_csv(files, lrt_root)
    elif fmt == "srt":
        content = to_srt_zip(files, lrt_root)
        return {
            "content": content,
            "filename": filename,
            "mime": fmt_info["mime"],
            "tokens": 0,
            "file_count": count,
        }

    tokens = _estimate_tokens(content)
    return {
        "content": content,
        "filename": filename,
        "mime": fmt_info["mime"],
        "tokens": tokens,
        "file_count": count,
    }
