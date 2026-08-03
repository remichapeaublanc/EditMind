#!/usr/bin/env python3
"""
compute_copresence.py - Pre-calculate GPS co-presence for all tracker pairs.

Replicates the exact logic of /api/gps/proximity:
  - 1/min subsampling per tracker via DISTINCT ON (PostgreSQL)
  - seg_s = seconds to next point, capped at 1200s (60s for last point)
  - Temporal matching: find closest-in-time candidate within ±1200s (bisect)
  - Haversine distance
  - Duration accumulated at 6 thresholds (100m, 500m, 1km, 2km, 5km, 10km)

Usage:
  python compute_copresence.py --all                 # All days + ALL aggregate
  python compute_copresence.py --day J3               # Single day only
  python compute_copresence.py --all --dry-run        # Compute without writing
  python compute_copresence.py --all --force          # Delete existing, recompute
  python compute_copresence.py --all --host 192.168.1.100  # Depuis le Mac / hôte NAS

Portage EditMind (Jalon 2) : la connexion locale (psycopg2.connect direct, env vars
PG_HOST/PG_DB/PG_USER/PG_PASS avec fallback silencieux sur une IP en dur) a été
remplacée par editmind_client (cf. 2_AUDIT.md §D — c'est exactement le pattern de
copier-collé/fallback IP que l'audit signale). Le reste du calcul est inchangé :
toutes les fonctions ci-dessous continuent de travailler sur la connexion psycopg2
native (`execute_values` n'est pas exposé par le wrapper sqlite-style d'editmind_client
— même convention que scripts/voice/group_clusters.py, cf. `conn._conn` dans main()).
"""

import argparse
import bisect
import math
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone

import psycopg2
from psycopg2.extras import execute_values

from editmind_client import get_db

# ============================================================================
# Constants
# ============================================================================

EARTH_RADIUS_M = 6371000
MAX_TIME_WINDOW_S = 1200   # ±20 min for temporal matching
LAST_POINT_SEG_S = 60     # seg_s for last point of a tracker
MAX_SEG_S = 1200           # Cap on seg_s
PROXIMITY_THRESHOLD_M = 10000  # Only store pairs within 10 km
BATCH_SIZE = 500
THRESHOLDS = [100, 500, 1000, 2000, 5000, 10000]


# ============================================================================
# Haversine Distance (matches SQL formula in api.py)
# ============================================================================

def haversine(lat1, lon1, lat2, lon2):
    """Compute Haversine distance in meters between two GPS points."""
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat / 2) ** 2
         + math.cos(math.radians(lat1))
         * math.cos(math.radians(lat2))
         * math.sin(dlon / 2) ** 2)
    return 2 * EARTH_RADIUS_M * math.asin(math.sqrt(a))


# ============================================================================
# Data Loading
# ============================================================================

def load_day_points(conn, day_label):
    """
    Load GPS points for all trackers on a given day, subsampled to 1/min.
    Uses PostgreSQL DISTINCT ON (matching the API's approach exactly).
    seg_s is computed in Python across all tracks of the same tracker.

    Returns: {tracker_id: [(lat, lon, epoch_s, seg_s), ...]}
    """
    cur = conn.cursor()
    # DISTINCT ON (tracker_id, minute) — exactly like the API endpoint
    cur.execute("""
        SELECT DISTINCT ON (gt.tracker_id, date_trunc('minute', gp.recorded_at))
            gt.tracker_id,
            gp.lat,
            gp.lon,
            EXTRACT(EPOCH FROM gp.recorded_at) AS epoch_s
        FROM gps_points gp
        JOIN gps_tracks gt ON gp.track_id = gt.id
        WHERE gt.day_label = %s
          AND gp.gap_type IN ('moving', 'stationary')
        ORDER BY gt.tracker_id, date_trunc('minute', gp.recorded_at), gp.recorded_at
    """, (day_label,))
    rows = cur.fetchall()
    cur.close()

    # Group by tracker_id
    raw_points = defaultdict(list)
    for tracker_id, lat, lon, epoch_s in rows:
        raw_points[tracker_id].append((lat, lon, float(epoch_s)))

    # Compute seg_s in Python: time to next point, capped at MAX_SEG_S
    # Last point gets LAST_POINT_SEG_S (matches API behavior exactly)
    tracker_points = {}
    for tid, pts in raw_points.items():
        pts.sort(key=lambda p: p[2])  # sort by time
        result = []
        for i, (lat, lon, t) in enumerate(pts):
            if i < len(pts) - 1:
                seg_s = min(int(pts[i + 1][2] - t), MAX_SEG_S)
            else:
                seg_s = LAST_POINT_SEG_S
            if seg_s > 0:
                result.append((lat, lon, t, seg_s))
        tracker_points[tid] = result

    return tracker_points


def get_day_labels(conn):
    """Fetch all unique day_labels from gps_tracks, ordered."""
    cur = conn.cursor()
    cur.execute("SELECT DISTINCT day_label FROM gps_tracks ORDER BY day_label")
    labels = [row[0] for row in cur.fetchall()]
    cur.close()
    return labels


def get_all_trackers(conn):
    """Fetch all tracker IDs, sorted."""
    cur = conn.cursor()
    cur.execute("SELECT id FROM gps_trackers ORDER BY id")
    ids = [row[0] for row in cur.fetchall()]
    cur.close()
    return ids


# ============================================================================
# Co-Presence Computation
# ============================================================================

def compute_pair(points_a, points_b):
    """
    Compute co-presence between two trackers.
    Uses tracker A as reference, finds closest-in-time point from B.

    Returns dict with min_distance_m, closest_at, duration_*_s, n_events.
    Returns None if no proximity events found.
    """
    if not points_a or not points_b:
        return None

    # Sorted time array for B (for binary search)
    times_b = [p[2] for p in points_b]

    min_dist = float('inf')
    closest_at = None
    durations = {t: 0 for t in THRESHOLDS}
    n_events = 0

    for lat_a, lon_a, time_a, seg_s in points_a:
        # Binary search: find closest-in-time point from B within ±1200s
        idx = bisect.bisect_left(times_b, time_a)
        best_idx = None
        best_dt = MAX_TIME_WINDOW_S + 1

        # Check point at idx (first point >= time_a)
        if idx < len(times_b):
            dt = abs(times_b[idx] - time_a)
            if dt <= MAX_TIME_WINDOW_S and dt < best_dt:
                best_dt = dt
                best_idx = idx

        # Check point at idx-1 (last point < time_a)
        if idx > 0:
            dt = abs(times_b[idx - 1] - time_a)
            if dt <= MAX_TIME_WINDOW_S and dt < best_dt:
                best_dt = dt
                best_idx = idx - 1

        if best_idx is None:
            continue

        lat_b, lon_b, _, _ = points_b[best_idx]
        d = haversine(lat_a, lon_a, lat_b, lon_b)

        if d > PROXIMITY_THRESHOLD_M:
            continue

        # Track minimum distance
        if d < min_dist:
            min_dist = d
            closest_at = time_a

        # Accumulate durations at each threshold
        for t in THRESHOLDS:
            if d <= t:
                durations[t] += seg_s

        n_events += 1

    if n_events == 0:
        return None

    return {
        'min_distance_m': int(round(min_dist)),
        'closest_at': closest_at,
        'duration_100m_s': durations[100],
        'duration_500m_s': durations[500],
        'duration_1000m_s': durations[1000],
        'duration_2000m_s': durations[2000],
        'duration_5000m_s': durations[5000],
        'duration_10000m_s': durations[10000],
        'n_events': n_events,
    }


# ============================================================================
# Database Operations
# ============================================================================

def batch_insert(conn, rows, label):
    """Batch insert copresence rows with ON CONFLICT upsert."""
    if not rows:
        return 0
    cur = conn.cursor()
    try:
        sql = """
        INSERT INTO gps_copresence (
            tracker_a_id, tracker_b_id, day_label,
            min_distance_m, closest_at,
            duration_100m_s, duration_500m_s, duration_1000m_s,
            duration_2000m_s, duration_5000m_s, duration_10000m_s,
            n_events, computed_at
        ) VALUES %s
        ON CONFLICT (tracker_a_id, tracker_b_id, day_label) DO UPDATE SET
            min_distance_m    = EXCLUDED.min_distance_m,
            closest_at        = EXCLUDED.closest_at,
            duration_100m_s   = EXCLUDED.duration_100m_s,
            duration_500m_s   = EXCLUDED.duration_500m_s,
            duration_1000m_s  = EXCLUDED.duration_1000m_s,
            duration_2000m_s  = EXCLUDED.duration_2000m_s,
            duration_5000m_s  = EXCLUDED.duration_5000m_s,
            duration_10000m_s = EXCLUDED.duration_10000m_s,
            n_events          = EXCLUDED.n_events,
            computed_at       = EXCLUDED.computed_at
        """
        execute_values(cur, sql, rows, page_size=BATCH_SIZE)
        conn.commit()
        cur.close()
        return len(rows)
    except Exception as e:
        conn.rollback()
        cur.close()
        print(f"  ERROR insert {label}: {e}", file=sys.stderr)
        raise


def delete_day(conn, day_label):
    """Delete existing copresence rows for a day_label."""
    cur = conn.cursor()
    cur.execute("DELETE FROM gps_copresence WHERE day_label = %s", (day_label,))
    n = cur.rowcount
    conn.commit()
    cur.close()
    return n


# ============================================================================
# Processing
# ============================================================================

def process_day(conn, day_label, all_trackers, force=False, dry_run=False):
    """Process co-presence for a single day. Returns (pairs_evaluated, rows_inserted)."""
    print(f"\n{'='*50}")
    print(f"Day: {day_label}")
    print(f"{'='*50}")

    if force and not dry_run:
        n = delete_day(conn, day_label)
        if n:
            print(f"  Deleted {n} existing rows")

    # Load all GPS points for this day
    print(f"  Loading points...")
    tracker_points = load_day_points(conn, day_label)
    active_trackers = [t for t in all_trackers if t in tracker_points]
    total_points = sum(len(v) for v in tracker_points.values())
    print(f"  {len(active_trackers)} trackers with data, {total_points} points total")

    if len(active_trackers) < 2:
        print(f"  < 2 trackers, skipping")
        return 0, 0

    # Compute all pairs (A.id < B.id)
    pairs_total = len(active_trackers) * (len(active_trackers) - 1) // 2
    rows_to_insert = []
    pairs_done = 0
    now = datetime.now(timezone.utc)

    for i, tid_a in enumerate(active_trackers):
        for tid_b in active_trackers[i + 1:]:
            pairs_done += 1
            if pairs_done % 200 == 0 or pairs_done == pairs_total:
                print(f"  Pair {pairs_done}/{pairs_total} ...")

            result = compute_pair(tracker_points[tid_a], tracker_points[tid_b])
            if result is None:
                continue

            closest_dt = (datetime.fromtimestamp(result['closest_at'], tz=timezone.utc)
                          if result['closest_at'] else None)
            rows_to_insert.append((
                tid_a, tid_b, day_label,
                result['min_distance_m'], closest_dt,
                result['duration_100m_s'], result['duration_500m_s'],
                result['duration_1000m_s'], result['duration_2000m_s'],
                result['duration_5000m_s'], result['duration_10000m_s'],
                result['n_events'], now,
            ))

    # Insert
    if dry_run:
        print(f"  [DRY RUN] Would insert {len(rows_to_insert)} rows")
    else:
        n = batch_insert(conn, rows_to_insert, day_label)
        print(f"  Inserted {n} rows")

    return pairs_done, len(rows_to_insert)


def compute_all_aggregate(conn, force=False, dry_run=False):
    """Aggregate per-day rows into 'ALL' rows (entire event)."""
    print(f"\n{'='*50}")
    print(f"Computing ALL aggregate")
    print(f"{'='*50}")

    if force and not dry_run:
        n = delete_day(conn, 'ALL')
        if n:
            print(f"  Deleted {n} existing ALL rows")

    cur = conn.cursor()
    # Aggregate: MIN distance, SUM durations, closest_at of the row with min distance
    cur.execute("""
        WITH ranked AS (
            SELECT *,
                   ROW_NUMBER() OVER (
                       PARTITION BY tracker_a_id, tracker_b_id
                       ORDER BY min_distance_m ASC
                   ) AS rn
            FROM gps_copresence
            WHERE day_label != 'ALL'
        )
        SELECT
            tracker_a_id, tracker_b_id,
            MIN(min_distance_m) AS min_distance_m,
            (ARRAY_AGG(closest_at ORDER BY min_distance_m ASC))[1] AS closest_at,
            SUM(duration_100m_s)::INT,
            SUM(duration_500m_s)::INT,
            SUM(duration_1000m_s)::INT,
            SUM(duration_2000m_s)::INT,
            SUM(duration_5000m_s)::INT,
            SUM(duration_10000m_s)::INT,
            SUM(n_events)::INT
        FROM gps_copresence
        WHERE day_label != 'ALL'
        GROUP BY tracker_a_id, tracker_b_id
    """)
    agg_rows = cur.fetchall()
    cur.close()

    now = datetime.now(timezone.utc)
    rows_to_insert = []
    for (tid_a, tid_b, min_dist, closest_at,
         d100, d500, d1000, d2000, d5000, d10000, nevt) in agg_rows:
        rows_to_insert.append((
            tid_a, tid_b, 'ALL',
            min_dist, closest_at,
            d100, d500, d1000, d2000, d5000, d10000,
            nevt, now,
        ))

    if dry_run:
        print(f"  [DRY RUN] Would insert {len(rows_to_insert)} ALL rows")
    else:
        n = batch_insert(conn, rows_to_insert, 'ALL')
        print(f"  Inserted {n} ALL aggregate rows")

    return len(rows_to_insert)


# ============================================================================
# Main
# ============================================================================

def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--all', action='store_true', help='All days + ALL aggregate')
    parser.add_argument('--day', type=str, help='Single day (e.g. J3)')
    parser.add_argument('--dry-run', action='store_true', help='No DB writes')
    parser.add_argument('--force', action='store_true', help='Delete existing rows first')
    parser.add_argument('--host', default=None,
                        help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
    args = parser.parse_args()

    if not args.all and not args.day:
        print("ERROR: specify --all or --day LABEL", file=sys.stderr)
        sys.exit(1)

    with get_db(host=args.host) as wrapped:
        # Connexion psycopg2 native : toutes les fonctions ci-dessus (execute_values,
        # curseurs positionnels) attendent une connexion psycopg2 brute, pas le wrapper
        # sqlite-style d'editmind_client.
        conn = wrapped._conn

        t0 = time.time()
        day_labels = get_day_labels(conn)
        all_trackers = get_all_trackers(conn)
        print(f"Days: {', '.join(day_labels)}")
        print(f"Trackers: {len(all_trackers)}")

        days = [args.day] if args.day else day_labels
        total_pairs = 0
        total_rows = 0

        try:
            for dl in days:
                if dl not in day_labels:
                    print(f"WARNING: day_label '{dl}' not found in DB, skipping")
                    continue
                p, r = process_day(conn, dl, all_trackers,
                                   force=args.force, dry_run=args.dry_run)
                total_pairs += p
                total_rows += r

            if args.all:
                agg = compute_all_aggregate(conn, force=args.force, dry_run=args.dry_run)
                total_rows += agg

            elapsed = time.time() - t0
            print(f"\n{'='*50}")
            print(f"DONE — {len(days)} days, {total_pairs} pairs, {total_rows} rows, {elapsed:.1f}s")
            if args.dry_run:
                print("(dry-run: nothing written)")
            print(f"{'='*50}")

        except Exception as e:
            print(f"FATAL: {e}", file=sys.stderr)
            import traceback
            traceback.print_exc()
            sys.exit(1)


if __name__ == '__main__':
    main()
