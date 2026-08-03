"""Recherche dans les transcriptions — porté depuis l'ancien routes/api.py (monolithe
EditMind_v0), famille utilisée par la page transcribe_search : /api/filters (valeurs
de filtre) et /api/transcriptions/search (recherche plein texte). Base du moteur de
recherche montage du Chantier 4 (Jalon 2)."""

import json
import re
from pathlib import Path

from fastapi import APIRouter, Query

from core import config, db

router = APIRouter(prefix="/api", tags=["search"])


# GET /filters — porté par files.py (métadonnées fichiers)


@router.get("/transcriptions/search")
def search_transcriptions(
    q: str = "",
    operator: str = "",
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, le=50),
):
    """Recherche plein texte dans transcript_preview (rapide, en BDD), puis relit le
    JSON Gladia complet des fichiers trouvés pour retrouver l'extrait avec ses timecodes."""
    if not q or len(q) < 2:
        return {"results": [], "total": 0, "query": q}

    # Recherche par mot entier via ~* (regex insensible à la casse, PostgreSQL)
    escaped_q = re.escape(q)
    word_pattern = f"\\y{escaped_q}\\y"
    where = ["f.transcript_preview IS NOT NULL", "length(f.transcript_preview) > 0",
             "f.transcript_preview ~* ?"]
    params = [word_pattern]

    if operator:
        where.append("f.operator = ?")
        params.append(operator)

    where_sql = " AND ".join(where)
    offset = (page - 1) * per_page

    with db.get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM files f WHERE {where_sql}",
            tuple(params),
        ).fetchone()["c"]

        rows = conn.execute(f"""
            SELECT f.id, f.filename, f.operator, f.shoot_date, f.duration_s,
                   f.transcript_path, f.transcript_preview
            FROM files f
            WHERE {where_sql}
            ORDER BY f.shoot_date ASC, f.filename ASC
            LIMIT ? OFFSET ?
        """, tuple(params) + (per_page, offset)).fetchall()

    lrt_root = Path(config.load()["paths"]["lrt_root"])

    # Pour chaque résultat, tente de charger le JSON Gladia complet pour un
    # meilleur extrait + les timecodes exacts de l'utterance qui matche.
    results = []
    for row in rows:
        r = dict(row)
        excerpt = r.get("transcript_preview", "")
        start_s = None
        end_s = None

        tp = r.get("transcript_path")
        if tp:
            json_path = lrt_root / tp
            if json_path.exists():
                try:
                    data = json.loads(json_path.read_text())
                    utts = data.get("result", {}).get("transcription", {}).get("utterances", [])
                    # Cherche la première utterance qui matche la requête
                    for u in utts:
                        if q.lower() in (u.get("text", "")).lower():
                            excerpt = u["text"]
                            start_s = u.get("start")
                            end_s = u.get("end")
                            # Ajoute le contexte : utterance précédente et suivante
                            idx = utts.index(u)
                            parts = []
                            if idx > 0:
                                parts.append(utts[idx - 1].get("text", ""))
                            parts.append(u["text"])
                            if idx < len(utts) - 1:
                                parts.append(utts[idx + 1].get("text", ""))
                            excerpt = " ".join(parts)
                            break
                except Exception:
                    pass
        results.append({
            "id": r["id"],
            "filename": r["filename"],
            "operator": r.get("operator"),
            "shoot_date": r.get("shoot_date"),
            "duration_s": r.get("duration_s"),
            "excerpt": excerpt,
            "start_s": start_s,
            "end_s": end_s,
        })

    return {"total": total, "results": results, "query": q}
