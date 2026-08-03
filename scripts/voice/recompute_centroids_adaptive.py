#!/usr/bin/env python3
"""
recompute_centroids_adaptive.py — Recalcule voice_centroid avec cascade adaptative + medoid.

Algorithme :
  Pour chaque personne avec ≥1 speaker validé :
    TARGET = 3 speakers minimum (robustesse statistique)
    CASCADE_SEUILS = [70, 50, 0]

    Pour chaque seuil dans CASCADE_SEUILS :
      speakers_filtrés = speakers de la personne avec purity_pct >= seuil
      Si len(speakers_filtrés) >= TARGET :
        centroïde = medoid(embeddings)  # point le plus central
        target_reached = True
        STOP

    Si target jamais atteint → prendre tous les speakers (fallback ultime).

Le medoid = l'embedding RÉEL dont la somme des distances cosinus aux autres
est minimale. Avantage : robuste aux outliers, interprétable (c'est un vrai
speaker du corpus). C'est la même méthode que app/modules/voice_helpers.py
(côté API — ce script tourne hors du container et garde donc sa propre
implémentation autonome).

Le script produit aussi un rapport de comparaison avant/après : distance cosinus
entre l'ancien centroïde (moyenne non filtrée ou medoid déjà en place) et le
nouveau (medoid filtré).

Usage :
    python3 scripts/voice/recompute_centroids_adaptive.py
    python3 scripts/voice/recompute_centroids_adaptive.py --dry-run --host 192.168.1.100
"""
import argparse
import numpy as np

from editmind_client import get_db

parser = argparse.ArgumentParser()
parser.add_argument("--dry-run", action="store_true", help="Aucune écriture DB")
parser.add_argument("--target", type=int, default=3, help="Nombre minimum de speakers pour target (défaut 3)")
parser.add_argument("--cascade", default="70,50,0", help="Seuils cascade séparés par virgule (défaut '70,50,0')")
parser.add_argument("--host", default=None,
                    help="Override PG_HOST (lancement depuis le Mac ou l'hôte NAS, cf. editmind_client)")
args = parser.parse_args()

TARGET = args.target
CASCADE = [float(x) for x in args.cascade.split(",")]

print("=" * 72)
print("recompute_centroids_adaptive.py — Cascade + Medoid")
print("=" * 72)
print(f"  TARGET  : {TARGET} speakers minimum")
print(f"  CASCADE : {CASCADE}")
print(f"  dry-run : {args.dry_run}")
print()


def parse_vec(v):
    """pgvector → numpy array."""
    if v is None:
        return None
    if isinstance(v, (list, np.ndarray)):
        return np.asarray(v, dtype=np.float32)
    # str "[0.1,0.2,...]"
    return np.fromstring(str(v).strip("[]"), sep=",", dtype=np.float32)


def cosine_medoid(embeddings: np.ndarray) -> tuple[int, np.ndarray]:
    """
    embeddings : (N, D) numpy array
    Retourne (medoid_index, medoid_embedding).
    Medoid = le point i qui minimise sum_j dist(i, j).
    """
    # Normaliser
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    norms = np.where(norms > 0, norms, 1.0)
    e_norm = embeddings / norms
    # Cosine similarity matrix (N, N)
    sim = e_norm @ e_norm.T
    # Cosine distance = 1 - sim
    dist = 1.0 - sim
    # Minimiser la somme des distances (sans soi-même)
    sums = dist.sum(axis=1)
    idx = int(np.argmin(sums))
    return idx, embeddings[idx]


with get_db(host=args.host) as conn:
    # ---- 1. Snapshot "avant" : voice_centroid actuel de chaque personne ----
    print("[1/4] Chargement des centroïdes actuels (snapshot avant)")
    rows = conn.execute("""
        SELECT id, name, voice_centroid::text AS cent_text
        FROM persons
        WHERE voice_centroid IS NOT NULL
    """).fetchall()
    old_centroids = {}
    for row in rows:
        old_centroids[row["id"]] = {
            "name": row["name"],
            "centroid": parse_vec(row["cent_text"]),
        }
    print(f"  {len(old_centroids)} centroïdes existants")

    # ---- 2. Charger les speakers identifiés avec embeddings + purity ----
    print("\n[2/4] Chargement des speakers identifiés avec embeddings")
    rows = conn.execute("""
        SELECT s.id AS speaker_id, s.person_id,
               s.purity_pct,
               s.total_speech_s,
               s.acoustic_embedding::text AS emb_text
        FROM speakers s
        WHERE s.person_id IS NOT NULL
          AND NOT s.is_noise
          AND s.acoustic_embedding IS NOT NULL
    """).fetchall()
    print(f"  {len(rows)} speakers identifiés avec embedding")

    # Grouper par person_id
    by_person = {}
    for r in rows:
        pid = r["person_id"]
        by_person.setdefault(pid, []).append({
            "speaker_id": r["speaker_id"],
            "purity": r["purity_pct"] if r["purity_pct"] is not None else 0.0,
            "total_speech_s": r["total_speech_s"] or 0.0,
            "emb": parse_vec(r["emb_text"]),
        })
    print(f"  → {len(by_person)} personnes avec ≥1 speaker validé")

    # ---- 3. Cascade adaptative ----
    print(f"\n[3/4] Calcul adaptatif des nouveaux centroïdes")
    results = []
    cascade_usage = {thr: 0 for thr in CASCADE}
    cascade_usage["fallback_<target"] = 0

    for pid, speakers in by_person.items():
        # Cascade
        chosen_threshold = None
        chosen_speakers = None
        for threshold in CASCADE:
            filtered = [s for s in speakers if s["purity"] >= threshold]
            if len(filtered) >= TARGET:
                chosen_threshold = threshold
                chosen_speakers = filtered
                break

        # Fallback ultime : <TARGET au seuil minimum (0%)
        target_reached = chosen_speakers is not None
        if not target_reached:
            chosen_threshold = 0.0
            chosen_speakers = speakers  # tout ce qu'on a
            cascade_usage["fallback_<target"] += 1
        else:
            cascade_usage[chosen_threshold] += 1

        # Calcul medoid
        embeddings = np.stack([s["emb"] for s in chosen_speakers])
        medoid_idx, medoid_emb = cosine_medoid(embeddings)

        # Distance avec l'ancien centroïde (s'il existait)
        old = old_centroids.get(pid)
        if old is not None and old["centroid"] is not None:
            o = old["centroid"]
            n = medoid_emb
            o_n = o / (np.linalg.norm(o) + 1e-8)
            n_n = n / (np.linalg.norm(n) + 1e-8)
            cos_sim_old_new = float(np.dot(o_n, n_n))
        else:
            cos_sim_old_new = None

        results.append({
            "person_id": pid,
            "name": "",  # rempli plus bas
            "n_speakers_used": len(chosen_speakers),
            "n_speakers_total": len(speakers),
            "threshold_used": chosen_threshold,
            "target_reached": target_reached,
            "medoid_speaker_id": chosen_speakers[medoid_idx]["speaker_id"],
            "medoid_emb": medoid_emb,
            "cos_sim_old_new": cos_sim_old_new,
        })

    # Noms depuis persons
    if results:
        person_ids = [r["person_id"] for r in results]
        name_rows = conn.execute(
            "SELECT id, name FROM persons WHERE id = ANY(?)", (person_ids,)
        ).fetchall()
        names = {row["id"]: row["name"] for row in name_rows}
        for r in results:
            r["name"] = names.get(r["person_id"], "?")

    # ---- 4. UPDATE persons ----
    if not args.dry_run:
        print("\n[4/4] UPDATE persons.voice_centroid + métadonnées")
        for r in results:
            emb_str = "[" + ",".join(f"{x:.8f}" for x in r["medoid_emb"]) + "]"
            conn.execute("""
                UPDATE persons SET
                    voice_centroid = ?::vector,
                    centroid_threshold_used = ?,
                    centroid_n_speakers = ?,
                    centroid_method = 'medoid',
                    centroid_computed_at = NOW(),
                    centroid_target_reached = ?
                WHERE id = ?
            """, [emb_str, r["threshold_used"], r["n_speakers_used"], r["target_reached"], r["person_id"]])
        conn.commit()
    else:
        print("\n[4/4] DRY-RUN : aucun UPDATE")


# ---- 5. Rapport ----
print("\n" + "=" * 72)
print("RAPPORT FINAL")
print("=" * 72)
print(f"\n{len(results)} centroïdes calculés")
print(f"\nRépartition par niveau de cascade :")
for thr, n in sorted(cascade_usage.items(), key=lambda x: str(x[0]), reverse=True):
    print(f"  seuil {thr}% : {n} personnes")

# Top 10 plus gros changements (distance cosinus old→new)
changed = [r for r in results if r["cos_sim_old_new"] is not None]
changed.sort(key=lambda x: x["cos_sim_old_new"])
print(f"\nTop 10 centroïdes les plus DIFFÉRENTS de l'ancien (cos sim faible = gros changement) :")
print(f"  {'Personne':<30} {'n_old':>6} {'n_new':>6} {'thr':>5} {'cos_sim':>8}")
for r in changed[:10]:
    print(f"  {(r['name'] or '?')[:30]:<30} {r['n_speakers_total']:>6} {r['n_speakers_used']:>6} "
          f"{int(r['threshold_used']):>4}% {r['cos_sim_old_new']:>7.4f}")

if changed:
    # Distribution des changements
    sims = np.array([r["cos_sim_old_new"] for r in changed])
    print(f"\nDistribution similarité cosinus (old vs new centroïde) :")
    print(f"  min={sims.min():.4f} | p25={np.percentile(sims, 25):.4f} | "
          f"median={np.median(sims):.4f} | p75={np.percentile(sims, 75):.4f} | max={sims.max():.4f}")
    print(f"  >0.95 (quasi-identique) : {(sims > 0.95).sum()}")
    print(f"  0.85-0.95 (léger shift)  : {((sims > 0.85) & (sims <= 0.95)).sum()}")
    print(f"  0.70-0.85 (shift moyen)  : {((sims > 0.70) & (sims <= 0.85)).sum()}")
    print(f"  <0.70 (GROS changement)  : {(sims <= 0.70).sum()}")

# Personnes fallback (target pas atteint)
fallback = [r for r in results if not r["target_reached"]]
if fallback:
    print(f"\n⚠️  {len(fallback)} personnes avec centroïde peu fiable (target pas atteint) :")
    for r in fallback:
        print(f"  {r['name']}: {r['n_speakers_used']} speakers (tous utilisés)")

print("\n✅ Done.")
