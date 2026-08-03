#!/usr/bin/env python3
"""
populate_speaker_segments.py — Peuple speaker_segments depuis les .diar.json PyAnnote 3.1.

Pour chaque fichier diarisé :
  - Parse le .diar.json (liste de segments {start, end, speaker})
  - Croise temporellement les segments pour détecter les overlaps
  - INSERT dans speaker_segments (1 ligne / segment) avec is_solo, n_concurrent_voices, overlap_seconds, purity_pct
  - UPDATE les colonnes agrégées sur speakers (total_solo_s, total_overlap_s, purity_pct, n_segments, max_concurrent_voices)

Algorithme overlap :
  Pour chaque segment S du speaker X sur [t1, t2] :
    1. Lister tous les segments d'AUTRES speakers qui chevauchent [t1, t2]
    2. Pour chaque sub-instant de [t1, t2], compter combien d'autres speakers sont actifs
    3. overlap_seconds = Σ durées où au moins 1 autre speaker est actif
    4. n_concurrent_voices = max nb de speakers CONCURRENTS pendant S
    5. is_solo = (overlap_seconds == 0)
    6. purity_pct = 100 * (duration - overlap_seconds) / duration

Note (audit 2026-08-01) : malgré son nom, l'INSERT speaker_segments n'a PAS de
clause ON CONFLICT — l'idempotence promise par ce docstring n'est pas garantie
tant qu'aucune contrainte UNIQUE n'existe en base (cf. audit_archive/2_AUDIT.md §C).
Un run relancé sur des fichiers déjà traités dupliquera leurs segments ; utiliser
--resume pour ne traiter que les fichiers neufs.

Usage :
    python3 scripts/voice/populate_speaker_segments.py
    python3 scripts/voice/populate_speaker_segments.py --host 192.168.1.100 --resume
"""
import json
import time
import argparse
from pathlib import Path
from collections import defaultdict

import psycopg2.extras

from editmind_client import get_db


def compute_segments_for_file(segments):
    """
    Pour une liste de segments [{start, end, speaker}], retourne une liste
    enrichie avec is_solo, n_concurrent_voices, overlap_seconds, purity_pct.
    """
    out = []
    for i, s in enumerate(segments):
        t1, t2, spk = s["start"], s["end"], s["speaker"]
        dur = t2 - t1
        # Récupérer tous les intervalles d'autres speakers qui chevauchent [t1, t2]
        overlaps = []  # liste de (sub_start, sub_end, other_speaker)
        for j, o in enumerate(segments):
            if i == j or o["speaker"] == spk:
                continue
            os_, oe = max(t1, o["start"]), min(t2, o["end"])
            if oe > os_:
                overlaps.append((os_, oe, o["speaker"]))

        # Merge les intervalles d'overlap pour calculer la durée totale
        if overlaps:
            overlaps_sorted = sorted(overlaps, key=lambda x: x[0])
            merged = [list(overlaps_sorted[0][:2])]
            for os_, oe, _ in overlaps_sorted[1:]:
                if os_ <= merged[-1][1]:
                    merged[-1][1] = max(merged[-1][1], oe)
                else:
                    merged.append([os_, oe])
            overlap_s = sum(e - s for s, e in merged)
        else:
            overlap_s = 0.0

        # Calculer n_concurrent_voices max sur [t1, t2] via sweep line
        events = [(t1, 0)]  # balises du segment courant
        events.append((t2, 1))
        for os_, oe, _ in overlaps:
            events.append((os_, 2))   # entrée d'un autre speaker
            events.append((oe, 3))    # sortie d'un autre speaker
        events.sort()
        max_concurrent = 0
        active_others = 0
        for t, typ in events:
            if typ == 2:
                active_others += 1
            elif typ == 3:
                active_others -= 1
            max_concurrent = max(max_concurrent, active_others)

        # Speakers concurrents (uniques, pour JSON)
        concurrent_labels = sorted({o[2] for o in overlaps})

        purity = 100.0 * (dur - overlap_s) / dur if dur > 0 else 0.0
        out.append({
            "start": t1, "end": t2, "speaker": spk,
            "duration": dur,
            "is_solo": len(overlaps) == 0,
            "n_concurrent_voices": max_concurrent,
            "concurrent_labels": concurrent_labels,
            "overlap_seconds": overlap_s,
            "purity_pct": purity,
        })
    return out


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None, help="Limiter à N fichiers pour test")
    parser.add_argument("--dry-run", action="store_true", help="Aucune écriture DB")
    parser.add_argument("--resume", action="store_true",
                        help="Skip les fichiers déjà traités (speakers.segments_computed_at NOT NULL)")
    parser.add_argument("--lrt-root", default="/lrt",
                        help="Racine des fichiers audio (défaut: /lrt)")
    parser.add_argument("--host", default=None,
                        help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
    args = parser.parse_args()

    print("=" * 70)
    print("populate_speaker_segments.py")
    print("=" * 70)
    print(f"  dry-run      : {args.dry_run}")
    print(f"  resume mode  : {args.resume}")
    print(f"  LRT root     : {args.lrt_root}")
    print()

    with get_db(host=args.host) as conn:
        # execute_values/execute_batch (psycopg2.extras) ont besoin d'un curseur
        # psycopg2 natif — non exposé par le wrapper editmind_client (RealDictCursor
        # via conn.execute()). On récupère la connexion brute pour ces écritures en
        # masse (des dizaines de milliers de segments) ; toutes les autres requêtes
        # de ce script passent par conn.execute() standard.
        cur = conn._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

        # Lister les fichiers à traiter : ceux qui ont des speakers en DB et un extract_path
        query = """
            SELECT f.id AS file_id, f.extract_path, f.filename, f.duration_s
            FROM files f
            WHERE f.extract_path IS NOT NULL
              AND EXISTS (SELECT 1 FROM speakers s WHERE s.file_id = f.id)
        """
        if args.resume:
            query += """
              AND NOT EXISTS (
                  SELECT 1 FROM speakers s
                  WHERE s.file_id = f.id AND s.segments_computed_at IS NOT NULL
              )
            """
        query += " ORDER BY f.id"
        if args.limit:
            query += f" LIMIT {args.limit}"

        cur.execute(query)
        files = cur.fetchall()
        print(f"{len(files)} fichiers à traiter")

        # Pré-charger les speakers (file_id, speaker_label) → speaker_id
        cur.execute("SELECT id, file_id, speaker_label FROM speakers")
        spk_lookup = {}
        for row in cur.fetchall():
            spk_lookup[(row["file_id"], row["speaker_label"])] = row["id"]
        print(f"  {len(spk_lookup)} speakers en DB\n")

        # Boucle principale
        ok, skipped_missing, skipped_empty, errors = 0, 0, 0, 0
        insert_rows = []
        speaker_aggregates = defaultdict(lambda: {
            "total_speech_s": 0.0, "total_solo_s": 0.0, "total_overlap_s": 0.0,
            "n_segments": 0, "max_concurrent_voices": 0,
        })

        t_start = time.time()
        for idx, f in enumerate(files, 1):
            # Chemin du .diar.json : extract_path avec extension remplacée .flac → .diar.json
            extract_path = f["extract_path"]
            json_path = Path(args.lrt_root) / extract_path
            json_path = json_path.with_suffix("").with_suffix(".diar.json")  # .flac → .diar.json

            if not json_path.exists():
                skipped_missing += 1
                if skipped_missing <= 5:
                    print(f"  [skip] {json_path} MANQUANT")
                continue

            try:
                with open(json_path) as jf:
                    data = json.load(jf)
            except Exception as e:
                errors += 1
                print(f"  [ERR] {json_path}: {e}")
                continue

            segments = data.get("segments", [])
            if not segments:
                skipped_empty += 1
                continue

            enriched = compute_segments_for_file(segments)

            # Préparer INSERT rows
            for seg in enriched:
                spk_id = spk_lookup.get((f["file_id"], seg["speaker"]))
                if spk_id is None:
                    continue  # speaker pas en DB (ex: is_noise=True peut-être exclu)
                insert_rows.append((
                    f["file_id"], spk_id, seg["speaker"],
                    round(seg["start"], 3), round(seg["end"], 3),
                    seg["is_solo"], seg["n_concurrent_voices"],
                    json.dumps(seg["concurrent_labels"]),
                    round(seg["overlap_seconds"], 3),
                    round(seg["purity_pct"], 2),
                ))
                # Update agrégats
                agg = speaker_aggregates[spk_id]
                agg["total_speech_s"] += seg["duration"]
                agg["total_solo_s"] += seg["duration"] - seg["overlap_seconds"]
                agg["total_overlap_s"] += seg["overlap_seconds"]
                agg["n_segments"] += 1
                agg["max_concurrent_voices"] = max(agg["max_concurrent_voices"], seg["n_concurrent_voices"])

            ok += 1

            # Flush batch toutes les 500 fichiers
            if not args.dry_run and ok % 500 == 0:
                psycopg2.extras.execute_values(cur, """
                    INSERT INTO speaker_segments
                        (file_id, speaker_id, speaker_label, start_s, end_s,
                         is_solo, n_concurrent_voices, concurrent_labels_json,
                         overlap_seconds, purity_pct)
                    VALUES %s
                """, insert_rows, page_size=500)
                conn.commit()
                elapsed = time.time() - t_start
                rate = ok / elapsed
                eta = (len(files) - ok) / rate if rate > 0 else 0
                print(f"  [batch] {ok}/{len(files)} fichiers, {len(insert_rows)} segments insérés total "
                      f"(rate={rate:.1f} files/s, ETA={eta:.0f}s)")
                insert_rows = []

        # Flush final
        if insert_rows and not args.dry_run:
            psycopg2.extras.execute_values(cur, """
                INSERT INTO speaker_segments
                    (file_id, speaker_id, speaker_label, start_s, end_s,
                     is_solo, n_concurrent_voices, concurrent_labels_json,
                     overlap_seconds, purity_pct)
                VALUES %s
            """, insert_rows, page_size=500)
            conn.commit()

        # Update agrégats sur speakers
        print(f"\n[aggregates] Updating {len(speaker_aggregates)} speakers...")
        if not args.dry_run:
            updates = []
            for spk_id, agg in speaker_aggregates.items():
                purity = (100.0 * agg["total_solo_s"] / agg["total_speech_s"]) if agg["total_speech_s"] > 0 else None
                updates.append((
                    round(agg["total_solo_s"], 2),
                    round(agg["total_overlap_s"], 2),
                    round(purity, 2) if purity is not None else None,
                    agg["n_segments"],
                    agg["max_concurrent_voices"],
                    spk_id,
                ))
            psycopg2.extras.execute_batch(cur, """
                UPDATE speakers
                SET total_solo_s = %s,
                    total_overlap_s = %s,
                    purity_pct = %s,
                    n_segments = %s,
                    max_concurrent_voices = %s,
                    segments_computed_at = NOW()
                WHERE id = %s
            """, updates, page_size=500)
            conn.commit()

        elapsed = time.time() - t_start
        print(f"\n{'='*70}")
        print(f"DONE in {elapsed:.1f}s")
        print(f"  Files processed     : {ok}")
        print(f"  Files skipped (missing .diar.json) : {skipped_missing}")
        print(f"  Files skipped (empty segments)     : {skipped_empty}")
        print(f"  Errors                              : {errors}")
        print(f"  Segments inserted                   : {sum(a['n_segments'] for a in speaker_aggregates.values())}")
        print(f"  Speakers updated                    : {len(speaker_aggregates)}")

        cur.close()


if __name__ == "__main__":
    main()
