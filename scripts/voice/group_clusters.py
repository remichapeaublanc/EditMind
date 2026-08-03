#!/usr/bin/env python3
"""
group_clusters.py — Calcule des group_id pour les clusters par composantes connexes.

ALGORITHME EN 2 PHASES (v3) :
  Phase 1 : graphe + Union-Find sur les clusters VALIDATED uniquement.
             → Évite le chaînage via des pending intermédiaires.
  Phase 2 : chaque cluster pending/incertain est rattaché au groupe de son voisin
             validé le plus proche, SEULEMENT si tous ses voisins validés >= seuil
             appartiennent au MÊME groupe (sinon il reste sans groupe).

Usage :
    python3 scripts/voice/group_clusters.py [--threshold 0.77] [--min-size 2] [--dry-run]
    python3 scripts/voice/group_clusters.py --host 192.168.1.100
"""

import sys
import argparse
import numpy as np
import psycopg2.extras
from collections import defaultdict

from editmind_client import get_db

parser = argparse.ArgumentParser()
parser.add_argument("--threshold", type=float, default=0.77,
                    help="Seuil de similarité cosinus (défaut: 0.77)")
parser.add_argument("--min-size", type=int, default=2,
                    help="Taille minimale pour créer un groupe (défaut: 2)")
parser.add_argument("--dry-run", action="store_true",
                    help="Calcule sans écrire en base")
parser.add_argument("--host", default=None,
                    help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
args = parser.parse_args()

THRESHOLD = args.threshold
MIN_SIZE  = args.min_size
DRY_RUN   = args.dry_run
EXCLUDED_STATUSES = ('rejected', 'merged')

print(f"Groupement 2-phases — seuil cosinus = {THRESHOLD}, min_size = {MIN_SIZE}")
if DRY_RUN:
    print("  [DRY-RUN — aucune écriture en base]")

with get_db(host=args.host) as conn:
    # execute_batch (psycopg2.extras) a besoin d'un curseur psycopg2 natif — non
    # exposé par le wrapper editmind_client (RealDictCursor via conn.execute()).
    cur = conn._conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)

    # --- 1. Charger TOUS les clusters (sauf rejected/merged) ----------------------
    print("\nChargement des centroides...")
    cur.execute("""
        SELECT sc.id, sc.status, sc.person_id, p.name AS person_name,
               sc.centroid::text
        FROM speaker_clusters sc
        LEFT JOIN persons p ON p.id = sc.person_id
        WHERE sc.status NOT IN %s
          AND sc.centroid IS NOT NULL
    """, (EXCLUDED_STATUSES,))
    rows = cur.fetchall()
    print(f"  -> {len(rows)} clusters charges")

    all_ids    = []
    all_status = []
    all_pids   = []
    all_pnames = []
    all_vecs   = []

    for row in rows:
        vec = np.array([float(x) for x in row['centroid'].strip('[]').split(',')], dtype=np.float32)
        norm = np.linalg.norm(vec)
        if norm == 0:
            continue
        all_ids.append(row['id'])
        all_status.append(row['status'])
        all_pids.append(row['person_id'])
        all_pnames.append(row['person_name'])
        all_vecs.append(vec / norm)

    N = len(all_ids)
    all_vecs = np.stack(all_vecs)
    print(f"  -> {N} clusters valides")

    # Separer validated vs autres (pending, incertain)
    val_idx   = [i for i, s in enumerate(all_status) if s == 'validated']
    other_idx = [i for i, s in enumerate(all_status) if s not in ('validated',)]
    print(f"  -> {len(val_idx)} validated | {len(other_idx)} non-validated (pending/incertain)")

    val_vecs = all_vecs[val_idx] if val_idx else np.zeros((0, all_vecs.shape[1]), dtype=np.float32)

    # --- 2. Phase 1 : Union-Find sur les clusters VALIDATED uniquement ------------
    print(f"\n[Phase 1] Connexions entre clusters validated (seuil={THRESHOLD})...")
    BLOCK = 500
    edges_val = []
    Nv = len(val_idx)
    for i_start in range(0, Nv, BLOCK):
        i_end = min(i_start + BLOCK, Nv)
        block = val_vecs[i_start:i_end]
        sims = block @ val_vecs.T
        for local_i, global_i in enumerate(range(i_start, i_end)):
            row_sims = sims[local_i, global_i+1:]
            idxs = np.where(row_sims >= THRESHOLD)[0]
            for idx in idxs:
                edges_val.append((global_i, global_i + 1 + idx))

    print(f"  -> {len(edges_val)} connexions entre validated")

    # Union-Find
    parent_val = list(range(Nv))
    def find(x):
        while parent_val[x] != x:
            parent_val[x] = parent_val[parent_val[x]]
            x = parent_val[x]
        return x
    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent_val[rb] = ra

    for (i, j) in edges_val:
        union(i, j)

    val_components = defaultdict(list)
    for vi in range(Nv):
        val_components[find(vi)].append(vi)

    val_groups = [(root, members) for root, members in val_components.items() if len(members) >= MIN_SIZE]
    val_groups.sort(key=lambda x: -len(x[1]))

    # Mapper chaque position dans val_idx -> group_id (1-based)
    val_pos_to_group = {}
    for gid, (root, members) in enumerate(val_groups, 1):
        for vi in members:
            val_pos_to_group[vi] = gid

    print(f"  -> {len(val_groups)} groupes validated (>= {MIN_SIZE} clusters)")

    # --- 3. Phase 2 : Rattacher les pending/incertain ----------------------------
    print(f"\n[Phase 2] Rattachement des clusters pending/incertain...")

    other_vecs = all_vecs[other_idx] if other_idx else np.zeros((0, all_vecs.shape[1]), dtype=np.float32)
    No = len(other_idx)

    other_group = {}
    n_attached = 0
    n_ambiguous = 0
    n_unattached = 0

    if No > 0 and Nv > 0:
        for oi_start in range(0, No, BLOCK):
            oi_end = min(oi_start + BLOCK, No)
            block = other_vecs[oi_start:oi_end]
            sims = block @ val_vecs.T  # (block_size, Nv)

            for local_i in range(oi_end - oi_start):
                global_oi = oi_start + local_i
                row_sims = sims[local_i]
                close_val_positions = np.where(row_sims >= THRESHOLD)[0]
                if len(close_val_positions) == 0:
                    other_group[global_oi] = None
                    n_unattached += 1
                    continue
                close_groups = set()
                for vp in close_val_positions:
                    g = val_pos_to_group.get(vp)
                    if g is not None:
                        close_groups.add(g)
                if len(close_groups) == 0:
                    other_group[global_oi] = None
                    n_unattached += 1
                elif len(close_groups) == 1:
                    other_group[global_oi] = list(close_groups)[0]
                    n_attached += 1
                else:
                    other_group[global_oi] = None
                    n_ambiguous += 1

    print(f"  -> {n_attached} rattaches | {n_ambiguous} ambigus (plusieurs groupes) | {n_unattached} sans voisin valide")

    # --- 4. Assembler les groupes finaux -----------------------------------------
    group_all_members = defaultdict(list)

    for vi, global_i in enumerate(val_idx):
        g = val_pos_to_group.get(vi)
        if g is not None:
            group_all_members[g].append(global_i)

    for oi, global_i in enumerate(other_idx):
        g = other_group.get(oi)
        if g is not None:
            group_all_members[g].append(global_i)

    # --- 5. Analyser les groupes -------------------------------------------------
    print(f"\n{'='*65}")
    print(f"ANALYSE DES GROUPES")
    print(f"{'='*65}")

    group_meta = []
    n_named = 0
    n_suspect = 0
    n_unknown = 0

    for gid, (root, val_members_vi) in enumerate(val_groups, 1):
        all_members_global = group_all_members[gid]

        statuses_in = [all_status[i] for i in all_members_global]
        pids_in     = [all_pids[i]   for i in all_members_global if all_status[i] == 'validated' and all_pids[i] is not None]
        pnames_in   = [all_pnames[i] for i in all_members_global if all_status[i] == 'validated' and all_pids[i] is not None]

        n_val = statuses_in.count('validated')
        n_pen = statuses_in.count('pending')
        n_inc = statuses_in.count('incertain')

        unique_pids = list(set(pids_in))
        conflict = len(unique_pids) > 1
        dominant_pid = None
        dominant_name = None
        label = None

        if unique_pids:
            pid_counts = defaultdict(int)
            for pid in pids_in:
                pid_counts[pid] += 1
            dominant_pid = max(pid_counts, key=pid_counts.get)
            for i in all_members_global:
                if all_pids[i] == dominant_pid and all_pnames[i]:
                    dominant_name = all_pnames[i]
                    break
            label = dominant_name

        if conflict:
            n_suspect += 1
            conflict_names = sorted(set(n for n in pnames_in if n))
            tag = f"SUSPECT [{', '.join(conflict_names)}]"
        elif dominant_pid:
            n_named += 1
            tag = f"{label} ({n_val} valides, {n_pen} pending, {n_inc} incertains)"
        else:
            n_unknown += 1
            tag = f"inconnu ({n_pen} pending)"

        group_meta.append({
            "id": gid,
            "person_id": dominant_pid if not conflict else None,
            "conflict": conflict,
            "n_clusters": len(all_members_global),
            "n_validated": n_val,
            "n_pending": n_pen,
            "n_incertain": n_inc,
            "label": label,
            "members_global": all_members_global,
        })

        if gid <= 50:
            print(f"  G{gid:3d} ({len(all_members_global):3d} clusters) -- {tag}")

    total_grouped = sum(len(m["members_global"]) for m in group_meta)
    print(f"\nResume : {n_named} groupes nommes | {n_suspect} suspects | {n_unknown} inconnus")
    print(f"Total clusters groupes : {total_grouped} / {N}")

    # --- 6. Ecriture --------------------------------------------------------------
    if DRY_RUN:
        print("\n[DRY-RUN] Aucune ecriture. Lancez sans --dry-run pour appliquer.")
        cur.close()
        sys.exit(0)

    print(f"\nEcriture des group_id...")
    cur.execute("UPDATE speaker_clusters SET group_id = NULL WHERE status NOT IN %s", (EXCLUDED_STATUSES,))

    cluster_updates = []
    for meta in group_meta:
        for global_i in meta["members_global"]:
            cluster_updates.append((meta["id"], all_ids[global_i]))

    psycopg2.extras.execute_batch(cur, """
        UPDATE speaker_clusters SET group_id = %s WHERE id = %s
    """, cluster_updates, page_size=500)
    print(f"  -> {len(cluster_updates)} clusters mis a jour")

    print(f"Ecriture de speaker_cluster_groups...")
    cur.execute("DELETE FROM speaker_cluster_groups")
    group_rows = [
        (m["id"], m["person_id"], m["conflict"], m["n_clusters"],
         m["n_validated"], m["n_pending"], m["n_incertain"], m["label"])
        for m in group_meta
    ]
    psycopg2.extras.execute_batch(cur, """
        INSERT INTO speaker_cluster_groups
            (id, person_id, conflict, n_clusters, n_validated, n_pending, n_incertain, label, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, NOW())
    """, group_rows, page_size=200)

    conn.commit()
    print(f"  -> {len(group_meta)} groupes ecrits")
    cur.close()

print("\nTermine.")
