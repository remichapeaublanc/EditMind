"""Personnes et claims — porté au Jalon 2 depuis l'ancien monolithe routes/api.py.

Périmètre : CRUD `/persons`, résolution des claims bruts ('person_present',
'speaker_identity') vers une personne identifiée (`/persons/link-claims`,
`/persons/unresolved`), et les endpoints claims génériques (création manuelle,
validation, file d'attente de validation, statistiques). Exclus volontairement
(lot voix, à porter dans routers/voice.py) : consolidate (`/persons/consolidate`,
`/persons/{id}/consolidate`), selfies, `/persons/detail` (clusters vocaux) et
`/validate/queue` (porte sur `speaker_clusters`, pas sur `claims`).

Également exclu : `GET /files/{file_id}/claims` (api.py:657) — bien qu'il lise la
table `claims`, l'URL et l'usage (fiche fichier) le rattachent au domaine files ;
laissé pour le portage de routers/files.py.

Référence de contexte obligatoire : audit_archive/2_AUDIT.md §D.
"""

from fastapi import APIRouter, Body, HTTPException, Query

from core import db

router = APIRouter(prefix="/api", tags=["persons"])


# --- Claims (stats et génériques) ---

@router.get("/stats/claims")
def get_claims_stats():
    """Aggregated statistics from claims for the Stats page."""
    with db.get_db() as conn:
        # Claims by type
        by_type = conn.execute("""
            SELECT claim_type, status, COUNT(*) as cnt
            FROM claims GROUP BY claim_type, status
            ORDER BY claim_type, status
        """).fetchall()

        # Claims by source
        by_source = conn.execute("""
            SELECT source_type, COUNT(*) as cnt
            FROM claims GROUP BY source_type
            ORDER BY cnt DESC
        """).fetchall()

        # Rush type distribution
        rush_types = conn.execute("""
            SELECT value_text as label, COUNT(*) as cnt
            FROM claims
            WHERE claim_type = 'rush_type' AND status != 'rejected'
            AND value_text IS NOT NULL
            GROUP BY value_text ORDER BY cnt DESC
        """).fetchall()

        # Narrative score distribution
        scores = conn.execute("""
            SELECT value_int as score, COUNT(*) as cnt
            FROM claims
            WHERE claim_type = 'narrative_score' AND status != 'rejected'
            AND value_int IS NOT NULL
            GROUP BY value_int ORDER BY value_int
        """).fetchall()

        # Top persons by file count
        top_persons = conn.execute("""
            SELECT value_text as name, COUNT(DISTINCT entity_id) as file_count,
                   ROUND(AVG(confidence)::numeric, 2) as avg_conf
            FROM claims
            WHERE claim_type = 'person_present' AND status != 'rejected'
            AND value_text IS NOT NULL
            GROUP BY value_text ORDER BY file_count DESC
            LIMIT 20
        """).fetchall()

        # Confidence distribution (buckets)
        conf_buckets = conn.execute("""
            SELECT
                CASE
                    WHEN confidence < 0.3 THEN '0-30'
                    WHEN confidence < 0.5 THEN '30-50'
                    WHEN confidence < 0.7 THEN '50-70'
                    WHEN confidence < 0.85 THEN '70-85'
                    ELSE '85-100'
                END as bucket,
                COUNT(*) as cnt
            FROM claims WHERE status != 'rejected'
            GROUP BY bucket ORDER BY bucket
        """).fetchall()

        # Files with vs without claims
        files_with = conn.execute("""
            SELECT COUNT(DISTINCT entity_id) as cnt FROM claims
            WHERE entity_type = 'file' AND status != 'rejected'
        """).fetchone()["cnt"]
        total_files = conn.execute("SELECT COUNT(*) as c FROM files").fetchone()["c"]

        # Total claims
        total_claims = conn.execute("SELECT COUNT(*) as c FROM claims").fetchone()["c"]

    return {
        "total_claims": total_claims,
        "files_with_claims": files_with,
        "total_files": total_files,
        "by_type": [dict(r) for r in by_type],
        "by_source": [dict(r) for r in by_source],
        "rush_types": [dict(r) for r in rush_types],
        "scores": [dict(r) for r in scores],
        "top_persons": [dict(r) for r in top_persons],
        "confidence_buckets": [dict(r) for r in conf_buckets],
    }


@router.post("/claims")
def create_claim(body: dict = Body(...)):
    """Manually create a claim (manual entry tab)."""
    entity_type = body.get("entity_type", "file")
    entity_id = body.get("entity_id")
    claim_type = body.get("claim_type")
    value_text = body.get("value_text")
    value_int = body.get("value_int")
    confidence = body.get("confidence", 1.0)

    if not entity_id or not claim_type:
        return {"error": "entity_id and claim_type are required"}

    with db.get_db() as conn:
        row = conn.execute("""
            INSERT INTO claims (entity_type, entity_id, claim_type,
                value_text, value_int, confidence, source_type, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'human', 'confirmed', NOW())
            RETURNING id
        """, (entity_type, entity_id, claim_type, value_text, value_int, confidence)).fetchone()
        # NB portage : la source (api.py:1000) appelait ici conn.connection.commit(),
        # un attribut qui n'existe pas sur PgConnectionWrapper (ni ancien app/db.py, ni
        # editmind_client) — appel mort qui aurait fait planter l'endpoint (AttributeError).
        # Omis ; get_db() commite déjà automatiquement à la sortie normale du bloc `with`.
    return {"id": row["id"], "status": "ok"}


@router.post("/claims/{claim_id}/validate")
def validate_claim(claim_id: int, body: dict = Body(...)):
    """Validate or reject a claim. Body: {"action": "confirm"} or {"action": "reject"}."""
    action = body.get("action")
    if action not in ("confirm", "reject"):
        return {"status": "error", "message": "Action must be 'confirm' or 'reject'"}

    new_status = "confirmed" if action == "confirm" else "rejected"

    with db.get_db() as conn:
        conn.execute(
            "UPDATE claims SET status = ?, validated_at = NOW() WHERE id = ?",
            (new_status, claim_id)
        )

    return {"status": "ok", "claim_id": claim_id, "new_status": new_status}


@router.get("/validate/claims")
def validate_claims(
    claim_type: str | None = None,
    status: str = "auto",
    sort: str = "confidence",
    order: str = "asc",
    limit: int = Query(default=50, le=500),
    offset: int = 0,
):
    """List claims for validation, with optional filtering by type."""
    allowed_sorts = {"confidence", "created_at", "claim_type", "value_text"}
    if sort not in allowed_sorts:
        sort = "confidence"
    if order not in ("asc", "desc"):
        order = "asc"

    where = ["c.status = ?"]
    params = [status]

    if claim_type:
        where.append("c.claim_type = ?")
        params.append(claim_type)
    elif status == "auto":
        where.append("c.confidence BETWEEN 0.5 AND 0.85")

    where_clause = " AND ".join(where)

    with db.get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) as cnt FROM claims c WHERE {where_clause}",
            params
        ).fetchone()["cnt"]

        rows = conn.execute(
            f"""SELECT c.id, c.entity_type, c.entity_id, c.claim_type,
                       c.value_text, c.value_int, c.value_float, c.value_ref_id,
                       c.confidence, c.source_type, c.source_model, c.status,
                       c.created_at,
                       f.filename, f.shoot_date, f.operator
                FROM claims c
                LEFT JOIN files f ON c.entity_type = 'file' AND c.entity_id = f.id
                WHERE {where_clause}
                ORDER BY c.{sort} {order}
                LIMIT ? OFFSET ?""",
            params + [limit, offset]
        ).fetchall()

    return {
        "total": total,
        "claims": [dict(r) for r in rows],
    }


@router.get("/validate/summary")
def validate_summary():
    """Counts of pending claims by type."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT claim_type, COUNT(*) as cnt
            FROM claims
            WHERE status = 'auto' AND confidence BETWEEN 0.5 AND 0.85
            GROUP BY claim_type
            ORDER BY cnt DESC
        """).fetchall()
    return [dict(r) for r in rows]


@router.get("/validate/count")
def validate_count():
    """Count claims awaiting human validation."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT COUNT(*) as c FROM claims
            WHERE status = 'auto'
            AND confidence BETWEEN 0.5 AND 0.85
        """).fetchone()
    return {"count": row["c"]}


# --- Persons CRUD ---

@router.get("/persons")
def get_persons(
    sort_by: str = "name",
    search: str = "",
    page: int = 1,
    per_page: int = 25,
):
    """List persons with server-side search, sort and pagination."""
    allowed_sort = {"name": "p.name", "cluster_count": "cluster_count", "total_duration": "total_duration_s", "dossard": "gt.dossard"}
    order_col = allowed_sort.get(sort_by, "p.name")
    order_dir = "DESC" if sort_by in ("cluster_count", "total_duration") else "ASC"
    # Pour dossard : NULL en dernier (participants sans dossard après les autres)
    nulls_clause = "NULLS LAST" if sort_by == "dossard" else ""
    per_page = max(1, min(per_page, 200))
    page = max(1, page)
    offset = (page - 1) * per_page

    search_filter = "AND LOWER(p.name) LIKE LOWER(?)" if search.strip() else ""
    search_param = (f"%{search.strip()}%",) if search.strip() else ()

    base_query = f"""
        FROM persons p
        LEFT JOIN LATERAL (
            SELECT gt2.dossard
            FROM gps_trackers gt2
            WHERE gt2.person_id = p.id
            ORDER BY gt2.id
            LIMIT 1
        ) gt ON TRUE
        LEFT JOIN (
            SELECT person_id,
                   COUNT(*) AS cluster_count
            FROM speaker_clusters
            WHERE status IN ('validated', 'incertain')
            GROUP BY person_id
        ) cc ON cc.person_id = p.id
        LEFT JOIN (
            SELECT sc.person_id,
                   COUNT(DISTINCT s.file_id)          AS file_count,
                   COALESCE(SUM(s.total_speech_s), 0) AS total_duration_s
            FROM speaker_clusters sc
            JOIN speaker_cluster_members scm ON scm.cluster_id = sc.id
            JOIN speakers s ON s.id = scm.speaker_id
            WHERE sc.status IN ('validated', 'incertain')
            GROUP BY sc.person_id
        ) cs ON cs.person_id = p.id
        LEFT JOIN (
            SELECT person_id, COUNT(*) AS selfie_count
            FROM person_selfies
            GROUP BY person_id
        ) ps ON ps.person_id = p.id
        LEFT JOIN LATERAL (
            SELECT gt3.dossard AS teammate_dossard, p2.name AS teammate_name, t.code AS team_code
            FROM team_members tm1
            JOIN team_members tm2 ON tm2.team_id = tm1.team_id AND tm2.person_id <> tm1.person_id
            JOIN teams t ON t.id = tm1.team_id
            JOIN persons p2 ON p2.id = tm2.person_id
            LEFT JOIN gps_trackers gt3 ON gt3.person_id = p2.id
            WHERE tm1.person_id = p.id
            LIMIT 1
        ) tmate ON TRUE
        WHERE 1=1 {search_filter}
    """

    with db.get_db() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) AS total {base_query}", search_param
        ).fetchone()
        total = total_row["total"] if total_row else 0

        rows = conn.execute(
            f"""
            SELECT p.id, p.name, p.role, p.description,
                   p.identity_confidence, p.reference_face_path,
                   gt.dossard,
                   p.license_plate, p.license_plate_country,
                   p.bike_brand, p.bike_model, p.bike_engine_cc, p.bike_notes,
                   tmate.teammate_dossard, tmate.teammate_name, tmate.team_code,
                   COALESCE(cc.cluster_count, 0)         AS cluster_count,
                   COALESCE(cs.file_count, 0)             AS file_count,
                   COALESCE(cs.total_duration_s, 0)       AS total_duration_s,
                   COALESCE(ps.selfie_count, 0)           AS selfie_count
            {base_query}
            ORDER BY {order_col} {order_dir} {nulls_clause}
            LIMIT ? OFFSET ?
            """,
            search_param + (per_page, offset),
        ).fetchall()

    return {"items": [dict(r) for r in rows], "total": total, "page": page, "per_page": per_page}


@router.get("/persons/unresolved")
def get_unresolved_persons():
    """List raw person names not linked to a person record."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT value_text, COUNT(DISTINCT entity_id) as file_count
            FROM claims
            WHERE claim_type = 'person_present'
            AND value_ref_id IS NULL
            AND status != 'rejected'
            AND value_text IS NOT NULL
            GROUP BY value_text
            ORDER BY file_count DESC
        """).fetchall()
    return [dict(r) for r in rows]


@router.get("/persons/list")
def persons_list():
    """Liste de toutes les personnes (pour les selects de l'UI)."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT p.id, p.name, p.role, gt.dossard
            FROM persons p
            LEFT JOIN LATERAL (
                SELECT gt2.dossard FROM gps_trackers gt2
                WHERE gt2.person_id = p.id ORDER BY gt2.id LIMIT 1
            ) gt ON TRUE
            ORDER BY p.name
        """).fetchall()
    return [dict(r) for r in rows]


@router.post("/persons")
def create_person(body: dict = Body(...)):
    """Crée une nouvelle personne."""
    name = body.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="name requis")
    role = body.get("role", "participant")
    description = body.get("description", "")
    with db.get_db() as conn:
        existing = conn.execute("SELECT id FROM persons WHERE name = ?", (name,)).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail=f"La personne '{name}' existe déjà (id={existing['id']})")
        row = conn.execute("""
            INSERT INTO persons (name, role, description, identity_confidence, created_at, updated_at)
            VALUES (?, ?, ?, 1.0, NOW(), NOW())
            RETURNING id, name, role
        """, (name, role, description)).fetchone()
    return dict(row)


@router.put("/persons/link-claims")
def link_claims_to_person(body: dict = Body(...), validated_by: str = Query(default="ui-link")):
    """Link raw claims to an existing person.

    Correctif audit (2_AUDIT.md §D, violation ①, source api.py:1301-1318) : cet
    endpoint reste un UPDATE en place sur `claims.value_ref_id` — exception ASSUMÉE
    à la règle claims « jamais modifier, seulement rejeter/remplacer ». Justification :
    on ne touche jamais un claim déjà résolu (portée strictement limitée à
    `value_ref_id IS NULL`) et on ne réécrit aucune valeur métier (`value_text` ne
    bouge pas) — on se contente de RÉSOUDRE une référence jusque-là NULL vers la
    personne identifiée. C'est un remplissage, pas une correction de valeur.
    Ce que l'audit reprochait, et qui est corrigé ici, c'est l'absence de traçabilité :
    `validated_by`/`validated_at` sont désormais renseignés sur l'UPDATE.
    """
    value_text = body.get("value_text", "").strip()
    person_id = body.get("person_id")
    if not value_text or not person_id:
        return {"error": "value_text and person_id are required"}
    with db.get_db() as conn:
        result = conn.execute("""
            UPDATE claims
            SET value_ref_id = ?, value_ref_type = 'persons',
                validated_by = ?, validated_at = NOW()
            WHERE claim_type IN ('person_present', 'speaker_identity')
            AND value_text = ?
            AND value_ref_id IS NULL
        """, (person_id, validated_by, value_text))
        # NB portage : la source (api.py:1316) appelait ici conn.connection.commit(),
        # un attribut qui n'existe pas sur PgConnectionWrapper — même bug mort que
        # create_claim ci-dessus. Omis pour la même raison.
        count = result.rowcount
    return {"updated": count}
