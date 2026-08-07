"""voice_helpers — logique partagée entre le router voix et les scripts d'identification.

Contient aujourd'hui le calcul de référence unique pour `persons.voice_centroid` :
medoid + cascade de pureté (correctif P0-2, cf. l'ancien
docs/audits/recommandation_centroide_20260711.md — le diff medoid, section 3.1).

Avant ce correctif, DEUX méthodes incompatibles écrivaient `voice_centroid` :
un medoid filtré (`is_noise` exclu) sur l'endpoint recompute-centroid, et une
moyenne pondérée non filtrée sur les endpoints consolidate — la seconde
écrasait la première sans jamais mettre à jour les métadonnées `centroid_*`,
et sa pondération par temps de parole amplifiait l'effet d'un seul faux
positif. Ce module est désormais l'UNIQUE implémentation : `app/routers/voice.py`
l'utilise pour les trois endpoints qui touchent `voice_centroid`
(`/persons/consolidate`, `/persons/{id}/consolidate`, `/persons/{id}/recompute-centroid`).

Ne fait AUCUNE auto-validation de cluster — calcule et écrit uniquement
`voice_centroid` et ses métadonnées. La décision de valider un cluster reste
humaine (cf. section 3.5 de la recommandation : l'auto-validation à 0.90 est
supprimée, pas seulement rendue plus fiable).

N'est PAS importé par les scripts de `scripts/voice/` : ces scripts tournent
hors du container applicatif (Mac / hôte NAS), dans un environnement Python
séparé qui n'a pas accès à `app/modules`. `recompute_centroids_adaptive.py`
garde donc sa propre implémentation autonome du medoid (déjà alignée avec
celle-ci — même algorithme, cf. son docstring).
"""

import numpy as np


def parse_vec(v) -> np.ndarray:
    """Convertit une valeur pgvector (déjà liste/array, ou string '[0.1,...]') en numpy array."""
    if isinstance(v, np.ndarray):
        return v
    if isinstance(v, (list, tuple)):
        return np.asarray(v, dtype=np.float32)
    return np.fromstring(str(v).strip("[]"), sep=",", dtype=np.float32)


def cosine_medoid(embeddings: np.ndarray) -> tuple[int, np.ndarray]:
    """Point réel du corpus qui minimise la somme des distances cosinus aux autres.

    embeddings : (N, D) numpy array. Retourne (index, embedding) du medoid.
    Robuste aux outliers par construction : contrairement à une moyenne, une
    minorité de speakers mal assignés ne peut pas déplacer un point qui doit
    rester un embedding réel du corpus.
    """
    norms = np.linalg.norm(embeddings, axis=1, keepdims=True)
    norms = np.where(norms > 0, norms, 1.0)
    e_norm = embeddings / norms
    dist = 1.0 - (e_norm @ e_norm.T)
    idx = int(np.argmin(dist.sum(axis=1)))
    return idx, embeddings[idx]


def compute_person_medoid_centroid(conn, person_id: int, target: int = 3,
                                    cascade_seuils=(70.0, 50.0, 0.0)):
    """Recalcule `persons.voice_centroid` pour UNE personne : medoid + cascade de pureté.

    Algorithme (identique à l'ancien `voice_id_recompute_centroid` /
    `recompute_centroids_adaptive.py`) :
      - Filtre `NOT is_noise` + `acoustic_embedding IS NOT NULL` (P0-2 : les
        anciens endpoints consolidate n'appliquaient AUCUN filtre bruit).
      - Le selfie de la personne (`persons.voice_embedding`) est un candidat du
        medoid AU MÊME TITRE qu'un speaker (lot 2 / TÂCHE 3) : s'il est présent,
        il rejoint le pool de références avec une pureté conventionnelle de
        100.0, donc il participe dès le seuil le plus strict (>= 70). Ce n'est
        PAS un filet de secours ajouté après coup — un selfie étant
        l'enregistrement de la personne elle-même, c'est la référence la plus
        fiable qui soit. La robustesse du medoid à un outlier isolé rend son
        inclusion sûre (un speaking isolé ne peut pas déplacer le point réel
        retenu). Les compteurs `n_speakers_used`/`n_speakers_total` incluent
        donc le selfie comme référence.
      - Cascade de seuils de pureté (70 -> 50 -> 0) : on prend le seuil le
        plus élevé qui laisse au moins `target` références (selfie inclus).
      - Si `target` n'est jamais atteint : fallback sur toutes les références
        disponibles (target_reached=False, tracé dans les métadonnées).
      - Le centroïde retenu est le medoid (embedding réel) du sous-ensemble
        choisi, pas une moyenne.

    Écrit `persons.voice_centroid` et les 5 colonnes `centroid_*`. Ne touche à
    AUCUN statut de cluster ni à aucune assignation de speaker — l'appelant
    (app/routers/voice.py) reste seul responsable de la suite du workflow.

    Retourne un dict {centroid, n_speakers_used, n_speakers_total,
    threshold_used, target_reached}, ou None si la personne n'a AUCUN speaker
    exploitable (voice_centroid laissé intact : un éventuel centroïde
    `selfie_fallback` posé par process_selfie_pyannote.py reste valable). Seul
    un selfie, sans aucun speaker, ne déclenche pas de recalcul — le `voice_centroid`
    existant (souvent ce même selfie_fallback) reste en place.
    """
    rows = conn.execute("""
        SELECT id, purity_pct, acoustic_embedding::text AS emb_text
        FROM speakers
        WHERE person_id = ? AND NOT is_noise AND acoustic_embedding IS NOT NULL
    """, (person_id,)).fetchall()
    if not rows:
        return None

    speakers = [
        {"id": r["id"], "purity": r["purity_pct"] or 0.0, "emb": parse_vec(r["emb_text"])}
        for r in rows
    ]

    selfie = conn.execute("""
        SELECT voice_embedding::text AS emb_text
        FROM persons WHERE id = ? AND voice_embedding IS NOT NULL
    """, (person_id,)).fetchone()
    if selfie:
        speakers.append({
            "id": None, "purity": 100.0, "emb": parse_vec(selfie["emb_text"]),
        })

    chosen_threshold, chosen = None, None
    for thr in cascade_seuils:
        filtered = [s for s in speakers if s["purity"] >= thr]
        if len(filtered) >= target:
            chosen_threshold, chosen = thr, filtered
            break

    target_reached = chosen is not None
    if not target_reached:
        chosen_threshold, chosen = 0.0, speakers

    embs = np.stack([s["emb"] for s in chosen])
    _, medoid_emb = cosine_medoid(embs)

    emb_str = "[" + ",".join(f"{x:.8f}" for x in medoid_emb) + "]"
    conn.execute("""
        UPDATE persons SET
            voice_centroid = ?::vector,
            centroid_threshold_used = ?,
            centroid_n_speakers = ?,
            centroid_method = 'medoid',
            centroid_computed_at = NOW(),
            centroid_target_reached = ?,
            updated_at = NOW()
        WHERE id = ?
    """, (emb_str, chosen_threshold, len(chosen), target_reached, person_id))

    return {
        "centroid": medoid_emb.tolist(),
        "n_speakers_used": len(chosen),
        "n_speakers_total": len(speakers),
        "threshold_used": chosen_threshold,
        "target_reached": target_reached,
    }
