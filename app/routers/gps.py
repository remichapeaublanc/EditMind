"""Traces GPS, trackers et trophy points — porté au Jalon 2 depuis l'ancien
monolithe routes/api.py (repérés par grep `gps`/`trophy` dans api.py).

Périmètre : `/gps/stats`, `/gps/overview`, `/gps/trackers` (+ `/raw`, PATCH),
`/gps/tracks` (+ `/geojson`), `/gps/proximity` (co-présence, chemin pré-calculé
via `gps_copresence` + repli temps réel), `/gps/day_labels`, `/trophy/points`.
Toutes requêtes en lecture seule sauf `PATCH /gps/trackers/{id}` (édition libre
de métadonnées tracker — hors périmètre de la règle claims, ne touche pas `claims`).

Écart de portage : la source définissait DEUX fois `GET /gps/trackers`
(api.py:2865 et api.py:3126, même nom de fonction Python `gps_trackers_list`).
FastAPI/Starlette route sur le premier `Route` enregistré qui matche : la
définition de la ligne 2865 (avec stats agrégées `track_count`/`total_distance_km`)
est donc la seule jamais atteinte en pratique — celle de la ligne 3126 (liste nue
pour autocomplete) était du code mort inatteignable. Seule la version 2865 est
portée ici.
"""

from fastapi import APIRouter, HTTPException, Query

from core import db

router = APIRouter(prefix="/api", tags=["gps"])


@router.get("/gps/stats")
def gps_stats(day: str = "", category: str = "", search: str = ""):
    """Statistiques GPS réactives aux filtres de la vue d'ensemble."""
    with db.get_db() as conn:
        cat_clauses = []
        cat_params = []
        if category == "_participant":
            cat_clauses.append("v.type = 'participant'")
        elif category == "_staff":
            cat_clauses.append("v.type = 'staff'")
        elif category:
            cat_clauses.append("v.subcategory = %s")
            cat_params.append(category)
        if search:
            cat_clauses.append("COALESCE(v.person_name, v.display_name) ILIKE %s")
            cat_params.append(f"%{search}%")
        cat_where = ("WHERE " + " AND ".join(cat_clauses)) if cat_clauses else ""

        if day:
            sql = f"""
                SELECT
                    COUNT(DISTINCT v.id)                        AS nb_trackers,
                    1                                           AS nb_jours,
                    CAST(COALESCE(SUM(tr.distance_km), 0) AS FLOAT) AS dist_totale,
                    COUNT(DISTINCT v.subcategory)               AS nb_categories
                FROM v_gps_tracker_full v
                LEFT JOIN gps_tracks tr ON tr.tracker_id = v.id AND tr.day_label = %s
                {cat_where}
            """
            params = [day] + cat_params
        else:
            sql = f"""
                SELECT
                    COUNT(DISTINCT v.id)                        AS nb_trackers,
                    COUNT(DISTINCT tr.day_label)                AS nb_jours,
                    CAST(COALESCE(SUM(tr.distance_km), 0) AS FLOAT) AS dist_totale,
                    COUNT(DISTINCT v.subcategory)               AS nb_categories
                FROM v_gps_tracker_full v
                LEFT JOIN gps_tracks tr ON tr.tracker_id = v.id
                {cat_where}
            """
            params = cat_params

        stats = conn.execute(sql, params).fetchone()
    return dict(stats)


@router.get("/gps/overview")
def gps_overview(
    day: str = "",
    category: str = "",
    search: str = "",
    sort: str = "dossard",
    dir: str = "asc",
    page: int = 1,
    per_page: int = 10,
):
    """Vue d'ensemble GPS avec filtres, tri, pagination et classement."""
    valid_sorts = {"dossard", "nom", "categorie", "distance", "rang_jour", "rang_general"}
    if sort not in valid_sorts:
        sort = "dossard"
    dir_sql = "DESC" if dir.lower() == "desc" else "ASC"
    per_page = max(1, min(per_page, 500))
    page = max(1, page)
    offset = (page - 1) * per_page

    # Jours compétitifs J1-J7 (ont un classement race_results)
    RACE_DAYS = {"J1", "J2", "J3", "J4", "J5", "J6", "J7"}
    # Tous les jours GPS spécifiques (y compris avant-course et J0)
    GPS_DAYS = RACE_DAYS | {"J0", "Etape-Ultimate"}
    has_race_day = day in RACE_DAYS
    has_gps_day = day in GPS_DAYS

    with db.get_db() as conn:
        # Construire la requête principale
        if has_race_day:
            # Jour compétitif : distance du jour + rang du jour + rang général cumulé
            base_sql = """
                SELECT
                    v.id, v.display_name, v.dossard, v.type, v.subcategory,
                    COALESCE(v.person_name, v.display_name) AS nom,
                    CAST(COALESCE(tr.distance_km, 0) AS FLOAT) AS distance_km,
                    rr.position                              AS rang_jour,
                    rs.general_rank                          AS rang_general,
                    rs.general_points_cumul,
                    gt.dnf_day_label
                FROM v_gps_tracker_full v
                JOIN gps_trackers gt ON gt.id = v.id
                LEFT JOIN gps_tracks tr
                    ON tr.tracker_id = v.id AND tr.day_label = %s
                LEFT JOIN race_results rr
                    ON rr.bib_number = v.dossard AND rr.stage_code = %s
                LEFT JOIN v_race_standings rs
                    ON rs.bib_number = v.dossard AND rs.stage_code = %s
            """
            day_params = [day, day, day]
        elif has_gps_day:
            # Jour GPS sans classement (J0, Avant course) : distance du jour uniquement
            base_sql = """
                SELECT
                    v.id, v.display_name, v.dossard, v.type, v.subcategory,
                    COALESCE(v.person_name, v.display_name) AS nom,
                    CAST(COALESCE(tr.distance_km, 0) AS FLOAT) AS distance_km,
                    NULL::integer                            AS rang_jour,
                    NULL::integer                            AS rang_general,
                    NULL::integer                            AS general_points_cumul,
                    gt.dnf_day_label
                FROM v_gps_tracker_full v
                JOIN gps_trackers gt ON gt.id = v.id
                LEFT JOIN gps_tracks tr
                    ON tr.tracker_id = v.id AND tr.day_label = %s
            """
            day_params = [day]
        else:
            # Tous les jours : distance totale + rang général final (J7)
            base_sql = """
                SELECT
                    v.id, v.display_name, v.dossard, v.type, v.subcategory,
                    COALESCE(v.person_name, v.display_name) AS nom,
                    CAST(COALESCE(SUM(tr.distance_km), 0) AS FLOAT) AS distance_km,
                    NULL::integer                            AS rang_jour,
                    rs.general_rank                          AS rang_general,
                    rs.general_points_cumul,
                    gt.dnf_day_label
                FROM v_gps_tracker_full v
                JOIN gps_trackers gt ON gt.id = v.id
                LEFT JOIN gps_tracks tr ON tr.tracker_id = v.id
                LEFT JOIN (
                    SELECT bib_number, general_rank, general_points_cumul
                    FROM v_race_standings WHERE stage_code = 'J7'
                ) rs ON rs.bib_number = v.dossard
            """
            day_params = []

        # Filtres : catégorie, recherche par nom
        where_clauses = []
        where_params = []
        if category == "_participant":
            where_clauses.append("v.type = 'participant'")
        elif category == "_staff":
            where_clauses.append("v.type = 'staff'")
        elif category:
            where_clauses.append("v.subcategory = %s")
            where_params.append(category)
        if search:
            where_clauses.append("COALESCE(v.person_name, v.display_name) ILIKE %s")
            where_params.append(f"%{search}%")

        where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

        # GROUP BY uniquement pour la vue "tous les jours" (SUM de distances)
        if not has_race_day and not has_gps_day:
            group_by = """
                GROUP BY v.id, v.display_name, v.dossard, v.type, v.subcategory,
                         COALESCE(v.person_name, v.display_name),
                         rs.general_rank, rs.general_points_cumul, gt.dnf_day_label
            """
        else:
            group_by = ""

        # Mapping tri → colonne SQL
        sort_col_map = {
            "dossard":      ("v.dossard", True),
            "nom":          ("nom", False),
            "categorie":    ("v.subcategory, v.type", False),
            "distance":     ("distance_km", False),
            "rang_jour":    ("rang_jour", True),
            "rang_general": ("rang_general", True),
        }
        sort_col, nulls_last = sort_col_map.get(sort, ("v.dossard", True))
        nulls_clause = "NULLS LAST" if nulls_last else ""
        order_sql = f"ORDER BY {sort_col} {dir_sql} {nulls_clause}"

        full_sql = f"{base_sql} {where_sql} {group_by} {order_sql}"
        all_params = day_params + where_params

        rows = conn.execute(full_sql, all_params).fetchall()
        total = len(rows)
        page_rows = rows[offset: offset + per_page]

        # Stats réactives aux filtres courants (réutilise la même logique que /gps/stats)
        cat_clauses = []
        cat_params = []
        if category == "_participant":
            cat_clauses.append("v.type = 'participant'")
        elif category == "_staff":
            cat_clauses.append("v.type = 'staff'")
        elif category:
            cat_clauses.append("v.subcategory = %s")
            cat_params.append(category)
        if search:
            cat_clauses.append("COALESCE(v.person_name, v.display_name) ILIKE %s")
            cat_params.append(f"%{search}%")
        cat_where = ("WHERE " + " AND ".join(cat_clauses)) if cat_clauses else ""

        if day:
            stats_sql = f"""
                SELECT COUNT(DISTINCT v.id) AS nb_trackers,
                    1 AS nb_jours,
                    CAST(COALESCE(SUM(tr.distance_km), 0) AS FLOAT) AS dist_totale,
                    COUNT(DISTINCT v.subcategory) AS nb_categories
                FROM v_gps_tracker_full v
                LEFT JOIN gps_tracks tr ON tr.tracker_id = v.id AND tr.day_label = %s
                {cat_where}
            """
            stats_params = [day] + cat_params
        else:
            stats_sql = f"""
                SELECT COUNT(DISTINCT v.id) AS nb_trackers,
                    COUNT(DISTINCT tr.day_label) AS nb_jours,
                    CAST(COALESCE(SUM(tr.distance_km), 0) AS FLOAT) AS dist_totale,
                    COUNT(DISTINCT v.subcategory) AS nb_categories
                FROM v_gps_tracker_full v
                LEFT JOIN gps_tracks tr ON tr.tracker_id = v.id
                {cat_where}
            """
            stats_params = cat_params

        stats = conn.execute(stats_sql, stats_params).fetchone()

        categories = conn.execute("""
            SELECT DISTINCT subcategory FROM v_gps_tracker_full
            WHERE subcategory IS NOT NULL ORDER BY subcategory
        """).fetchall()

        day_labels = conn.execute("""
            SELECT DISTINCT day_label FROM gps_tracks ORDER BY day_label
        """).fetchall()

    return {
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": max(1, -(-total // per_page)),
        "items": [dict(r) for r in page_rows],
        "stats": dict(stats),
        "categories": [r["subcategory"] for r in categories],
        "day_labels": [r["day_label"] for r in day_labels],
    }


@router.get("/gps/trackers")
def gps_trackers_list():
    """Liste des trackers avec stats agrégées.
    Utilise persons.name (Prénom NOM) quand disponible, sinon display_name (fallback staff)."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT t.id, t.dossard, t.category,
                   COALESCE(p.name, t.display_name) AS display_name,
                   COUNT(tr.id) AS track_count,
                   COALESCE(SUM(tr.distance_km), 0) AS total_distance_km
            FROM gps_trackers t
            LEFT JOIN persons p ON p.id = t.person_id
            LEFT JOIN gps_tracks tr ON tr.tracker_id = t.id
            GROUP BY t.id, t.dossard, t.category, p.name, t.display_name
            ORDER BY t.dossard NULLS LAST, COALESCE(p.name, t.display_name)
        """).fetchall()
    return [dict(r) for r in rows]


@router.get("/gps/trackers/raw")
def gps_trackers_raw():
    """Liste des trackers avec display_name brut (non écrasé par persons.name).
    Utilisé par la page de gestion pour édition."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT t.id, t.dossard, t.category, t.display_name,
                   p.name  AS person_name,
                   p.id    AS person_id,
                   COUNT(tr.id) AS track_count,
                   COALESCE(SUM(tr.distance_km), 0) AS total_distance_km
            FROM gps_trackers t
            LEFT JOIN persons p ON p.id = t.person_id
            LEFT JOIN gps_tracks tr ON tr.tracker_id = t.id
            GROUP BY t.id, t.dossard, t.category, t.display_name, p.name, p.id
            ORDER BY t.category, t.dossard NULLS LAST, t.display_name
        """).fetchall()
    return [dict(r) for r in rows]


@router.patch("/gps/trackers/{tracker_id}")
def update_tracker(tracker_id: int, payload: dict):
    """Modifie le display_name et/ou la catégorie d'un tracker."""
    allowed = {"display_name", "category"}
    updates = {k: v for k, v in payload.items() if k in allowed}
    if not updates:
        raise HTTPException(status_code=400, detail="Aucun champ modifiable fourni")

    set_clause = ", ".join(f"{k} = ?" for k in updates)
    params = list(updates.values()) + [tracker_id]

    with db.get_db() as conn:
        conn.execute(f"UPDATE gps_trackers SET {set_clause} WHERE id = ?", params)
        row = conn.execute("""
            SELECT id, dossard, category, display_name FROM gps_trackers WHERE id = ?
        """, (tracker_id,)).fetchone()
    return dict(row) if row else {}


@router.get("/gps/tracks")
def gps_tracks_list(tracker_id: int = None):
    """Liste des tracks, optionnellement filtrée par tracker."""
    where = ""
    params = ()
    if tracker_id is not None:
        where = "WHERE tracker_id = ?"
        params = (tracker_id,)
    with db.get_db() as conn:
        rows = conn.execute(f"""
            SELECT id, tracker_id, day_label, point_count, distance_km, started_at, ended_at
            FROM gps_tracks {where}
            ORDER BY started_at
        """, params).fetchall()
    return [dict(r) for r in rows]


@router.get("/gps/tracks/geojson")
def gps_tracks_geojson(
    stage: str = None,
    category: str = None,
    tracker_id: int = None,
    tracker_ids: str = None,   # comma-separated IDs for compare mode, e.g. "91,102"
    max_tracks: int = Query(default=10, ge=0, le=2000),
    simplified: bool = Query(default=False),
):
    """GeoJSON FeatureCollection de traces GPS — points moving uniquement.

    1 trace = 1 participant × 1 étape.
    max_tracks=0 → illimité (plafonné à 2000 en interne).
    stage vide → course uniquement (J0-J7). Avant-course = "Etape-Ultimate".
    Seuls les points gap_type='moving' sont inclus (gps_error, stationary, DNF exclus).
    simplified=True → sous-échantillonnage ~200 pts/trace + anti-bateau (coupure à 50 km).
    Exclusions automatiques :
      - distance < 4 km (bruit GPS)
    Retourne total (matching), shown (affiché effectivement).
    """
    # Catégories participants vs staff (hardcodées — valeurs fixes en base)
    PARTICIPANT_CATS = "'ultimate', '-500', '500-1000', '+1000'"
    STAFF_CATS = "'orga', 'video', 'mecanique', 'medical', 'accompagnant'"
    COURSE_DAYS = "'J0','J1','J2','J3','J4','J5','J6','J7'"

    # Ordre des jours de course pour comparaison DNF
    RACE_DAYS_ORDERED = "ARRAY['J0','J1','J2','J3','J4','J5','J6','J7']::text[]"

    where_clauses = [
        # Règle 4 km : exclut le bruit GPS
        "(t.distance_km IS NULL OR t.distance_km >= 4)",
        # DÉSACTIVÉ — base nettoyée (session 9-10), ce filtre n'est jamais déclenché
        # "NOT (t.distance_km > 100 AND t.point_count < 10)",
        # Filtre abandons (DNF) : si le tracker a un dnf_day_label,
        # on n'affiche pas les étapes de course APRÈS ce jour (le jour d'abandon
        # lui-même est conservé car le participant était encore en course).
        f"""NOT (
            tr.dnf_day_label IS NOT NULL
            AND t.day_label IN ({COURSE_DAYS})
            AND tr.dnf_day_label IN ({COURSE_DAYS})
            AND ARRAY_POSITION({RACE_DAYS_ORDERED}, t.day_label)
                > ARRAY_POSITION({RACE_DAYS_ORDERED}, tr.dnf_day_label)
        )""",
    ]
    params = []

    # Filtre étape : vide → course uniquement (J0-J7, pas l'avant-course)
    if stage:
        where_clauses.append("t.day_label = ?")
        params.append(stage)
    else:
        where_clauses.append(f"t.day_label IN ({COURSE_DAYS})")

    if category == "_participant":
        where_clauses.append(f"tr.category IN ({PARTICIPANT_CATS})")
    elif category == "_staff":
        where_clauses.append(f"tr.category IN ({STAFF_CATS})")
    elif category:
        where_clauses.append("tr.category = ?")
        params.append(category)

    # tracker_ids (compare mode) takes precedence over tracker_id + category
    compare_ids = None
    if tracker_ids:
        try:
            compare_ids = [int(x.strip()) for x in tracker_ids.split(",") if x.strip()]
        except ValueError:
            compare_ids = None
    if compare_ids:
        placeholders = ", ".join(["?"] * len(compare_ids))
        where_clauses.append(f"tr.id IN ({placeholders})")
        params.extend(compare_ids)
    elif tracker_id is not None:
        where_clauses.append("tr.id = ?")
        params.append(tracker_id)

    where_sql = "WHERE " + " AND ".join(where_clauses)
    # Compare mode: load all matching tracks (no limit)
    limit_val = 2000 if compare_ids else (max_tracks if max_tracks > 0 else 2000)

    with db.get_db() as conn:
        # Compte total des traces correspondant aux filtres (avant limite)
        count_row = conn.execute(f"""
            SELECT COUNT(*) AS total
            FROM gps_tracks t
            JOIN gps_trackers tr ON tr.id = t.tracker_id
            {where_sql}
        """, tuple(params)).fetchone()
        total_count = count_row["total"] if count_row else 0

        # Récupère les traces (triées par richesse GPS, limitées)
        # persons.name prioritaire sur display_name (source de vérité = table persons)
        tracks = conn.execute(f"""
            SELECT t.id AS track_id, t.day_label, t.distance_km, t.point_count,
                   tr.id AS tracker_id,
                   COALESCE(p.name, tr.display_name) AS display_name,
                   tr.category, tr.dossard
            FROM gps_tracks t
            JOIN gps_trackers tr ON tr.id = t.tracker_id
            LEFT JOIN persons p ON p.id = tr.person_id
            {where_sql}
            ORDER BY t.point_count DESC
            LIMIT ?
        """, tuple(params) + (limit_val,)).fetchall()

        # ── Mode simplifié : haversine pour anti-bateau ──────────────────────
        import math as _math

        def _hav_km(lat1, lon1, lat2, lon2):
            R = 6371.0
            dlat = _math.radians(lat2 - lat1)
            dlon = _math.radians(lon2 - lon1)
            a = (_math.sin(dlat / 2) ** 2
                 + _math.cos(_math.radians(lat1)) * _math.cos(_math.radians(lat2))
                 * _math.sin(dlon / 2) ** 2)
            return 2.0 * R * _math.asin(_math.sqrt(min(1.0, a)))
        # ─────────────────────────────────────────────────────────────────────

        features = []
        tracks_shown = 0
        for track in tracks:
            # Points moving uniquement — sans sous-échantillonnage par défaut
            raw_points = conn.execute("""
                SELECT lat, lon, recorded_at
                FROM gps_points
                WHERE track_id = ? AND gap_type = 'moving'
                ORDER BY recorded_at
            """, (track["track_id"],)).fetchall()

            if len(raw_points) < 2:
                continue

            if simplified:
                # Étape 1 — Anti-bateau sur les points ORIGINAUX (avant sous-échantillonnage)
                # Coupe là où deux points consécutifs sont > 100 km (bateau, avion, gap GPS long)
                # Seuil 100 km : p99.5 des gaps légitimes Maroc ≈ 60-70 km, marge conservatrice
                segs_raw, cur = [], [raw_points[0]]
                for i in range(1, len(raw_points)):
                    if _hav_km(raw_points[i-1]["lat"], raw_points[i-1]["lon"],
                               raw_points[i]["lat"],   raw_points[i]["lon"]) > 100.0:
                        if len(cur) >= 2:
                            segs_raw.append(cur)
                        cur = [raw_points[i]]
                    else:
                        cur.append(raw_points[i])
                if len(cur) >= 2:
                    segs_raw.append(cur)

                # Étape 2 — Sous-échantillonnage : ~150 pts répartis sur l'ensemble des segments
                total_pts = sum(len(s) for s in segs_raw)
                nth = max(1, total_pts // 150)
                segments = []
                for seg in segs_raw:
                    if nth > 1:
                        sub = (
                            [seg[0]]
                            + [seg[i] for i in range(1, len(seg) - 1) if i % nth == 0]
                            + [seg[-1]]
                        )
                    else:
                        sub = seg
                    if len(sub) >= 2:
                        segments.append([[p["lon"], p["lat"]] for p in sub])
            else:
                segments = [[[p["lon"], p["lat"]] for p in raw_points]]

            if not segments:
                continue

            tracks_shown += 1
            props = {
                "tracker_id":  track["tracker_id"],
                "name":        track["display_name"],
                "category":    track["category"],
                "dossard":     track["dossard"],
                "stage":       track["day_label"],
                "distance_km": float(track["distance_km"]) if track["distance_km"] else 0,
                "points":      track["point_count"],
            }
            # Une trace peut générer plusieurs features si elle est découpée
            for coords in segments:
                features.append({
                    "type": "Feature",
                    "geometry": {"type": "LineString", "coordinates": coords},
                    "properties": props,
                })

    return {
        "type": "FeatureCollection",
        "total": total_count,
        "shown": tracks_shown,
        "features": features,
    }


# ---- GPS Co-presence pre-calculated helpers (P13, session 14) ----
_GPS_DURATION_COLS = {
    100: 'duration_100m_s',
    500: 'duration_500m_s',
    1000: 'duration_1000m_s',
    2000: 'duration_2000m_s',
    5000: 'duration_5000m_s',
    10000: 'duration_10000m_s',
}


def _get_gps_duration_col(max_distance: int) -> str:
    """Map max_distance to the appropriate pre-calculated duration column."""
    for threshold in sorted(_GPS_DURATION_COLS.keys()):
        if max_distance <= threshold:
            return _GPS_DURATION_COLS[threshold]
    return _GPS_DURATION_COLS[10000]


@router.get("/gps/proximity")
def gps_proximity(
    tracker_id: int = Query(...),
    max_distance: int = Query(default=1000, le=10000),
    stage: str = None,
    hour: str = None,
    range_min: int = Query(default=30, ge=5, le=120),
):
    """Find trackers co-present with the given tracker in space and time.

    Boundary approach for hour filter (P3 — 2026-04-10):
      When a tracker is stationary it emits very few GPS points. A 1h window
      may contain 0 or 1 reference points, giving only 20 min of coverage.

      Fix: use boundary points OUTSIDE the window as anchors.
        - last valid ref point before T_start
        - all ref points inside [T_start, T_end] (1/min subsampling)
        - first valid ref point after T_end
      Then clip each point segment to [T_start, T_end] in Python.

      Example: V01 has points at 10:00, 12:45, 14:15.  Window = [12:30, 13:30].
        10:00 covers max(10:00, 12:30) to min(12:45, 13:30) = 12:30 to 12:45 = 15 min
        12:45 covers max(12:45, 12:30) to min(14:15, 13:30) = 12:45 to 13:30 = 45 min
        Total = 60 min = full window even with a single interior point.

    P0 (2026-04-09): gap_type IN (moving, stationary) on both ref and candidates.
    P2 (2026-04-09): candidate point selection ordered by temporal proximity first.
    """
    # ── P13: Pre-calculated path (no hour filter) ──────────────────────────
    if not (hour and hour.strip()):
        # Fast path: read from gps_copresence table
        day_label = stage if stage else 'ALL'
        duration_col = _get_gps_duration_col(max_distance)

        with db.get_db() as conn:
            ref_info = conn.execute("""
                SELECT COALESCE(p.name, t.display_name) AS display_name,
                       t.dossard, t.category
                FROM gps_trackers t
                LEFT JOIN persons p ON p.id = t.person_id
                WHERE t.id = ?
            """, (tracker_id,)).fetchone()
            if not ref_info:
                return {"results": [], "error": "Tracker introuvable"}

            # Check if pre-calculated data exists for this day_label
            check = conn.execute(
                "SELECT 1 FROM gps_copresence WHERE day_label = ? LIMIT 1",
                (day_label,)
            ).fetchone()

            if check:
                result_rows = conn.execute(f"""
                    SELECT
                        tr.id AS tracker_id,
                        COALESCE(p.name, tr.display_name) AS display_name,
                        tr.category, tr.dossard,
                        gc.min_distance_m,
                        gc.{duration_col} AS duration_s,
                        gc.closest_at,
                        gc.n_events
                    FROM gps_copresence gc
                    JOIN gps_trackers tr ON tr.id = CASE
                        WHEN gc.tracker_a_id = ? THEN gc.tracker_b_id
                        ELSE gc.tracker_a_id
                    END
                    LEFT JOIN persons p ON p.id = tr.person_id
                    WHERE (gc.tracker_a_id = ? OR gc.tracker_b_id = ?)
                      AND gc.day_label = ?
                      AND gc.min_distance_m <= ?
                    ORDER BY gc.min_distance_m
                    LIMIT 50
                """, (tracker_id, tracker_id, tracker_id, day_label, max_distance)
                ).fetchall()

                results = []
                for row in result_rows:
                    closest_time_str = None
                    if row["closest_at"]:
                        try:
                            closest_time_str = row["closest_at"].strftime("%H:%M")
                        except Exception:
                            closest_time_str = str(row["closest_at"])[11:16]
                    results.append({
                        "tracker_id":     row["tracker_id"],
                        "name":           row["display_name"],
                        "category":       row["category"],
                        "dossard":        row["dossard"],
                        "min_distance_m": int(row["min_distance_m"]),
                        "duration_min":   int((row["duration_s"] or 0) / 60),
                        "closest_time":   closest_time_str,
                    })

                results.sort(key=lambda x: x["min_distance_m"])
                return {
                    "results":          results,
                    "ref_name":         ref_info["display_name"],
                    "ref_dossard":      ref_info["dossard"],
                    "stage":            stage,
                    "hour":             None,
                    "range_min":        range_min,
                    "max_distance_m":   max_distance,
                    "ref_points_count": 0,
                    "source":           "precalculated",
                }
            # else: fall through to brute-force below

    # ── Brute-force path (hour filter or no pre-calculated data) ─────────

    from datetime import datetime, timezone, timedelta
    import math

    MOROCCO_OFFSET = timedelta(hours=1)   # UTC+1 in winter (February)

    # Parse hour string
    hour_label = None
    start_min = end_min = None
    if hour and hour.strip():
        try:
            h_clean = hour.strip().lower().replace("h", ":").rstrip(":")
            parts = h_clean.split(":", 1) if ":" in h_clean else [h_clean, "0"]
            base_h = int(parts[0])
            base_m = int(parts[1]) if parts[1] else 0
            base_minutes = base_h * 60 + base_m
            start_min = max(0, base_minutes - range_min)
            end_min   = min(23 * 60 + 59, base_minutes + range_min)
            hour_label = f"{base_h:02d}:{base_m:02d}"
        except (ValueError, IndexError):
            pass

    stage_filter_ref  = " AND t.day_label = ?"  if stage else ""
    stage_filter_cand = " AND ct.day_label = ?" if stage else ""
    stage_params: tuple = (stage,) if stage else ()

    with db.get_db() as conn:
        # ── 0. Reference tracker info ─────────────────────────────────────────
        ref_info = conn.execute("""
            SELECT COALESCE(p.name, t.display_name) AS display_name,
                   t.dossard, t.category
            FROM gps_trackers t
            LEFT JOIN persons p ON p.id = t.person_id
            WHERE t.id = ?
        """, (tracker_id,)).fetchone()
        if not ref_info:
            return {"results": [], "error": "Tracker introuvable"}

        # ── 1. Build reference points with seg_s ──────────────────────────────
        ref_with_seg = []   # list of (lat, lon, ts_aware, seg_s_seconds)

        if start_min is not None:
            # Need a sample point to determine the Morocco date
            sample = conn.execute(f"""
                SELECT p.recorded_at FROM gps_points p
                JOIN gps_tracks t ON t.id = p.track_id
                WHERE t.tracker_id = ? {stage_filter_ref}
                  AND p.gap_type IN ('moving', 'stationary')
                ORDER BY p.recorded_at LIMIT 1
            """, (tracker_id,) + stage_params).fetchone()

            if not sample:
                return {"results": [], "error": "Aucun point GPS trouve pour ces criteres"}

            # Compute T_start and T_end as naive UTC (Morocco - 1h)
            ts0 = sample["recorded_at"]
            if ts0.tzinfo is None:
                ts0 = ts0.replace(tzinfo=timezone.utc)
            morocco_date = (ts0 + MOROCCO_OFFSET).date()

            def _morocco_to_utc_naive(date, total_min):
                h, m = divmod(int(total_min), 60)
                return datetime(date.year, date.month, date.day, min(h, 23), m, 0) - MOROCCO_OFFSET

            t_start = _morocco_to_utc_naive(morocco_date, start_min)
            t_end   = _morocco_to_utc_naive(morocco_date, end_min)

            # Fetch: [last before window] UNION ALL [1/min in window] UNION ALL [first after window]
            # DISTINCT ON inside UNION requires a subquery wrapper (PostgreSQL restriction)
            raw = conn.execute(f"""
                (SELECT lat, lon, recorded_at
                 FROM gps_points p JOIN gps_tracks t ON t.id = p.track_id
                 WHERE t.tracker_id = ? {stage_filter_ref}
                   AND p.gap_type IN ('moving', 'stationary')
                   AND p.recorded_at < ?::timestamptz
                 ORDER BY p.recorded_at DESC LIMIT 1)
                UNION ALL
                (SELECT lat, lon, recorded_at FROM (
                    SELECT DISTINCT ON (date_trunc('minute', p.recorded_at))
                        p.lat AS lat, p.lon AS lon, p.recorded_at
                    FROM gps_points p JOIN gps_tracks t ON t.id = p.track_id
                    WHERE t.tracker_id = ? {stage_filter_ref}
                      AND p.gap_type IN ('moving', 'stationary')
                      AND p.recorded_at >= ?::timestamptz
                      AND p.recorded_at <= ?::timestamptz
                    ORDER BY date_trunc('minute', p.recorded_at), p.recorded_at
                ) sub_window)
                UNION ALL
                (SELECT lat, lon, recorded_at
                 FROM gps_points p JOIN gps_tracks t ON t.id = p.track_id
                 WHERE t.tracker_id = ? {stage_filter_ref}
                   AND p.gap_type IN ('moving', 'stationary')
                   AND p.recorded_at > ?::timestamptz
                 ORDER BY p.recorded_at ASC LIMIT 1)
                ORDER BY recorded_at
            """,
                (tracker_id,) + stage_params + (t_start,) +
                (tracker_id,) + stage_params + (t_start, t_end) +
                (tracker_id,) + stage_params + (t_end,)
            ).fetchall()

            # Deduplicate (lower boundary may coincide with a window point)
            seen_ts = set()
            rows = []
            for r in raw:
                k = r["recorded_at"]
                if k not in seen_ts:
                    seen_ts.add(k)
                    rows.append(r)

            if not rows:
                return {"results": [], "error": "Aucun point GPS trouve pour ces criteres"}

            # Add UTC tzinfo for arithmetic
            t_start_tz = t_start.replace(tzinfo=timezone.utc)
            t_end_tz   = t_end.replace(tzinfo=timezone.utc)

            # Compute seg_s clipped to [T_start, T_end]
            for i, r in enumerate(rows):
                r_ts = r["recorded_at"]
                if r_ts.tzinfo is None:
                    r_ts = r_ts.replace(tzinfo=timezone.utc)
                # Next point timestamp (or T_end if this is the last)
                n_ts = rows[i + 1]["recorded_at"] if i < len(rows) - 1 else t_end_tz
                if n_ts.tzinfo is None:
                    n_ts = n_ts.replace(tzinfo=timezone.utc)
                seg_start = max(r_ts, t_start_tz)
                seg_end   = min(n_ts, t_end_tz)
                seg_s     = max(0, int((seg_end - seg_start).total_seconds()))
                if seg_s > 0:
                    ref_with_seg.append((float(r["lat"]), float(r["lon"]), r_ts, seg_s))

        else:
            # No hour filter: all points for this stage, 1200s cap (standard approach)
            raw = conn.execute(f"""
                SELECT DISTINCT ON (date_trunc('minute', p.recorded_at))
                    p.lat, p.lon, p.recorded_at
                FROM gps_points p JOIN gps_tracks t ON t.id = p.track_id
                WHERE t.tracker_id = ? {stage_filter_ref}
                  AND p.gap_type IN ('moving', 'stationary')
                ORDER BY date_trunc('minute', p.recorded_at), p.recorded_at
            """, (tracker_id,) + stage_params).fetchall()
            rows = list(raw)
            for i, r in enumerate(rows):
                r_ts = r["recorded_at"]
                if r_ts.tzinfo is None:
                    r_ts = r_ts.replace(tzinfo=timezone.utc)
                if i < len(rows) - 1:
                    n_ts = rows[i + 1]["recorded_at"]
                    if n_ts.tzinfo is None:
                        n_ts = n_ts.replace(tzinfo=timezone.utc)
                    seg_s = min(int((n_ts - r_ts).total_seconds()), 1200)
                else:
                    seg_s = 60
                if seg_s > 0:
                    ref_with_seg.append((float(r["lat"]), float(r["lon"]), r_ts, seg_s))

        if not ref_with_seg:
            return {"results": [], "error": "Aucun point GPS trouve pour ces criteres"}

        # ── 2. Bounding box for candidate spatial pre-filter ──────────────────
        lats = [r[0] for r in ref_with_seg]
        lons = [r[1] for r in ref_with_seg]
        avg_lat = (min(lats) + max(lats)) / 2.0
        lat_margin = max_distance / 111000.0 * 1.5
        lon_margin = max_distance / (111000.0 * math.cos(math.radians(avg_lat))) * 1.5
        min_lat = min(lats) - lat_margin
        max_lat = max(lats) + lat_margin
        min_lon = min(lons) - lon_margin
        max_lon = max(lons) + lon_margin

        # ── 3. Proximity SQL — ref points passed as VALUES ────────────────────
        # For each ref point at time T, find the candidate point nearest IN TIME
        # within +-1200s (window large enough for trackers emitting every ~18 min).
        # Then check distance. Sum seg_s for pairs within max_distance.
        vals_ph = ",".join(["(?, ?, ?::timestamptz, ?)"] * len(ref_with_seg))
        vals_params: list = []
        for lat, lon, ts, seg_s in ref_with_seg:
            vals_params.extend([lat, lon, ts, seg_s])

        result_rows = conn.execute(f"""
            WITH ref_data (lat, lon, ts, seg_s) AS (
                VALUES {vals_ph}
            ),
            all_pairs AS (
                SELECT
                    tr.id  AS tracker_id,
                    COALESCE(pers.name, tr.display_name) AS display_name,
                    tr.category, tr.dossard,
                    r.ts, r.seg_s,
                    ABS(EXTRACT(EPOCH FROM (cp.recorded_at - r.ts)))::int AS ts_diff_s,
                    2 * 6371000 * asin(sqrt(
                        power(sin(radians((cp.lat - r.lat) / 2)), 2) +
                        cos(radians(r.lat)) * cos(radians(cp.lat)) *
                        power(sin(radians((cp.lon - r.lon) / 2)), 2)
                    )) AS d
                FROM ref_data r
                JOIN gps_points cp
                    ON cp.recorded_at BETWEEN r.ts - INTERVAL '1200 seconds'
                                          AND r.ts + INTERVAL '1200 seconds'
                   AND cp.gap_type IN ('moving', 'stationary')
                   AND cp.lat BETWEEN ? AND ?
                   AND cp.lon BETWEEN ? AND ?
                JOIN gps_tracks ct ON ct.id = cp.track_id
                    AND ct.tracker_id != ? {stage_filter_cand}
                JOIN gps_trackers tr ON tr.id = ct.tracker_id
                LEFT JOIN persons pers ON pers.id = tr.person_id
            ),
            closest_pair AS (
                SELECT DISTINCT ON (ts, tracker_id)
                    tracker_id, display_name, category, dossard, ts, seg_s, d
                FROM all_pairs
                WHERE d <= ?
                ORDER BY ts, tracker_id, ts_diff_s, d
            )
            SELECT
                tracker_id, display_name, category, dossard,
                MIN(d)                        AS min_dist_m,
                ROUND(SUM(seg_s) / 60.0)      AS close_minutes,
                (array_agg(ts ORDER BY d))[1] AS closest_ts
            FROM closest_pair
            GROUP BY tracker_id, display_name, category, dossard
            ORDER BY MIN(d)
            LIMIT 50
        """,
            vals_params
            + [min_lat, max_lat, min_lon, max_lon, tracker_id] + list(stage_params)
            + [max_distance]
        ).fetchall()

        results = []
        for row in result_rows:
            closest_time_str = None
            if row["closest_ts"]:
                try:
                    closest_time_str = row["closest_ts"].strftime("%H:%M")
                except Exception:
                    closest_time_str = str(row["closest_ts"])[11:16]
            results.append({
                "tracker_id":     row["tracker_id"],
                "name":           row["display_name"],
                "category":       row["category"],
                "dossard":        row["dossard"],
                "min_distance_m": round(row["min_dist_m"]),
                "duration_min":   int(row["close_minutes"] or 0),
                "closest_time":   closest_time_str,
            })

    results.sort(key=lambda x: x["min_distance_m"])
    return {
        "results": results[:50],
        "ref_name":        ref_info["display_name"],
        "ref_dossard":     ref_info["dossard"],
        "stage":           stage,
        "hour":            hour_label,
        "range_min":       range_min,
        "max_distance_m":  max_distance,
        "ref_points_count": len(ref_with_seg),
        "source":           "realtime",
    }


@router.get("/gps/day_labels")
def gps_day_labels():
    """List distinct day labels."""
    with db.get_db() as conn:
        rows = conn.execute(
            "SELECT DISTINCT day_label FROM gps_tracks ORDER BY day_label"
        ).fetchall()
    return [r["day_label"] for r in rows]


# ---------------------------------------------------------------------------
# Trophy points routes
# ---------------------------------------------------------------------------

@router.get("/trophy/points")
def trophy_points(
    stage: str = None,
    type: str = None,
    difficulty: str = None,
):
    """Return Documentary Project GPS points.

    Query params:
      stage      – J0..J7 (optional, can be comma-separated e.g. "J3,J4")
      type       – bivouac | epreuve | waypoint | trace (optional, comma-sep)
      difficulty – vert | rouge | noir (optional, comma-sep)
    """
    with db.get_db() as conn:
        clauses = []
        params = []

        if stage:
            stages = [s.strip() for s in stage.split(",")]
            placeholders = ",".join(["?" for _ in stages])
            clauses.append(f"stage IN ({placeholders})")
            params.extend(stages)

        if type:
            types = [t.strip() for t in type.split(",")]
            placeholders = ",".join(["?" for _ in types])
            clauses.append(f"type IN ({placeholders})")
            params.extend(types)

        if difficulty:
            diffs = [d.strip() for d in difficulty.split(",")]
            placeholders = ",".join(["?" for _ in diffs])
            clauses.append(f"difficulty IN ({placeholders})")
            params.extend(diffs)

        where = "WHERE " + " AND ".join(clauses) if clauses else ""
        sql = f"""
            SELECT id, stage, type, name, lat, lon,
                   difficulty, points_value, description,
                   gpx_url, open_time, close_time, sort_order,
                   track_geojson
            FROM trophy_points
            {where}
            ORDER BY stage, sort_order, type, id
        """
        rows = conn.execute(sql, params).fetchall()

    return [dict(r) for r in rows]
