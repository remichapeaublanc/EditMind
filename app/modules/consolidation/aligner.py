"""aligner.py — Aligne les transcriptions Pyannote / Gladia / Whisper par overlap TC.

Stratégie :
1. Source d'ancrage = speaker_segments Pyannote (table public.speaker_segments)
   → 1 ligne par segment de parole identifié.
2. Pour chaque segment Pyannote : récupérer toutes les utterances Gladia
   et tous les whisper_segment qui chevauchent l'intervalle, concaténer
   les textes dans l'ordre temporel.
3. Pour les fichiers SANS Pyannote : ancrage sur les utterances Gladia
   (1 segment Pyannote-virtuel par utterance) — fallback.

Pas d'ancrage Whisper-only : Whisper hallucine sur silence, on ne veut pas
créer de segments fantômes.

Toutes les fonctions prennent `conn` = une connexion obtenue via
`editmind_client.get_db()` (interface façon sqlite3 : conn.execute(sql, params)
retourne un curseur avec .fetchone()/.fetchall(), rows accessibles par nom
de colonne).
"""


# ─── Métadonnées fichier (cache pour ne pas re-query) ────────────────

class FileMetaCache:
    def __init__(self, conn):
        self.conn = conn
        self._cache = {}

    def get(self, file_id: int) -> dict:
        if file_id not in self._cache:
            row = self.conn.execute(
                "SELECT id, rel_path, camera, shoot_date, operator FROM files WHERE id = ?",
                (file_id,)
            ).fetchone()
            self._cache[file_id] = dict(row) if row else {}
        return self._cache[file_id]


# ─── Récupération des sources brutes par fichier ─────────────────────

def fetch_pyannote_segments(conn, file_id: int) -> list[dict]:
    """Retourne les segments Pyannote ordonnés. Vide si pas de Pyannote."""
    rows = conn.execute("""
        SELECT id AS pyannote_segment_id,
               speaker_id, speaker_label, start_s, end_s, duration_s,
               is_solo, n_concurrent_voices
        FROM public.speaker_segments
        WHERE file_id = ?
        ORDER BY start_s
    """, (file_id,)).fetchall()
    return [dict(r) for r in rows]


def fetch_gladia_segments(conn, file_id: int) -> list[dict]:
    rows = conn.execute("""
        SELECT segment_idx, start_s, end_s, text, language,
               sentiment, emotion, speaker, channel
        FROM transcription.gladia_segment
        WHERE file_id = ?
        ORDER BY start_s
    """, (file_id,)).fetchall()
    return [dict(r) for r in rows]


def fetch_whisper_segments(conn, file_id: int) -> list[dict]:
    rows = conn.execute("""
        SELECT segment_idx,
               (start_ms / 1000.0)::real AS start_s,
               (end_ms / 1000.0)::real AS end_s,
               text, language
        FROM transcription.whisper_segment
        WHERE file_id = ?
        ORDER BY start_ms
    """, (file_id,)).fetchall()
    return [dict(r) for r in rows]


def fetch_gladia_summary(conn, file_id: int) -> str | None:
    row = conn.execute("""
        SELECT summary_text FROM transcription.gladia_summary
        WHERE file_id = ? AND is_valid = TRUE
    """, (file_id,)).fetchone()
    return row["summary_text"] if row else None


# ─── Alignement temporel ─────────────────────────────────────────────

def overlapping_segments(anchor_start: float, anchor_end: float,
                          source_segs: list[dict],
                          min_overlap: float = 0.0) -> list[dict]:
    """Retourne les segments source qui chevauchent l'ancre, triés par start_s.

    min_overlap=0.0 → tout chevauchement même bref est inclus.
    """
    out = []
    for s in source_segs:
        s_start = s.get("start_s", 0)
        s_end = s.get("end_s", 0)
        overlap = max(0.0, min(anchor_end, s_end) - max(anchor_start, s_start))
        if overlap > min_overlap:
            out.append(s)
    return out


def merge_text_overlapping(anchor_start: float, anchor_end: float,
                            source_segs: list[dict]) -> str:
    """Concatène les textes des segments source qui chevauchent l'ancre."""
    overlaps = overlapping_segments(anchor_start, anchor_end, source_segs)
    parts = [s["text"].strip() for s in overlaps if s.get("text")]
    return " ".join(parts).strip()


def majority_language(source_segs: list[dict]) -> str | None:
    """Retourne la langue majoritaire (par count) parmi les segments."""
    from collections import Counter
    langs = [s.get("language") for s in source_segs if s.get("language")]
    if not langs:
        return None
    return Counter(langs).most_common(1)[0][0]


def dominant_sentiment_emotion(source_segs: list[dict]) -> tuple[str | None, str | None]:
    """Retourne (sentiment, emotion) majoritaires non-neutral si possible."""
    from collections import Counter
    sentiments = [s.get("sentiment") for s in source_segs if s.get("sentiment")]
    emotions = [s.get("emotion") for s in source_segs if s.get("emotion")]

    # Préférer les non-neutral pour éclairer le LLM
    sent_non_neutral = [s for s in sentiments if s != "neutral"]
    emo_non_neutral = [e for e in emotions if e != "neutral"]

    sent = (Counter(sent_non_neutral).most_common(1)[0][0] if sent_non_neutral
            else (Counter(sentiments).most_common(1)[0][0] if sentiments else None))
    emo = (Counter(emo_non_neutral).most_common(1)[0][0] if emo_non_neutral
           else (Counter(emotions).most_common(1)[0][0] if emotions else None))
    return sent, emo


# ─── Construction des unités de consolidation ────────────────────────

def build_consolidation_units(conn, file_id: int) -> list[dict]:
    """Retourne la liste des "unités à consolider" pour 1 fichier.

    Chaque unité = dict avec :
      - file_id, start_s, end_s
      - speaker_label (si Pyannote), speaker_id (si Pyannote)
      - pyannote_segment_id (si Pyannote, pour traçabilité)
      - gladia_text, whisper_text
      - sentiment_hint, emotion_hint
      - has_pyannote (bool)
    """
    pyannote_segs = fetch_pyannote_segments(conn, file_id)
    gladia_segs = fetch_gladia_segments(conn, file_id)
    whisper_segs = fetch_whisper_segments(conn, file_id)

    units = []

    if pyannote_segs:
        # Cas standard : ancrage Pyannote
        for ps in pyannote_segs:
            g_overlap = overlapping_segments(ps["start_s"], ps["end_s"], gladia_segs)
            w_overlap = overlapping_segments(ps["start_s"], ps["end_s"], whisper_segs)
            sentiment, emotion = dominant_sentiment_emotion(g_overlap)
            units.append({
                "file_id": file_id,
                "start_s": ps["start_s"],
                "end_s": ps["end_s"],
                "speaker_label": ps.get("speaker_label"),
                "speaker_id": ps.get("speaker_id"),
                "pyannote_segment_id": ps["pyannote_segment_id"],
                "has_pyannote": True,
                "gladia_text": merge_text_overlapping(ps["start_s"], ps["end_s"], gladia_segs),
                "whisper_text": merge_text_overlapping(ps["start_s"], ps["end_s"], whisper_segs),
                "sentiment_hint": sentiment,
                "emotion_hint": emotion,
                "n_gladia_overlapping": len(g_overlap),
                "n_whisper_overlapping": len(w_overlap),
            })
    elif gladia_segs:
        # Fallback : pas de Pyannote, ancrage sur les utterances Gladia (1 unit / utterance)
        for gs in gladia_segs:
            w_overlap = overlapping_segments(gs["start_s"], gs["end_s"], whisper_segs)
            units.append({
                "file_id": file_id,
                "start_s": gs["start_s"],
                "end_s": gs["end_s"],
                "speaker_label": None,
                "speaker_id": None,
                "pyannote_segment_id": None,
                "has_pyannote": False,
                "gladia_text": (gs.get("text") or "").strip(),
                "whisper_text": merge_text_overlapping(gs["start_s"], gs["end_s"], whisper_segs),
                "sentiment_hint": gs.get("sentiment"),
                "emotion_hint": gs.get("emotion"),
                "n_gladia_overlapping": 1,
                "n_whisper_overlapping": len(w_overlap),
            })
    # Si ni Pyannote ni Gladia : pas d'unité (fichier sans parole exploitable)
    # Whisper-only n'est PAS utilisé comme ancre (risque hallucination)

    return units
