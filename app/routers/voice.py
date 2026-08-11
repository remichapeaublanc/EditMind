"""voice — identification vocale : clusters, cluster-groups, voice-id, selfies.

Portage Jalon 2 depuis l'ancien monolithe `routes/api.py` (6285 lignes) —
familles `/api/voice-id/*`, `/api/clusters/*`, `/api/cluster-groups/*`,
`/api/persons/*/selfies*`, `/api/selfies/*`, `/api/persons/{consolidate,
recompute-centroid}`. Explicitement PAS porté ici (hors périmètre voix) :
`/api/persons` CRUD, `/api/persons/link-claims`, `/api/persons/unresolved`,
GPS, et l'ancienne famille `/api/voice/*` (files/diarization/audio/validate/
persons/queue) — tables `speakers_to_embed`/`voice_references` et
`poll_and_embed.py`, workflow pré-clustering non repris par aucun audit ni
script "sain à reprendre" de audit_archive/2_AUDIT.md §C.
`/api/proxy/segment` (extraits vidéo de validation par speaker) et
`/api/proxy/file/{id}` (proxy générique) ne sont pas non plus portés ici :
malgré le paramètre `speaker_label`, ce sont des endpoints de transcodage
ffmpeg/VAAPI partageant leur infrastructure (`proxy_utils.py`) avec le proxy
vidéo générique — domaine média, déjà porté dans `routers/files.py`.

Deux correctifs P0 appliqués pendant ce portage (cf. contexte de mission) :

  P0-1 — reclustering vs. membership validé : le bug lui-même vit dans
  scripts/voice/ingest_diar.py (run_clustering), pas dans ce router. Rien ici
  n'assigne plus un speaker à un cluster que le clustering peut recréer.

  P0-2 — centroïde de référence unique (medoid + cascade de pureté, filtre
  is_noise, AUCUNE auto-validation) : `consolidate_all_persons`,
  `consolidate_one_person` et `voice_id_recompute_centroid` ci-dessous
  utilisent tous `modules.voice_helpers.compute_person_medoid_centroid` —
  l'ancienne moyenne pondérée non filtrée (qui écrasait le medoid sans mettre
  à jour ses métadonnées, cf. l'ancien docs/audits/recommandation_centroide_20260711.md)
  a été supprimée, de même que l'auto-validation à similarité > 0.90 des
  clusters pending (section 3.5 de cette recommandation : proposer un score
  n'est pas la même chose que valider — score_clusters.py fait déjà ce
  scoring sans jamais assigner automatiquement).

Note d'infrastructure : les rafraîchissements en arrière-plan
(score_clusters.py / compute_candidates.py / group_clusters.py) invoquent
`python /scripts/voice/<script>.py` en subprocess. `scripts/voice/` est monté
dans le container à `/scripts/voice` (docker-compose.yaml, volume dédié à la
racine — pas sous `/app`, qui est lui-même en lecture seule : Docker ne peut
pas créer un point de montage imbriqué dans un point de montage déjà :ro).

Couture (recollage post-portage par domaines) — ajoutés en fin de fichier :
  - `GET /persons/detail` — personnes + leurs clusters vocaux (validated/
    incertain) et stats agrégées ; domaine voix malgré le préfixe `/persons`
    (cf. docstring de routers/persons.py, qui l'exclut explicitement).
  - `GET /validate/queue` — file d'attente de validation des clusters vocaux
    (speaker_clusters), pas des claims ; même raison d'exclusion côté
    persons.py.
"""

import asyncio
import json
import logging
import subprocess
import threading
import sys
import unicodedata
import re as _re
from pathlib import Path

import httpx
from fastapi import APIRouter, Body, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from core import config, db
from modules import voice_helpers

router = APIRouter(prefix="/api", tags=["voice"])


def _slugify(text: str) -> str:
    """Convert a name to a URL-safe slug. Ex: 'Participant A' → 'participant-a'"""
    text = unicodedata.normalize("NFKD", text)
    text = text.encode("ascii", "ignore").decode("ascii")
    text = _re.sub(r"[^\w\s-]", "", text).strip().lower()
    return _re.sub(r"[\s_-]+", "-", text)


# ============================================================================
# SPEAKER CLUSTERS — Phase 3 clustering
# ============================================================================

@router.get("/clusters/stats")
def clusters_stats(
    min_files: int = Query(default=3, ge=0),
    min_speech_s: float = Query(default=0.0, ge=0),
    min_segment_s: float = Query(default=0.0, ge=0),
    operator: str = None,
):
    """Statistiques globales des clusters vocaux — avec les mêmes filtres que la liste."""
    where_clauses = []
    params = []
    if min_files > 0:
        where_clauses.append("n_files >= ?")
        params.append(min_files)
    if min_speech_s > 0:
        where_clauses.append("total_speech_s >= ?")
        params.append(min_speech_s)
    if min_segment_s > 0:
        where_clauses.append("""id IN (
            SELECT DISTINCT scm2.cluster_id FROM speaker_cluster_members scm2
            JOIN speakers s2 ON s2.id = scm2.speaker_id
            WHERE s2.total_speech_s >= ?)""")
        params.append(min_segment_s)
    if operator:
        where_clauses.append("""id IN (
            SELECT DISTINCT scm2.cluster_id FROM speaker_cluster_members scm2
            JOIN speakers s2 ON s2.id = scm2.speaker_id
            JOIN files f2 ON f2.id = s2.file_id
            WHERE f2.operator = ?)""")
        params.append(operator)
    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""

    with db.get_db() as conn:
        row = conn.execute(f"""
            SELECT
                COUNT(*) FILTER (WHERE status = 'pending')    AS pending,
                COUNT(*) FILTER (WHERE status = 'validated')  AS validated,
                COUNT(*) FILTER (WHERE status = 'rejected')   AS rejected,
                COUNT(*) FILTER (WHERE status = 'merged')     AS merged,
                COUNT(*) FILTER (WHERE status = 'incertain')  AS incertain
            FROM speaker_clusters
            {where_sql}
        """, tuple(params)).fetchone()
        total_pending_db = conn.execute(
            "SELECT COUNT(*) AS n FROM speaker_clusters WHERE status = 'pending'"
        ).fetchone()
        covered = conn.execute(
            "SELECT COUNT(DISTINCT speaker_id) AS n FROM speaker_cluster_members"
        ).fetchone()
    result = dict(row)
    result["speakers_covered"] = covered["n"]
    result["total_pending_unfiltered"] = total_pending_db["n"]
    return result


@router.get("/clusters")
def list_clusters(
    status: str = None,
    sort_by: str = "total_speech_s",
    page: int = Query(default=1, ge=1),
    per_page: int = Query(default=20, le=100),
    min_files: int = Query(default=3, ge=0),
    min_speech_s: float = Query(default=30.0, ge=0),
    min_segment_s: float = Query(default=0.0, ge=0),
    person_id: int = None,
    operator: str = None,
    group_id: int = None,
    grouped_only: bool = False,
):
    """Liste paginée des clusters vocaux avec filtres.

    min_segment_s : filtre les clusters qui n'ont aucun segment individuel
                    d'au moins cette durée (en secondes).
    group_id      : afficher uniquement les clusters d'un groupe donné.
    grouped_only  : afficher uniquement les clusters qui ont un group_id.
    """
    allowed_sort = {"total_speech_s", "n_files", "avg_intra_similarity", "created_at", "max_segment_s"}
    if sort_by not in allowed_sort:
        sort_by = "total_speech_s"

    where_clauses = []
    params = []
    if status:
        where_clauses.append("sc.status = ?")
        params.append(status)
    if min_files > 0:
        where_clauses.append("sc.n_files >= ?")
        params.append(min_files)
    if min_speech_s > 0:
        where_clauses.append("sc.total_speech_s >= ?")
        params.append(min_speech_s)
    if min_segment_s > 0:
        where_clauses.append("""sc.id IN (
            SELECT DISTINCT scm2.cluster_id FROM speaker_cluster_members scm2
            JOIN speakers s2 ON s2.id = scm2.speaker_id
            WHERE s2.total_speech_s >= ?)""")
        params.append(min_segment_s)
    if person_id is not None:
        where_clauses.append("sc.person_id = ?")
        params.append(person_id)
    if operator:
        where_clauses.append("""sc.id IN (
            SELECT DISTINCT scm2.cluster_id FROM speaker_cluster_members scm2
            JOIN speakers s2 ON s2.id = scm2.speaker_id
            JOIN files f2 ON f2.id = s2.file_id
            WHERE f2.operator = ?)""")
        params.append(operator)
    if group_id is not None:
        where_clauses.append("sc.group_id = ?")
        params.append(group_id)
    if grouped_only:
        where_clauses.append("sc.group_id IS NOT NULL")

    where_sql = ("WHERE " + " AND ".join(where_clauses)) if where_clauses else ""
    offset = (page - 1) * per_page

    # Tri spécial pour max_segment_s (calculé via sous-requête)
    if sort_by == "max_segment_s":
        order_sql = "ORDER BY max_segment_s DESC NULLS LAST"
    else:
        order_sql = f"ORDER BY sc.{sort_by} DESC"

    with db.get_db() as conn:
        total = conn.execute(
            f"SELECT COUNT(*) AS c FROM speaker_clusters sc {where_sql}",
            tuple(params),
        ).fetchone()["c"]

        rows = conn.execute(f"""
            SELECT sc.id, sc.n_speakers, sc.n_files, sc.total_speech_s,
                   sc.avg_intra_similarity, sc.status, sc.person_id,
                   sc.label, p.name AS person_name,
                   gt.dossard,
                   sc.best_match_person_id, sc.best_match_score,
                   bmp.name AS best_match_person_name,
                   sc.group_id,
                   (SELECT MAX(s2.total_speech_s)
                    FROM speaker_cluster_members scm2
                    JOIN speakers s2 ON s2.id = scm2.speaker_id
                    WHERE scm2.cluster_id = sc.id) AS max_segment_s
            FROM speaker_clusters sc
            LEFT JOIN persons p ON sc.person_id = p.id
            LEFT JOIN persons bmp ON sc.best_match_person_id = bmp.id
            LEFT JOIN LATERAL (
                SELECT gt2.dossard FROM gps_trackers gt2
                WHERE gt2.person_id = p.id ORDER BY gt2.id LIMIT 1
            ) gt ON TRUE
            {where_sql}
            {order_sql}
            LIMIT ? OFFSET ?
        """, tuple(params) + (per_page, offset)).fetchall()

    clusters = []
    for r in rows:
        c = dict(r)
        c["purity_pct"] = round(c["avg_intra_similarity"] * 100) if c.get("avg_intra_similarity") else 0
        if c.get("max_segment_s") is not None:
            c["max_segment_s"] = round(c["max_segment_s"], 1)
        clusters.append(c)

    return {"total": total, "page": page, "per_page": per_page, "clusters": clusters}


@router.get("/clusters/{cluster_id}")
def get_cluster(cluster_id: int):
    """Détail complet d'un cluster : infos, échantillons depuis fichiers distincts, membres."""
    import json as _json

    with db.get_db() as conn:
        cluster = conn.execute("""
            SELECT sc.id, sc.n_speakers, sc.n_files, sc.total_speech_s,
                   sc.avg_intra_similarity, sc.status, sc.person_id, sc.label,
                   sc.group_id, sc.best_match_person_id, sc.best_match_score,
                   bmp.name AS best_match_person_name,
                   scg.conflict AS group_conflict,
                   scg.label AS group_label,
                   scg.n_pending AS group_n_pending,
                   scg.n_validated AS group_n_validated,
                   (SELECT STRING_AGG(DISTINCT p2.name, ', ' ORDER BY p2.name)
                    FROM speaker_clusters sc2
                    JOIN persons p2 ON p2.id = sc2.person_id
                    WHERE sc2.group_id = sc.group_id AND sc2.status = 'validated'
                   ) AS group_conflict_names
            FROM speaker_clusters sc
            LEFT JOIN persons bmp ON sc.best_match_person_id = bmp.id
            LEFT JOIN speaker_cluster_groups scg ON scg.id = sc.group_id
            WHERE sc.id = ?
        """, (cluster_id,)).fetchone()

        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster introuvable")

        all_members = conn.execute("""
            SELECT scm.speaker_id, f.id AS file_id, f.filename, f.operator,
                   f.extract_path, s.speaker_label, s.total_speech_s,
                   scm.similarity_to_centroid AS similarity,
                   ftr.wall_clock_start AT TIME ZONE 'Africa/Casablanca' AS wc_start_local
            FROM speaker_cluster_members scm
            JOIN speakers s ON s.id = scm.speaker_id
            JOIN files f ON f.id = s.file_id
            LEFT JOIN file_timing_resolved ftr ON ftr.file_id = f.id
            WHERE scm.cluster_id = ?
            ORDER BY scm.similarity_to_centroid DESC
        """, (cluster_id,)).fetchall()

    # 5 samples depuis des fichiers distincts — segment le plus long pour ce speaker.
    seen_files = set()
    samples = []
    for m in all_members:
        if m["file_id"] in seen_files:
            continue
        seen_files.add(m["file_id"])
        d = dict(m)

        start_s, end_s = 0, min(10, d.get("total_speech_s") or 10)
        extract_path = d.get("extract_path")
        if extract_path:
            diar_path = Path("/lrt") / extract_path
            diar_path = diar_path.with_suffix(".diar.json")
            if diar_path.exists():
                try:
                    diar = _json.loads(diar_path.read_text())
                    segs = [
                        s for s in diar.get("segments", [])
                        if s.get("speaker") == d["speaker_label"]
                    ]
                    if segs:
                        best = max(segs, key=lambda s: s["end"] - s["start"])
                        start_s = best["start"]
                        end_s = best["end"]
                except Exception:
                    pass

        d["start_s"] = start_s
        d["end_s"] = end_s
        d["match_score"] = d.pop("similarity", 0)
        d.pop("extract_path", None)

        # Calculer les heures absolues (heure Maroc) si wall_clock disponible
        wc = d.pop("wc_start_local", None)
        if wc is not None:
            try:
                from datetime import datetime as _dt, timedelta as _td
                if hasattr(wc, "strftime"):
                    wc_dt = wc
                else:
                    wc_dt = _dt.fromisoformat(str(wc)[:19])
                abs_start = wc_dt + _td(seconds=start_s)
                abs_end   = wc_dt + _td(seconds=end_s)
                d["abs_start"] = abs_start.strftime("%d/%m %H:%M:%S")
                d["abs_end"]   = abs_end.strftime("%H:%M:%S")  # heure seule (même jour)
                d["abs_date"]  = abs_start.strftime("%d/%m/%Y")
            except Exception:
                d["abs_start"] = None
                d["abs_end"] = None
                d["abs_date"] = None
        else:
            d["abs_start"] = None
            d["abs_end"] = None
            d["abs_date"] = None

        samples.append(d)
        if len(samples) >= 5:
            break

    members = []
    for m in all_members:
        wc = m["wc_start_local"]
        wc_str = None
        if wc is not None:
            try:
                from datetime import datetime as _dt
                wc_dt = wc if hasattr(wc, "strftime") else _dt.fromisoformat(str(wc)[:19])
                wc_str = wc_dt.strftime("%d/%m %H:%M")
            except Exception:
                pass
        members.append({
            "speaker_id": m["speaker_id"],
            "file_id": m["file_id"],
            "filename": m["filename"],
            "operator": m["operator"],
            "speaker_label": m["speaker_label"],
            "total_speech_s": m["total_speech_s"],
            "match_score": m["similarity"],
            "wc_start": wc_str,
        })

    result = dict(cluster)
    result["purity"] = result.pop("avg_intra_similarity", 0)
    result["samples"] = samples
    result["members"] = members
    return result


# ============================================================================
# PORTE UNIQUE DE POSE D'IDENTITÉ (refonte lot 2)
# ----------------------------------------------------------------------------
# Cause racine de 1719 clusters incohérents : 4 chemins d'écriture différents
# posaient une identité avec des effets divergents. Toute attribution
# (cluster -> personne) DOIT passer par `_apply_person_to_cluster`, qui écrit
# atomiquement, dans la transaction de l'appelant :
#   1. speaker_clusters  -> status='validated', person_id, updated_at
#   2. speakers (membres) -> person_id, human_confirmed_at (via la jointure
#      speaker_cluster_members)
# et déclenche ensuite la consolidation en tâche de fond (non bloquante).
# `_clear_speakers_from_person` est la rétrogradation symétrique (incertain/
# rejected sur un cluster -> speakers remis à NULL).
# ============================================================================

# Verrou de rafraichissement des scores. Chaque validation declenche une
# consolidation de la personne, qui declenchait a son tour un recalcul COMPLET de
# speaker_candidates (--reset). Tant que la table faisait 214 lignes personne ne
# l a vu ; depuis le retrait des filtres elle en fait plus de 300 000 et chaque
# passe dure des dizaines de minutes. Resultat mesure le 2026-08-10 : 37 recalculs
# complets en parallele, charge 38 sur le NAS.
# Deux gardes : un verrou (un seul rafraichissement a la fois, les autres passent
# leur tour) et un perimetre reduit (--person-id au lieu de --reset).
_score_refresh_lock = threading.Lock()


def _refresh_scores_async(person_id: int | None = None):
    """Rafraichit les scores en tache de fond, au plus un a la fois.

    person_id renseigne : ne recalcule que les candidats de cette personne
    (upsert ON CONFLICT, aucune ligne en double). person_id None : passe
    complete, reservee aux actions explicites de l utilisateur.
    """
    def _run():
        log = logging.getLogger("editmind.voice")
        if not _score_refresh_lock.acquire(blocking=False):
            log.info("Rafraichissement des scores deja en cours — passe ignoree "
                     "(personne %s)", person_id)
            return
        try:
            if person_id is None:
                subprocess.run(["python", "/scripts/voice/score_clusters.py"],
                               capture_output=True)
                cmd = ["python", "/scripts/voice/compute_candidates.py", "--reset"]
            else:
                cmd = ["python", "/scripts/voice/compute_candidates.py",
                       "--person-id", str(person_id)]
            r = subprocess.run(cmd, capture_output=True)
            if r.returncode != 0:
                log.warning("Rafraichissement des scores en echec (%s) : %s",
                            cmd, r.stderr.decode("utf-8", "replace")[-400:])
        finally:
            _score_refresh_lock.release()

    threading.Thread(target=_run, daemon=True).start()


def _schedule_person_consolidation(person_id, source: str):
    """Relance la consolidation du centroïde de la personne en tâche de fond.

    Non bloquant : un thread daemon exécute le calcul du medoid + le
    rafraîchissement des scores (même mécanisme que `consolidate_one_person`).
    Un petit délai initial laisse la transaction de l'appelant committer,
    sinon le thread lirait des données pas encore visibles.
    """
    if person_id is None:
        return
    import threading
    import time

    def _run():
        import logging
        log = logging.getLogger("editmind.voice")
        time.sleep(0.5)
        try:
            consolidate_one_person(person_id)
        except Exception:
            log.exception("Consolidation voix échouée pour la personne %s (source=%s)", person_id, source)

    threading.Thread(target=_run, daemon=True).start()


def _apply_person_to_cluster(conn, cluster_id: int, person_id: int, source: str) -> int:
    """Porte unique de pose d'identité : valide un cluster pour une personne
    et propage cette identité à tous ses speakers (atomique dans la
    transaction de l'appelant). Retourne le nombre de speakers mis à jour.
    """
    conn.execute(
        "UPDATE speaker_clusters SET status='validated', person_id=?, updated_at=NOW() WHERE id=?",
        (person_id, cluster_id),
    )
    cur = conn.execute(
        """
        UPDATE speakers
        SET person_id = ?, human_confirmed_at = NOW()
        WHERE id IN (
            SELECT speaker_id FROM speaker_cluster_members WHERE cluster_id = ?
        )
        """,
        (person_id, cluster_id),
    )
    speakers_updated = cur.rowcount

    _schedule_person_consolidation(person_id, source)
    return speakers_updated


def _clear_speakers_from_person(conn, cluster_id: int) -> int:
    """Rétrogradation symétrique de la pose d'identité : remet à NULL
    person_id ET human_confirmed_at de tous les speakers du cluster.
    Retourne le nombre de speakers impactés."""
    cur = conn.execute(
        """
        UPDATE speakers
        SET person_id = NULL, human_confirmed_at = NULL
        WHERE person_id IS NOT NULL AND id IN (
            SELECT speaker_id FROM speaker_cluster_members WHERE cluster_id = ?
        )
        """,
        (cluster_id,),
    )
    return cur.rowcount


# ============================================================================
# ⚠️ PIÈGE À CONNAÎTRE — JAMAIS D'APOSTROPHE DANS UN COMMENTAIRE SQL
#
# `editmind_client.db._convert_sql()` traduit les placeholders `?` en `%s` en
# suivant l'état « dans une chaîne / hors chaîne » à coups de bascule sur chaque
# caractère `'`. Il ne connaît PAS les commentaires `--`. Une apostrophe française
# isolée dans un commentaire (« qui n'ont pas ») fait donc croire au convertisseur
# qu'une chaîne est ouverte : tous les `?` suivants restent tels quels, et la
# requête part en erreur de syntaxe côté PostgreSQL, très loin de la vraie cause.
#
# Symptôme observé : `syntax error at or near "OFFSET"` sur un `LIMIT ? OFFSET ?`
# parfaitement valide, à cause d'un commentaire situé 20 lignes plus haut.
#
# Règle : écrire les commentaires SQL sans apostrophe (« qui nont pas » -> tourner
# la phrase autrement). Le vrai correctif serait d'apprendre les commentaires à
# `_convert_sql`, mais cela touche le paquet partagé `editmind_client` — à traiter
# séparément.
# ============================================================================

def _parse_embedding(emb):
    """pgvector rend parfois une chaîne '[0.1,0.2,…]', parfois déjà une liste."""
    if isinstance(emb, str):
        return [float(x) for x in emb.strip("[]").split(",")]
    return emb


def _recompute_cluster_metadata(conn, cluster_id: int) -> None:
    """Recalcule les métadonnées d'un cluster dont la composition a changé.

    Même convention que `scripts/voice/ingest_diar.py` en fin de Phase A : centroïde
    = moyenne des embeddings pondérée par le temps de parole (+1.0 pour qu'un
    speaker muet pèse quand même), normalisée L2 ; `avg_intra_similarity` = cosinus
    moyen des membres à ce centroïde. C'est la convention propre à
    `speaker_clusters.centroid`, à ne pas confondre avec `persons.voice_centroid`
    qui est un medoid (règle P0-2).

    Un cluster devenu vide est laissé intact : c'est à l'appelant de décider de son
    sort, pas à une fonction de recalcul.
    """
    members = conn.execute("""
        SELECT s.id AS speaker_id, s.acoustic_embedding, s.total_speech_s, s.file_id
        FROM speaker_cluster_members scm
        JOIN speakers s ON s.id = scm.speaker_id
        WHERE scm.cluster_id = ? AND s.acoustic_embedding IS NOT NULL
    """, (cluster_id,)).fetchall()
    if not members:
        return

    embeddings = [_parse_embedding(m["acoustic_embedding"]) for m in members]
    weights = [(m["total_speech_s"] or 0.0) + 1.0 for m in members]
    total_w = sum(weights)
    dim = len(embeddings[0])
    centroid = [
        sum(embeddings[j][i] * weights[j] for j in range(len(embeddings))) / total_w
        for i in range(dim)
    ]
    norm = sum(x * x for x in centroid) ** 0.5
    if norm > 1e-8:
        centroid = [x / norm for x in centroid]

    sims = []
    for emb in embeddings:
        dot = sum(a * b for a, b in zip(emb, centroid))
        norm_e = sum(x * x for x in emb) ** 0.5
        sims.append(dot / norm_e if norm_e > 1e-8 else 0.0)
    avg_sim = sum(sims) / len(sims)

    conn.execute("""
        UPDATE speaker_clusters
        SET n_speakers = ?, n_files = ?, total_speech_s = ?, centroid = ?,
            avg_intra_similarity = ?, updated_at = NOW()
        WHERE id = ?
    """, (
        len(members),
        len(set(m["file_id"] for m in members)),
        sum(m["total_speech_s"] or 0.0 for m in members),
        centroid,
        avg_sim,
        cluster_id,
    ))

    for m, sim in zip(members, sims):
        conn.execute(
            "UPDATE speaker_cluster_members SET similarity_to_centroid = ? WHERE speaker_id = ?",
            (sim, m["speaker_id"]),
        )


def _assign_speaker_identity(conn, speaker_id: int, person_id: int, source: str) -> dict:
    """Pose l'identité d'UNE voix, sans jamais écraser un regroupement déjà validé.

    Les endpoints qui agissent au niveau d'un speaker (`voice_id_validate`,
    `validate_and_refresh`, `assign_speaker`, `errors/reassign`, `create_person`)
    appelaient tous `_apply_person_to_cluster` dès que la voix appartenait à un
    cluster — sans regarder à qui ce cluster appartenait. Conséquence : attribuer
    une voix à Marie réattribuait TOUT le cluster validé du Participant A à Marie, voix
    humainement confirmées comprises. C'est précisément la corruption que le lot 2
    devait éliminer, réintroduite par la porte de derrière.

    Trois cas, dans cet ordre :
      1. La voix n'appartient à aucun cluster → on l'identifie seule.
      2. Son cluster est 'pending' (aucune décision humaine dessus) → on valide TOUT
         le cluster via la porte unique. C'est le levier d'échelle du produit :
         valider une voix identifie tout son groupe. Comportement historique
         préservé, c'est le cas nominal.
      3. Son cluster porte déjà une décision (validated/incertain/rejected) pour
         une AUTRE personne — ou pour personne → on ne touche pas au cluster. On
         détache la voix, on l'identifie seule, et on recalcule les métadonnées du
         cluster d'origine. Décision produit actée avec Rémi : « cette voix-là n'est
         pas Allan, c'est Marie » ne doit jamais défaire le groupe du Participant A.

    Retourne un dict décrivant ce qui a été fait, pour que l'appelant puisse en
    informer l'utilisateur.
    """
    row = conn.execute("""
        SELECT scm.cluster_id, sc.status, sc.person_id
        FROM speaker_cluster_members scm
        JOIN speaker_clusters sc ON sc.id = scm.cluster_id
        WHERE scm.speaker_id = ?
    """, (speaker_id,)).fetchone()

    def _identify_alone():
        conn.execute("""
            UPDATE speakers
            SET person_id = ?, human_confirmed_at = NOW(), updated_at = NOW()
            WHERE id = ?
        """, (person_id, speaker_id))
        _schedule_person_consolidation(person_id, source)

    # Cas 1 — voix orpheline
    if not row:
        _identify_alone()
        return {"mode": "speaker_only", "cluster_id": None, "speakers_updated": 1}

    cluster_id = row["cluster_id"]

    # Cas 2 — cluster jamais tranché : on valide tout le groupe (cas nominal)
    if row["status"] == "pending":
        n = _apply_person_to_cluster(conn, cluster_id, person_id, source=source)
        return {"mode": "whole_cluster", "cluster_id": cluster_id, "speakers_updated": n}

    # Cluster déjà tranché pour CETTE personne : rien à défaire, on aligne la voix.
    if row["person_id"] == person_id:
        _identify_alone()
        return {"mode": "speaker_only", "cluster_id": cluster_id, "speakers_updated": 1}

    # Cas 3 — cluster tranché pour quelqu'un d'autre : on détache au lieu d'écraser
    conn.execute("DELETE FROM speaker_cluster_members WHERE speaker_id = ?", (speaker_id,))
    _identify_alone()
    _recompute_cluster_metadata(conn, cluster_id)
    if row["person_id"] is not None:
        _schedule_person_consolidation(row["person_id"], source)
    return {
        "mode": "detached_from_cluster",
        "cluster_id": cluster_id,
        "previous_cluster_person_id": row["person_id"],
        "speakers_updated": 1,
    }


def _cosine_sim(a, b):
    dot = sum(x * y for x, y in zip(a, b))
    na = sum(x * x for x in a) ** 0.5
    nb = sum(x * x for x in b) ** 0.5
    return dot / (na * nb) if na > 1e-8 and nb > 1e-8 else 0


def _refresh_cluster_group(conn, group_id_val: int) -> None:
    """Recompte les métadonnées d'un groupe de clusters après une évolution
    de ses membres (validation / rejet / fusion). Même calcul que celui
    historiquement fait inline dans assign_cluster."""
    counts = conn.execute("""
        SELECT
            COUNT(*) FILTER (WHERE status = 'pending')   AS n_pending,
            COUNT(*) FILTER (WHERE status = 'validated') AS n_validated,
            COUNT(*) FILTER (WHERE status = 'incertain') AS n_incertain,
            COUNT(*) AS n_clusters
        FROM speaker_clusters
        WHERE group_id = ? AND status NOT IN ('rejected', 'merged')
    """, (group_id_val,)).fetchone()

    val_persons = conn.execute("""
        SELECT person_id, p.name AS person_name, COUNT(*) AS cnt
        FROM speaker_clusters sc
        LEFT JOIN persons p ON p.id = sc.person_id
        WHERE sc.group_id = ? AND sc.status = 'validated' AND sc.person_id IS NOT NULL
        GROUP BY sc.person_id, p.name
        ORDER BY cnt DESC
    """, (group_id_val,)).fetchall()

    conflict = len(val_persons) > 1
    dominant_pid = val_persons[0]["person_id"] if val_persons else None
    dominant_label = val_persons[0]["person_name"] if val_persons else None

    conn.execute("""
        UPDATE speaker_cluster_groups
        SET n_clusters   = ?,
            n_pending    = ?,
            n_validated  = ?,
            n_incertain  = ?,
            person_id    = ?,
            conflict     = ?,
            label        = ?,
            updated_at   = NOW()
        WHERE id = ?
    """, (
        counts["n_clusters"],
        counts["n_pending"],
        counts["n_validated"],
        counts["n_incertain"],
        None if conflict else dominant_pid,
        conflict,
        dominant_label,
        group_id_val,
    ))


@router.post("/clusters/{cluster_id}/assign")
def assign_cluster(cluster_id: int, payload: dict = Body(...)):
    """Valide, rejette ou marque incertain un cluster."""
    action = payload.get("action")
    if action not in ("validated", "rejected", "incertain", "skip"):
        raise HTTPException(status_code=400, detail="action must be 'validated', 'rejected', 'incertain', or 'skip'")

    if action == "skip":
        return {"ok": True, "person_name": None, "speakers_updated": 0}

    person_id = payload.get("person_id")
    new_person_name = payload.get("new_person_name")
    new_person_role = payload.get("new_person_role", "participant")

    with db.get_db() as conn:
        cluster = conn.execute(
            "SELECT id FROM speaker_clusters WHERE id = ?", (cluster_id,)
        ).fetchone()
        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster introuvable")

        if new_person_name and new_person_name.strip() and not person_id:
            # Garde de dédoublonnage insensible à la casse (même pattern que
            # voice_id_create_person) : on ne crée jamais un doublon via cette porte.
            # Voir livrables du lot 4 — corrigé à la source après vérification que
            # l'INSERT aval ne faisait aucun contrôle LOWER().
            existing_person = conn.execute(
                "SELECT id FROM persons WHERE LOWER(name) = LOWER(?)",
                (new_person_name.strip(),),
            ).fetchone()
            if existing_person:
                raise HTTPException(
                    status_code=409,
                    detail=f"La personne '{new_person_name.strip()}' existe déjà (id={existing_person['id']})",
                )
            row = conn.execute(
                "INSERT INTO persons (name, role) VALUES (?, ?) RETURNING id",
                (new_person_name.strip(), new_person_role),
            ).fetchone()
            person_id = row["id"]

        speakers_updated = 0
        if action == "incertain":
            conn.execute(
                "UPDATE speaker_clusters SET status = 'incertain', person_id = NULL, updated_at = NOW() WHERE id = ?",
                (cluster_id,),
            )
            _clear_speakers_from_person(conn, cluster_id)
        elif action == "rejected":
            conn.execute(
                "UPDATE speaker_clusters SET status = 'rejected', person_id = NULL, updated_at = NOW() WHERE id = ?",
                (cluster_id,),
            )
            _clear_speakers_from_person(conn, cluster_id)
        elif action == "validated":
            if not person_id:
                raise HTTPException(status_code=400, detail="person_id requis pour valider un cluster")
            speakers_updated = _apply_person_to_cluster(conn, cluster_id, person_id, source="assign_cluster")

        # ── Mise à jour de speaker_cluster_groups si le cluster appartient à un groupe ──
        grow = conn.execute(
            "SELECT group_id FROM speaker_clusters WHERE id = ?", (cluster_id,)
        ).fetchone()
        group_id_val = grow["group_id"] if grow else None

        if group_id_val is not None:
            _refresh_cluster_group(conn, group_id_val)

        person_name = None
        if person_id:
            prow = conn.execute("SELECT name FROM persons WHERE id = ?", (person_id,)).fetchone()
            if prow:
                person_name = prow["name"]

    return {"ok": True, "person_name": person_name, "speakers_updated": speakers_updated, "group_refreshed": group_id_val is not None}


@router.post("/clusters/{cluster_id}/remove-from-group")
def remove_cluster_from_group(cluster_id: int):
    """Retire un cluster de son groupe (met group_id à NULL).
    Utilisé pour corriger les faux positifs manuellement.
    """
    with db.get_db() as conn:
        cluster = conn.execute(
            "SELECT id, group_id FROM speaker_clusters WHERE id = ?", (cluster_id,)
        ).fetchone()
        if not cluster:
            raise HTTPException(status_code=404, detail="Cluster introuvable")
        old_group = cluster["group_id"]
        conn.execute(
            "UPDATE speaker_clusters SET group_id = NULL WHERE id = ?", (cluster_id,)
        )
        if old_group is not None:
            conn.execute("""
                UPDATE speaker_cluster_groups
                SET n_clusters = n_clusters - 1, updated_at = NOW()
                WHERE id = ?
            """, (old_group,))
    return {"ok": True, "cluster_id": cluster_id, "removed_from_group": old_group}


@router.get("/clusters/{cluster_id}/suggestions")
def cluster_suggestions(cluster_id: int):
    """Suggestions de personnes basées sur la similarité cosinus des centroïdes.
    Utilise voice_centroid (consolidé) si disponible, sinon moyenne des clusters."""
    with db.get_db() as conn:
        target = conn.execute(
            "SELECT centroid FROM speaker_clusters WHERE id = ? AND centroid IS NOT NULL",
            (cluster_id,),
        ).fetchone()
        if not target:
            return []

        t_emb = target["centroid"]
        if isinstance(t_emb, str):
            t_emb = [float(x) for x in t_emb.strip("[]").split(",")]

        # Persons with precomputed voice_centroid
        persons_with_vc = conn.execute("""
            SELECT id AS person_id, name AS person_name, role, voice_centroid
            FROM persons WHERE voice_centroid IS NOT NULL
        """).fetchall()

        fallback_rows = conn.execute("""
            SELECT p.id AS person_id, p.name AS person_name, p.role, sc.centroid
            FROM speaker_clusters sc
            JOIN persons p ON sc.person_id = p.id
            WHERE sc.status = 'validated' AND sc.centroid IS NOT NULL AND sc.id != ?
        """, (cluster_id,)).fetchall()

    from collections import defaultdict

    def cosine_sim(a, b):
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(x * x for x in b) ** 0.5
        return dot / (na * nb) if na > 1e-8 and nb > 1e-8 else 0

    results = {}

    # Persons with voice_centroid (priority)
    for r in persons_with_vc:
        vc = r["voice_centroid"]
        if isinstance(vc, str):
            vc = [float(x) for x in vc.strip("[]").split(",")]
        sim = cosine_sim(t_emb, vc)
        if sim > 0.70:
            results[r["person_id"]] = {
                "person_id": r["person_id"],
                "person_name": r["person_name"],
                "role": r["role"],
                "similarity": round(sim, 4),
            }

    # Fallback for persons without voice_centroid
    person_sims = defaultdict(lambda: {"sims": [], "name": "", "role": ""})
    for r in fallback_rows:
        pid = r["person_id"]
        if pid in results:
            continue
        emb = r["centroid"]
        if isinstance(emb, str):
            emb = [float(x) for x in emb.strip("[]").split(",")]
        sim = cosine_sim(t_emb, emb)
        person_sims[pid]["sims"].append(sim)
        person_sims[pid]["name"] = r["person_name"]
        person_sims[pid]["role"] = r["role"]

    for pid, data in person_sims.items():
        if pid in results:
            continue
        avg_sim = sum(data["sims"]) / len(data["sims"])
        if avg_sim > 0.70:
            results[pid] = {
                "person_id": pid,
                "person_name": data["name"],
                "role": data["role"],
                "similarity": round(avg_sim, 4),
            }

    out = sorted(results.values(), key=lambda x: x["similarity"], reverse=True)
    return out[:3]


@router.post("/clusters/merge")
def merge_clusters(payload: dict = Body(...)):
    """Fusionne plusieurs clusters en un seul."""
    cluster_ids = payload.get("cluster_ids", [])
    person_id = payload.get("person_id")
    label = payload.get("label")

    if len(cluster_ids) < 2:
        raise HTTPException(status_code=400, detail="Au moins 2 clusters requis")

    with db.get_db() as conn:
        # Vérifier que tous les clusters existent
        placeholders = ",".join(["?"] * len(cluster_ids))
        existing = conn.execute(
            f"SELECT id FROM speaker_clusters WHERE id IN ({placeholders})",
            tuple(cluster_ids),
        ).fetchall()
        if len(existing) != len(cluster_ids):
            raise HTTPException(status_code=400, detail="Un ou plusieurs clusters introuvables")

        # Sécurité / fusion cohérente (lot 2 / TÂCHE 6) :
        # - refuser si deux clusters appartiennent à des personnes différentes
        #   (plutôt que de choisir silencieusement une des deux) ;
        # - ne jamais fusionner un cluster 'rejected' ni 'merged'.
        cluster_rows = conn.execute(
            f"SELECT id, person_id, status, group_id FROM speaker_clusters WHERE id IN ({placeholders})",
            tuple(cluster_ids),
        ).fetchall()
        by_id = {r["id"]: r for r in cluster_rows}
        person_discordants = {r["person_id"] for r in cluster_rows if r["person_id"] is not None}
        if len(person_discordants) > 1:
            raise HTTPException(
                status_code=409,
                detail="Fusion refusée : les clusters appartiennent à des personnes différentes",
            )
        for cid in cluster_ids:
            if by_id[cid]["status"] in ("rejected", "merged"):
                raise HTTPException(
                    status_code=400,
                    detail=f"Cluster {cid} au statut '{by_id[cid]['status']}', impossible à fusionner",
                )
        affected_groups = {r["group_id"] for r in cluster_rows if r["group_id"] is not None}

        # Récupérer tous les speakers membres avec embeddings
        members = conn.execute(f"""
            SELECT scm.speaker_id, s.acoustic_embedding, s.total_speech_s, s.file_id
            FROM speaker_cluster_members scm
            JOIN speakers s ON s.id = scm.speaker_id
            WHERE scm.cluster_id IN ({placeholders})
              AND s.acoustic_embedding IS NOT NULL
        """, tuple(cluster_ids)).fetchall()

        if not members:
            raise HTTPException(status_code=400, detail="Aucun speaker avec embedding dans ces clusters")

        # Calculer le nouveau centroïde en Python
        embeddings = []
        for m in members:
            emb = m["acoustic_embedding"]
            if isinstance(emb, str):
                emb = [float(x) for x in emb.strip("[]").split(",")]
            embeddings.append(emb)

        n = len(embeddings)
        dim = len(embeddings[0])
        centroid = [sum(embeddings[j][i] for j in range(n)) / n for i in range(dim)]
        # L2 normalize
        norm = sum(x * x for x in centroid) ** 0.5
        if norm > 1e-8:
            centroid = [x / norm for x in centroid]

        # Calculer avg_intra_similarity
        total_sim = 0
        for emb in embeddings:
            dot = sum(a * b for a, b in zip(emb, centroid))
            norm_e = sum(x * x for x in emb) ** 0.5
            norm_c = sum(x * x for x in centroid) ** 0.5
            if norm_e > 1e-8 and norm_c > 1e-8:
                total_sim += dot / (norm_e * norm_c)
        avg_sim = total_sim / n if n > 0 else 0

        n_speakers = len(members)
        n_files = len(set(m["file_id"] for m in members))
        total_speech = sum(m["total_speech_s"] or 0 for m in members)
        new_status = "validated" if person_id else "pending"

        # Créer le nouveau cluster
        new_cluster = conn.execute("""
            INSERT INTO speaker_clusters
                (centroid, n_speakers, n_files, total_speech_s, avg_intra_similarity,
                 status, person_id, label)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
        """, (centroid, n_speakers, n_files, total_speech, avg_sim,
              new_status, person_id, label)).fetchone()
        new_id = new_cluster["id"]

        # Migrer les membres
        conn.execute(f"""
            UPDATE speaker_cluster_members SET cluster_id = ?
            WHERE cluster_id IN ({placeholders})
        """, (new_id,) + tuple(cluster_ids))

        # Recalculer similarity_to_centroid pour chaque membre
        for m in members:
            emb = m["acoustic_embedding"]
            if isinstance(emb, str):
                emb = [float(x) for x in emb.strip("[]").split(",")]
            dot = sum(a * b for a, b in zip(emb, centroid))
            norm_e = sum(x * x for x in emb) ** 0.5
            norm_c = sum(x * x for x in centroid) ** 0.5
            sim = dot / (norm_e * norm_c) if norm_e > 1e-8 and norm_c > 1e-8 else 0
            conn.execute(
                "UPDATE speaker_cluster_members SET similarity_to_centroid = ? WHERE speaker_id = ?",
                (sim, m["speaker_id"]),
            )

        # Marquer les anciens clusters comme merged
        conn.execute(f"""
            UPDATE speaker_clusters SET status = 'merged', merged_into_id = ?, updated_at = NOW()
            WHERE id IN ({placeholders})
        """, (new_id,) + tuple(cluster_ids))

        # Propager person_id sur les speakers si validé
        if person_id:
            conn.execute("""
                UPDATE speakers SET person_id = ?
                WHERE id IN (SELECT speaker_id FROM speaker_cluster_members WHERE cluster_id = ?)
            """, (person_id, new_id))

        # Compteurs des groupes concernés : les anciens clusters fusionnés sont
        # passés à 'merged' (exclus des compteurs), on recompte donc les groupes
        # auxquels ils appartenaient — même calcul que `_refresh_cluster_group`.
        for gid in affected_groups:
            _refresh_cluster_group(conn, gid)

    return {"ok": True, "id": new_id, "n_speakers": n_speakers, "n_files": n_files,
            "total_speech_s": total_speech}


# ============================================================================
# CLUSTER GROUPS
# ============================================================================

@router.get("/cluster-groups")
def list_cluster_groups():
    """Liste tous les groupes de clusters avec leurs métadonnées.
    Retourne trois sections : named (personne connue), suspect (conflit), unknown (inconnu).
    """
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT scg.id AS group_id, scg.person_id, scg.conflict,
                   scg.n_clusters, scg.n_validated, scg.n_pending, scg.n_incertain,
                   scg.label,
                   p.name AS person_name,
                   (SELECT STRING_AGG(DISTINCT p2.name, ', ' ORDER BY p2.name)
                    FROM speaker_clusters sc2
                    JOIN persons p2 ON p2.id = sc2.person_id
                    WHERE sc2.group_id = scg.id AND sc2.status = 'validated'
                   ) AS conflict_names
            FROM speaker_cluster_groups scg
            LEFT JOIN persons p ON p.id = scg.person_id
            ORDER BY
                CASE WHEN scg.conflict THEN 1 WHEN scg.person_id IS NULL THEN 3 ELSE 2 END,
                scg.n_pending DESC
        """).fetchall()

    named   = []
    suspect = []
    unknown = []
    for r in rows:
        g = dict(r)
        if g["conflict"]:
            suspect.append(g)
        elif g["person_id"] is not None:
            named.append(g)
        else:
            unknown.append(g)

    return {"named": named, "suspect": suspect, "unknown": unknown}


@router.post("/cluster-groups/recompute")
async def recompute_cluster_groups():
    """Relance group_clusters.py pour recalculer tous les groupes depuis zéro.
    Bloquant côté serveur (~10-30s), appeler depuis l'UI avec un spinner.
    """
    script = Path("/scripts/voice/group_clusters.py")
    if not script.exists():
        raise HTTPException(status_code=500, detail="Script group_clusters.py introuvable")

    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: subprocess.run(
                [sys.executable, str(script)],
                capture_output=True,
                text=True,
                timeout=120,
            ),
        )
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Timeout : le recalcul a dépassé 2 minutes")

    if result.returncode != 0:
        raise HTTPException(
            status_code=500,
            detail=f"Erreur script : {result.stderr[-500:] if result.stderr else 'inconnu'}"
        )

    # Extraire les stats de la dernière ligne du stdout
    lines = [l.strip() for l in result.stdout.splitlines() if l.strip()]
    summary = lines[-1] if lines else "Recalcul terminé"
    return {"ok": True, "summary": summary, "output": result.stdout[-1000:]}


# ============================================================================
# REFRESH ALL — étape 3 après import de selfies vocaux
# (regroupement + suggestions, lancé depuis l'interface « Personnes »)
# Relance en arrière-plan ingest_diar --cluster-only puis compute_candidates
# --reset. Une seule exécution à la fois ; l'état est exposé via /status.
# Contrairement aux rafraîchissements plus anciens (consolidate_all/_one),
# le code retour et les dernières lignes de stderr de chaque étape sont
# journalisés et mémorisés : un échec ne passe plus inaperçu.
# ============================================================================

import threading as _threading

# Protège le couple « test du drapeau running + prise du drapeau » : sans lui,
# deux requêtes simultanées lanceraient deux fois le même traitement lourd.
_refresh_lock = _threading.Lock()

_refresh_status = {
    "running": False,
    "step": None,
    "started_at": None,
    "finished_at": None,
    "ok": None,
    "steps": [],
    "error": None,
}


def _now_iso():
    import datetime
    return datetime.datetime.now().isoformat()


def _run_refresh_all():
    import logging
    import time
    log = logging.getLogger("editmind.voice")

    steps = [
        {
            "name": "ingest_diar",
            # Pas de --threshold ici : on laisse le defaut du script, qui porte la regle
            # decidee et calibree (75 % de ressemblance). Le seuil etait fige a 0.42 —
            # 58 % de ressemblance — et le bouton contournait donc silencieusement la regle :
            # 31 groupes ont ete crees a 61-68 % de ressemblance le 2026-08-11.
            "cmd": ["python", "/scripts/voice/ingest_diar.py", "--cluster-only"],
            "timeout": 600,
        },
        {
            "name": "compute_candidates",
            "cmd": ["python", "/scripts/voice/compute_candidates.py", "--reset"],
            "timeout": 1800,
        },
    ]

    ok = True
    error = None
    try:
        for s in steps:
            _refresh_status["step"] = s["name"]
            t0 = time.time()
            try:
                r = subprocess.run(s["cmd"], capture_output=True, text=True, timeout=s["timeout"])
                dur = round(time.time() - t0, 1)
                tail = ((r.stderr or r.stdout) if r.returncode != 0 else r.stderr or "") or ""
                tail = tail[-2000:].strip()
                s["returncode"] = r.returncode
                s["duration_s"] = dur
                s["tail"] = tail
                if r.returncode != 0:
                    ok = False
                    log.error("refresh-all: %s échec rc=%s tail=%s", s["name"], r.returncode, tail[-500:])
                else:
                    log.info("refresh-all: %s OK en %.1fs tail=%s", s["name"], dur, tail[-200:])
            except subprocess.TimeoutExpired:
                s["returncode"] = None
                s["duration_s"] = round(time.time() - t0, 1)
                s["tail"] = "TIMEOUT (dépasse {0}s)".format(s["timeout"])
                ok = False
                log.error("refresh-all: %s timeout après %ss", s["name"], s["timeout"])
    except Exception:
        ok = False
        error = "Exception inattendue dans refresh-all"
        log.exception("refresh-all: exception inattendue")

    _refresh_status["running"] = False
    _refresh_status["step"] = None
    _refresh_status["finished_at"] = _now_iso()
    _refresh_status["ok"] = ok
    _refresh_status["error"] = error
    _refresh_status["steps"] = steps


@router.post("/voice-id/refresh-all")
def voice_id_refresh_all():
    """Relance le regroupement et les suggestions après import de selfies vocaux.

    Étape 3 de la chaîne (l'étape 2, l'extraction de l'empreinte, est faite par
    process_selfie_pyannote.py lancé depuis le Mac). Enchaîne en arrière-plan,
    dans l'ordre : ingest_diar.py --cluster-only (seuil par defaut du script,
    75 % de ressemblance), puis
    compute_candidates.py --reset. Non bloquant pour le client. Refuse une
    seconde exécution simultanée (409). Suivre l'état via GET .../status.
    """
    import threading
    # Le test « déjà en cours » et la prise du drapeau doivent être atomiques :
    # sans verrou, deux requêtes rapprochées passent toutes les deux le test et
    # lancent deux fois un traitement de plusieurs minutes sur les mêmes données.
    with _refresh_lock:
        if _refresh_status["running"]:
            raise HTTPException(
                status_code=409,
                detail="Un recalcul du regroupement et des suggestions est déjà en cours",
            )
        _refresh_status.update({
            "running": True,
            "step": None,
            "started_at": _now_iso(),
            "finished_at": None,
            "ok": None,
            "steps": [],
            "error": None,
        })
    threading.Thread(target=_run_refresh_all, daemon=True).start()
    return {"running": True, "step": None}


@router.get("/voice-id/refresh-all/status")
def voice_id_refresh_all_status():
    """État de la dernière exécution de refresh-all (regroupement + suggestions)."""
    return dict(_refresh_status)


# ============================================================================
# CENTROID CONSOLIDATION — persons.voice_centroid (correctif P0-2)
# ============================================================================
# Avant correctif : moyenne pondérée par total_speech_s, sans filtre is_noise,
# suivie d'une auto-validation des clusters pending à similarité > 0.90.
# Cela créait une boucle de contamination (cf. l'ancien
# docs/audits/recommandation_centroide_20260711.md §1.3) : un faux positif
# assigné avec beaucoup de temps de parole faisait dériver la moyenne, qui
# auto-validait de nouveaux clusters de l'imposteur, qui faisait dériver la
# moyenne encore plus. Après correctif : medoid + cascade de pureté (via
# modules.voice_helpers, filtre is_noise inclus), AUCUNE auto-validation —
# ces endpoints ne font plus que proposer un centroïde recalculé ; la
# validation d'un cluster reste un acte humain via /clusters/{id}/assign.
# ============================================================================

@router.post("/persons/consolidate")
def consolidate_all_persons():
    """Calcule voice_centroid pour toutes les personnes par medoid + cascade
    de pureté (méthode de référence unique, cf. modules.voice_helpers). Ne
    valide plus automatiquement aucun cluster — utiliser /clusters/{id}/assign."""
    with db.get_db() as conn:
        person_rows = conn.execute("""
            SELECT DISTINCT s.person_id
            FROM speakers s
            WHERE s.person_id IS NOT NULL
              AND NOT s.is_noise
              AND s.acoustic_embedding IS NOT NULL
        """).fetchall()

        persons_updated = 0
        for r in person_rows:
            res = voice_helpers.compute_person_medoid_centroid(conn, r["person_id"])
            if res is not None:
                persons_updated += 1

    # Rafraîchir les scores en arrière-plan (score_clusters puis compute_candidates) —
    # aucune assignation automatique : score_clusters.py écrit uniquement
    # best_match_person_id/best_match_score, à valider humainement via /clusters.
    _refresh_scores_async(None)

    return {
        "persons_updated": persons_updated,
        "method": "medoid",
        "score_refresh": "running in background",
    }


@router.post("/persons/{person_id}/consolidate")
def consolidate_one_person(person_id: int):
    """Calcule voice_centroid pour une personne par medoid + cascade de pureté
    (méthode de référence unique, cf. modules.voice_helpers). Ne valide plus
    automatiquement aucun cluster — utiliser /clusters/{id}/assign."""
    with db.get_db() as conn:
        person = conn.execute("SELECT id, name FROM persons WHERE id = ?", (person_id,)).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne introuvable")

        res = voice_helpers.compute_person_medoid_centroid(conn, person_id)

    if res is None:
        return {"voice_centroid_updated": False, "n_speakers_used": 0, "method": "medoid"}

    _refresh_scores_async(person_id)

    return {
        "voice_centroid_updated": True,
        "n_speakers_used": res["n_speakers_used"],
        "n_speakers_total": res["n_speakers_total"],
        "threshold_used": res["threshold_used"],
        "target_reached": res["target_reached"],
        "method": "medoid",
        "score_refresh": "running in background",
    }


@router.post("/persons/{person_id}/recompute-centroid")
def voice_id_recompute_centroid(
    person_id: int,
    target: int = Query(default=3, ge=1, le=10, description="Min speakers pour target atteint"),
    cascade: str = Query(default="70,50,0", description="Seuils pureté en cascade, séparés par virgule"),
):
    """Recalcule voice_centroid pour UNE personne en utilisant medoid + cascade adaptative.

    Comportement :
      - Si ≥ TARGET speakers à pureté ≥ seuil : medoid des embeddings → centroïde
      - Sinon on descend la cascade (70 → 50 → 0) jusqu'à atteindre TARGET
      - Si impossible (très peu de speakers validés) : medoid des speakers disponibles
      - Si AUCUN speaker validé : voice_centroid inchangé (l'éventuel selfie garde le sien)

    Met à jour les colonnes centroid_threshold_used, centroid_n_speakers,
    centroid_method, centroid_computed_at, centroid_target_reached.
    """
    cascade_seuils = tuple(float(x) for x in cascade.split(","))

    with db.get_db() as conn:
        p = conn.execute("SELECT id, name FROM persons WHERE id = ?", [person_id]).fetchone()
        if not p:
            raise HTTPException(status_code=404, detail="Personne non trouvée")

        res = voice_helpers.compute_person_medoid_centroid(
            conn, person_id, target=target, cascade_seuils=cascade_seuils
        )

    if res is None:
        return {
            "status": "skipped",
            "reason": "no_validated_speakers",
            "person_id": person_id,
            "name": p["name"],
            "centroid_unchanged": True,
        }

    return {
        "status": "success",
        "person_id": person_id,
        "name": p["name"],
        "threshold_used": res["threshold_used"],
        "n_speakers_used": res["n_speakers_used"],
        "n_speakers_total": res["n_speakers_total"],
        "target_reached": res["target_reached"],
        "method": "medoid",
    }


# ============================================================================
# VOICE IDENTIFICATION API — Phase 3/4 Endpoints
# ============================================================================

@router.get("/voice-id/stats")
def voice_id_stats():
    """Overview stats for the voice-id dashboard header.

    total_speech_s et identified_speech_s excluent les speakers marqués is_noise
    (= détection de bruit, musique, silence : pas à identifier). Sinon le ratio
    pct_identified_speech était artificiellement bas (bug fixé 2026-04-20).

    Les speakers marqués `is_noise` ne sont PAS à identifier, donc ils doivent
    être exclus du dénominateur. Idem pour le numérateur (par cohérence, même si
    un speaker is_noise ne devrait pas avoir person_id).
    """
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT
                (SELECT COUNT(DISTINCT person_id) FROM speakers WHERE person_id IS NOT NULL) as identified_persons,
                -- Lu par l'interface (« 86/114 ») mais absent d'ici : elle retombait sur
                -- un 114 codé en dur, faux depuis longtemps (118 personnes en base).
                (SELECT COUNT(*) FROM persons) as total_persons,
                (SELECT COUNT(*) FROM speakers WHERE person_id IS NOT NULL AND NOT is_noise) as identified_speakers,
                (SELECT COUNT(*) FROM speakers WHERE person_id IS NULL AND NOT is_noise) as unidentified_speakers,
                (SELECT COUNT(*) FROM speaker_candidates WHERE status = 'suggested') as pending_candidates,
                (SELECT COUNT(*) FROM speaker_candidates WHERE status = 'validated') as validated_candidates,
                (SELECT COALESCE(MAX(s_composite), 0) FROM speaker_candidates WHERE status = 'suggested') as best_score,
                (SELECT COALESCE(SUM(total_speech_s), 0) FROM speakers
                    WHERE person_id IS NOT NULL AND NOT is_noise) as identified_speech_s,
                (SELECT COALESCE(SUM(total_speech_s), 0) FROM speakers
                    WHERE NOT is_noise) as total_speech_s,
                -- ATTENTION : aucune apostrophe dans les commentaires SQL (voir la
                -- note plus haut dans ce fichier). Activité du jour : ces deux
                -- champs étaient lus par le front mais absents ici, les cartes
                -- affichaient donc un tiret sous un « +12% vs hier » codé en dur.
                (SELECT COUNT(*) FROM speakers
                    WHERE human_confirmed_at::date = CURRENT_DATE) as validated_today,
                (SELECT COUNT(*) FROM speaker_candidates
                    WHERE status = 'rejected' AND computed_at::date = CURRENT_DATE) as rejected_today,
                -- Voix rattachées automatiquement à un groupe validé, en attente de
                -- confirmation humaine (cf. /voice-id/person/{id}/pending-attachments).
                (SELECT COUNT(*) FROM speaker_cluster_members scm
                    JOIN speaker_clusters c ON c.id = scm.cluster_id
                    JOIN speakers s2 ON s2.id = scm.speaker_id
                    WHERE c.status = 'validated' AND c.person_id IS NOT NULL
                      AND s2.person_id IS NULL) as pending_attachments
        """).fetchone()

    result = dict(row) if row else {
        "identified_persons": 0,
        "identified_speakers": 0,
        "unidentified_speakers": 0,
        "pending_candidates": 0,
        "validated_candidates": 0,
        "best_score": 0.0,
        "identified_speech_s": 0.0,
        "total_speech_s": 0.0,
        "validated_today": 0,
        "rejected_today": 0,
        "pending_attachments": 0,
    }
    # Pct durée identifiée (0-100, 1 décimale) — exclut is_noise pour fiabilité
    total = result.get("total_speech_s") or 0
    identified = result.get("identified_speech_s") or 0
    result["pct_identified_speech"] = round((identified / total) * 100, 1) if total > 0 else 0.0
    return result


@router.get("/voice-id/persons-summary")
def voice_id_persons_summary(
    limit: int = Query(default=100, le=1000),
    offset: int = 0,
):
    """Returns persons with voice identification stats. Person-centric view."""
    with db.get_db() as conn:
        total = conn.execute("SELECT COUNT(*) as c FROM persons").fetchone()["c"]

        rows = conn.execute("""
            SELECT p.id, p.name, p.dossard, p.race_category,
                   (p.voice_centroid IS NOT NULL) as has_centroid,
                   (SELECT COUNT(*) FROM speakers s WHERE s.person_id = p.id) as n_validated,
                   (SELECT COUNT(*) FROM speaker_candidates sc
                    WHERE sc.person_id = p.id AND sc.status = 'suggested') as n_candidates,
                   (SELECT MAX(sc.s_composite) FROM speaker_candidates sc
                    WHERE sc.person_id = p.id AND sc.status = 'suggested') as best_composite,
                   (SELECT MAX(sc.s_vocal) FROM speaker_candidates sc
                    WHERE sc.person_id = p.id AND sc.status = 'suggested') as best_vocal,
                   -- Pureté max parmi les candidats non identifiés (issu de speaker_segments, migration 016)
                   (SELECT MAX(s.purity_pct) FROM speaker_candidates sc
                    JOIN speakers s ON sc.speaker_id = s.id
                    WHERE sc.person_id = p.id AND sc.status = 'suggested') as best_purity,
                   (SELECT COALESCE(SUM(s.total_speech_s), 0) FROM speakers s
                    WHERE s.person_id = p.id) as total_speech_s,
                   -- Voix rattachées automatiquement par la Phase A du regroupement a
                   -- un cluster deja valide pour cette personne, mais sans identite
                   -- posee : la machine ne valide jamais seule (regle P0-2). Elles
                   -- attendent une confirmation humaine.
                   -- ATTENTION : aucune apostrophe ici, elle casserait la conversion
                   -- des placeholders (voir la note en tete de ce fichier).
                   (SELECT COUNT(*) FROM speaker_cluster_members scm
                    JOIN speaker_clusters c ON c.id = scm.cluster_id
                    JOIN speakers s2 ON s2.id = scm.speaker_id
                    WHERE c.status = 'validated' AND c.person_id = p.id
                      AND s2.person_id IS NULL) as n_pending_attachments
            FROM persons p
            ORDER BY n_candidates DESC, best_composite DESC NULLS LAST, p.name ASC
            LIMIT ? OFFSET ?
        """, [limit, offset]).fetchall()

        # Durée de la plus longue prise de parole parmi les voix à traiter de chaque
        # personne (candidats ET rattachements en attente de confirmation). Le curseur
        # « plus longue prise » de l interface filtre la liste des personnes sur cette
        # valeur : une seule jointure agrégée pour toutes les personnes, bien plus
        # rapide qu une sous-requete par ligne (mesure : endpoints ~9 ms avant).
        max_rows = conn.execute("""
            SELECT voip.person_id, MAX(seg.max_s) AS max_segment_s
            FROM (
                SELECT speaker_id, MAX(duration_s) AS max_s
                FROM speaker_segments
                GROUP BY speaker_id
            ) seg
            JOIN (
                SELECT sc.person_id, sc.speaker_id
                FROM speaker_candidates sc
                WHERE sc.status = 'suggested'
                UNION ALL
                SELECT c.person_id, scm.speaker_id
                FROM speaker_cluster_members scm
                JOIN speaker_clusters c ON c.id = scm.cluster_id
                JOIN speakers sp ON sp.id = scm.speaker_id
                WHERE c.status = 'validated' AND sp.person_id IS NULL
            ) voip ON voip.speaker_id = seg.speaker_id
            GROUP BY voip.person_id
        """).fetchall()
        max_by_person = {r["person_id"]: r["max_segment_s"] for r in max_rows}

    result = [dict(row) for row in rows]
    for p in result:
        m = max_by_person.get(p["id"])
        p["max_segment_s"] = round(m, 1) if m is not None else 0.0

    return {
        "total": total,
        "persons": result,
    }


@router.get("/voice-id/persons-above-seuil")
def voice_id_persons_above_seuil(
    seuil: int = Query(default=0, ge=0, le=100, description="Pourcentage de ressemblance vocale (100 = empreintes identiques)"),
):
    """Comptage vivant des candidats par personne au seuil du curseur.

    L endpoint est volontairement leger : une seule passe d agregat sur
    `speaker_candidates` (mesure : ~45 a 65 ms), contrairement a
    /persons-summary qui cumule une dizaine de sous-requetes par personne et
    repond en ~2 s. Le curseur Seuil de l interface le rappelle (temporise a
    250 ms) pour mettre a jour a la fois le compteur « N cand. » de chaque
    personne et la visibilite de la liste (une personne n apparait que si elle
    a au moins un candidat dont la ressemblance vocale depasse le seuil).

    La ressemblance est `speaker_candidates.s_vocal`, la similarite cosinus
    brute des empreintes vocales (1.0 = identiques). A seuil 0 la requete
    renvoie toutes les personnes avec leur total, identique a /persons-summary.
    """
    seuil_float = seuil / 100.0
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT sc.person_id, COUNT(*) AS n_candidates
            FROM speaker_candidates sc
            WHERE sc.status = 'suggested' AND sc.s_vocal >= ?
            GROUP BY sc.person_id
        """, [seuil_float]).fetchall()
    return {
        "seuil": seuil,
        "persons": [dict(r) for r in rows],
    }


def _speaker_solo_stats(conn, speaker_id: int):
    """Indicateurs de parole isolée d'un speaker, depuis `speaker_segments`.

    Source de vérité de l'avertissement « cette voix ne parle jamais seule » :
    c est `speaker_segments` qui sert aussi la bande de temps (pas
    `speakers.total_solo_s`, dont le mode de calcul diffère — vérifié en base).
    Retourne n_segments, n_solo_segments et solo_speech_s (secondes de parole
    pendant lesquelles le speaker est seul). Sert aux endpoints candidates pour
    afficher l'avertissement sur la carte, sans ouvrir le lecteur.
    """
    # max_segment_s (plus longue prise de parole) est lu ici car cette requête
    # tourne DEJA une fois par voix dans les boucles candidates : l ajouter ici ne
    # crée aucune requête de plus (une jointure agrégée dédiée ferait scanner tout
    # speaker_segments en plus, ~25 ms inutiles par appel). Requête indexée par
    # speaker_id (idx_segs_speaker), source de vérité = la bande de temps.
    row = conn.execute("""
        SELECT COUNT(*) AS n_segments,
               COUNT(*) FILTER (WHERE is_solo) AS n_solo_segments,
               COALESCE(SUM(duration_s) FILTER (WHERE is_solo), 0) AS solo_speech_s,
               MAX(duration_s) AS max_segment_s
        FROM speaker_segments
        WHERE speaker_id = ?
    """, [speaker_id]).fetchone()
    return {
        "n_segments": row["n_segments"],
        "n_solo_segments": row["n_solo_segments"],
        "solo_speech_s": round(float(row["solo_speech_s"]), 2),
        "max_segment_s": round(float(row["max_segment_s"]), 1) if row["max_segment_s"] is not None else None,
    }


@router.get("/voice-id/person/{person_id}/candidates")
def voice_id_person_candidates(
    person_id: int,
    limit: int = Query(default=50, le=500),
):
    """Returns candidates for a specific person with full context.

    Mod 3 : aucun filtrage serveur par score dans le chemin d affichage. Toutes les
    voix candidatees sont remontees, triees par score composite decroissant ; ce qui
    est visible est decide UNIQUEMENT par les curseurs de l interface (seuil, purete,
    duree). Un `limit` plafonne la reponse pour rester lisible mais l interface
    signale quand la liste est tronquee, jamais en silence.
    """
    with db.get_db() as conn:
        candidates = conn.execute("""
            SELECT sc.speaker_id, sc.person_id,
                   sc.s_vocal, sc.s_gps, sc.s_cofile, sc.s_transcript, sc.s_opwin, sc.s_composite,
                   sc.file_id, sc.detail, sc.status,
                   f.filename, f.operator, f.shoot_date, f.duration_s,
                   ftr.wall_clock_start,
                   s.speaker_label, s.total_speech_s,
                   s.purity_pct, s.total_solo_s, s.total_overlap_s,
                   s.n_segments, s.max_concurrent_voices
            FROM speaker_candidates sc
            JOIN speakers s ON sc.speaker_id = s.id
            JOIN files f ON sc.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE sc.person_id = ? AND sc.status = 'suggested'
            ORDER BY sc.s_composite DESC
            LIMIT ?
        """, [person_id, limit]).fetchall()

        result = []
        for candidate in candidates:
            cand_dict = dict(candidate)
            speaker_id = cand_dict["speaker_id"]
            file_id = cand_dict["file_id"]

            cofile_persons = conn.execute("""
                SELECT DISTINCT p.id, p.name FROM speakers s
                JOIN persons p ON s.person_id = p.id
                WHERE s.file_id = ? AND s.person_id IS NOT NULL AND s.person_id != ?
                ORDER BY p.name
            """, [file_id, person_id]).fetchall()

            cand_dict["cofile_persons"] = [dict(p) for p in cofile_persons]

            cand_dict.update(_speaker_solo_stats(conn, speaker_id))

            transcript_mentions = conn.execute("""
                SELECT tnm.mention_type, tnm.mention_count, tnm.context_snippet, tnm.confidence
                FROM transcript_name_mentions tnm
                WHERE tnm.file_id = ? AND tnm.person_id = ?
                ORDER BY tnm.mention_count DESC
            """, [file_id, person_id]).fetchall()

            cand_dict["transcript_mentions"] = [dict(tm) for tm in transcript_mentions]

            # Top 3 alternatives : autres personnes dont le centroïde est le plus proche
            # de l'embedding du speaker (utile pour réassignation rapide côté UI V2)
            alternatives = conn.execute("""
                SELECT p2.id AS person_id, p2.name, p2.dossard,
                       ROUND((s.acoustic_embedding <=> p2.voice_centroid)::numeric, 4) AS dist,
                       p2.centroid_n_speakers,
                       p2.centroid_target_reached
                FROM speakers s
                CROSS JOIN persons p2
                WHERE s.id = ?
                  AND p2.id != ?
                  AND p2.voice_centroid IS NOT NULL
                  AND s.acoustic_embedding IS NOT NULL
                ORDER BY s.acoustic_embedding <=> p2.voice_centroid ASC
                LIMIT 3
            """, [speaker_id, person_id]).fetchall()
            cand_dict["alternatives"] = [dict(a) for a in alternatives]

            result.append(cand_dict)

    return {
        "person_id": person_id,
        "candidates": result,
    }


# ============================================================================
# RATTACHEMENTS AUTOMATIQUES EN ATTENTE DE CONFIRMATION
#
# La Phase A du regroupement (`scripts/voice/ingest_diar.py`) rattache une voix
# inconnue au cluster validé dont le centroïde est le plus proche, mais ne lui
# pose JAMAIS d'identité : poser `person_id` sur la seule foi d'une ressemblance
# serait une auto-validation par score, interdite par la règle P0-2. Ces voix
# sont donc correctement regroupées mais restent invisibles des compteurs et de
# la recherche par personne tant qu'un humain ne les a pas confirmées.
#
# Les trois endpoints ci-dessous sont ce chaînon manquant. Sans eux, le
# regroupement produit du travail que personne ne peut valider.
# ============================================================================

@router.get("/voice-id/person/{person_id}/pending-attachments")
def voice_id_person_pending_attachments(
    person_id: int,
    limit: int = Query(default=200, le=1000),
):
    """Voix rattachées automatiquement aux clusters validés de cette personne,
    en attente de confirmation humaine.

    Même forme de réponse que `/voice-id/person/{id}/candidates` (contexte fichier,
    pureté, co-présents, mentions transcript) pour que l'interface puisse réutiliser
    le même rendu de carte. S'y ajoutent `similarity_to_centroid` (à quel point la
    voix ressemble au groupe) et `runner_up_dist` (à quel point le deuxième
    meilleur groupe était proche — un écart faible signale un rattachement ambigu).
    """
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT scm.speaker_id, sc.person_id, sc.id AS cluster_id,
                   scm.similarity_to_centroid, scm.runner_up_dist,
                   s.file_id, s.speaker_label, s.total_speech_s,
                   s.purity_pct, s.total_solo_s, s.total_overlap_s,
                   s.n_segments, s.max_concurrent_voices,
                   f.filename, f.operator, f.shoot_date, f.duration_s,
                   ftr.wall_clock_start
            FROM speaker_cluster_members scm
            JOIN speaker_clusters sc ON sc.id = scm.cluster_id
            JOIN speakers s ON s.id = scm.speaker_id
            JOIN files f ON f.id = s.file_id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE sc.status = 'validated' AND sc.person_id = ?
              AND s.person_id IS NULL
            ORDER BY scm.similarity_to_centroid DESC NULLS LAST
            LIMIT ?
        """, [person_id, limit]).fetchall()

        result = []
        for row in rows:
            item = dict(row)
            file_id = item["file_id"]

            # Un écart faible entre le meilleur et le deuxième meilleur ancrage
            # signale un rattachement ambigu (même convention que errors/person).
            sim = item.get("similarity_to_centroid")
            ru = item.get("runner_up_dist")
            item["ambiguous"] = bool(
                ru is not None and sim is not None and (float(ru) - (1.0 - float(sim))) < 0.05
            )

            item.update(_speaker_solo_stats(conn, item["speaker_id"]))

            item["cofile_persons"] = [dict(p) for p in conn.execute("""
                SELECT DISTINCT p.id, p.name FROM speakers s
                JOIN persons p ON s.person_id = p.id
                WHERE s.file_id = ? AND s.person_id IS NOT NULL AND s.person_id != ?
                ORDER BY p.name
            """, [file_id, person_id]).fetchall()]

            item["transcript_mentions"] = [dict(tm) for tm in conn.execute("""
                SELECT tnm.mention_type, tnm.mention_count, tnm.context_snippet, tnm.confidence
                FROM transcript_name_mentions tnm
                WHERE tnm.file_id = ? AND tnm.person_id = ?
                ORDER BY tnm.mention_count DESC
            """, [file_id, person_id]).fetchall()]

            result.append(item)

        person = conn.execute("SELECT id, name FROM persons WHERE id = ?", [person_id]).fetchone()

    return {
        "person_id": person_id,
        "person_name": person["name"] if person else None,
        "n_pending_attachments": len(result),
        "attachments": result,
    }


@router.post("/voice-id/attachments/confirm")
def voice_id_attachment_confirm(payload: dict = Body(...)):
    """Confirme un rattachement automatique : la voix reçoit l'identité de son cluster.

    C'est la décision humaine qui manquait. On ne prend PAS le `person_id` depuis
    la requête : il est lu sur le cluster, pour qu'un appel malformé ne puisse pas
    attribuer la voix à quelqu'un d'autre par ce chemin (pour ça, il y a
    `errors/reassign`).
    """
    speaker_id = payload.get("speaker_id")
    if not speaker_id:
        raise HTTPException(status_code=400, detail="speaker_id requis")

    with db.get_db() as conn:
        row = conn.execute("""
            SELECT sc.id AS cluster_id, sc.person_id, sc.status, s.person_id AS speaker_person_id
            FROM speaker_cluster_members scm
            JOIN speaker_clusters sc ON sc.id = scm.cluster_id
            JOIN speakers s ON s.id = scm.speaker_id
            WHERE scm.speaker_id = ?
        """, [speaker_id]).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Cette voix n'appartient à aucun groupe")
        if row["speaker_person_id"] is not None:
            raise HTTPException(status_code=400, detail="Cette voix est déjà identifiée")
        if row["status"] != "validated" or row["person_id"] is None:
            raise HTTPException(
                status_code=400,
                detail="Le groupe de cette voix n'est pas un groupe validé au nom d'une personne",
            )

        person_id = row["person_id"]
        _assign_speaker_identity(conn, speaker_id, person_id, source="attachment_confirm")
        conn.execute(
            "UPDATE speakers SET identification_method = 'cluster_attachment_confirmed' WHERE id = ?",
            [speaker_id],
        )
        person = conn.execute("SELECT name FROM persons WHERE id = ?", [person_id]).fetchone()

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "person_id": person_id,
        "person_name": person["name"] if person else None,
    }


@router.post("/voice-id/attachments/reject")
def voice_id_attachment_reject(payload: dict = Body(...)):
    """Rejette un rattachement automatique : la voix est détachée du groupe.

    Elle redevient une voix inconnue sans groupe, réutilisable par les autres
    écrans. Le groupe d'origine garde sa personne et ses autres membres ; ses
    métadonnées sont recalculées.
    """
    speaker_id = payload.get("speaker_id")
    if not speaker_id:
        raise HTTPException(status_code=400, detail="speaker_id requis")

    with db.get_db() as conn:
        row = conn.execute("""
            SELECT sc.id AS cluster_id, sc.status, s.person_id AS speaker_person_id
            FROM speaker_cluster_members scm
            JOIN speaker_clusters sc ON sc.id = scm.cluster_id
            JOIN speakers s ON s.id = scm.speaker_id
            WHERE scm.speaker_id = ?
        """, [speaker_id]).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Cette voix n'appartient à aucun groupe")
        if row["speaker_person_id"] is not None:
            raise HTTPException(
                status_code=400,
                detail="Cette voix est identifiée : passez par la page Erreurs pour la corriger",
            )

        cluster_id = row["cluster_id"]
        conn.execute("DELETE FROM speaker_cluster_members WHERE speaker_id = ?", [speaker_id])
        _recompute_cluster_metadata(conn, cluster_id)

    return {"status": "success", "speaker_id": speaker_id, "detached_from_cluster": cluster_id}


@router.get("/voice-id/unknown-groups")
def voice_id_unknown_groups(
    min_speakers: int = Query(default=2, ge=1, le=20),
    limit: int = Query(default=50, le=200),
):
    """Returns groups of unidentified speakers by file, with context."""
    with db.get_db() as conn:
        groups = conn.execute("""
            SELECT f.id as file_id, f.filename, f.operator, f.shoot_date,
                   ftr.wall_clock_start,
                   COUNT(s.id) as n_unidentified,
                   COALESCE(SUM(s.total_speech_s), 0) as total_speech_s
            FROM files f
            JOIN speakers s ON s.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE s.person_id IS NULL
            GROUP BY f.id, f.filename, f.operator, f.shoot_date, ftr.wall_clock_start
            HAVING COUNT(s.id) >= ?
            ORDER BY total_speech_s DESC
            LIMIT ?
        """, [min_speakers, limit]).fetchall()

        result = []
        for group in groups:
            group_dict = dict(group)
            file_id = group_dict["file_id"]

            speakers = conn.execute("""
                SELECT s.id, s.speaker_label, s.total_speech_s, s.acoustic_embedding IS NOT NULL as has_embedding,
                       (SELECT MAX(sc.s_composite) FROM speaker_candidates sc
                        WHERE sc.speaker_id = s.id AND sc.status = 'suggested') as best_candidate_score,
                       (SELECT COUNT(*) FROM speaker_candidates sc
                        WHERE sc.speaker_id = s.id AND sc.status = 'suggested') as n_candidates
                FROM speakers s
                WHERE s.file_id = ? AND s.person_id IS NULL
                ORDER BY s.total_speech_s DESC
            """, [file_id]).fetchall()

            group_dict["speakers"] = [dict(sp) for sp in speakers]
            result.append(group_dict)

    return {
        "groups": result,
    }


@router.post("/voice-id/validate")
def voice_id_validate(payload: dict = Body(...)):
    """Validate a speaker as a person."""
    speaker_id = payload.get("speaker_id")
    person_id = payload.get("person_id")

    if not speaker_id or not person_id:
        raise HTTPException(status_code=400, detail="Missing speaker_id or person_id")

    with db.get_db() as conn:
        speaker = conn.execute("SELECT id FROM speakers WHERE id = ?", [speaker_id]).fetchone()
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker not found")

        person = conn.execute("SELECT id FROM persons WHERE id = ?", [person_id]).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Person not found")

        # Gestion des speaker_candidates (spécifique à cet endpoint)
        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'validated', computed_at = NOW()
            WHERE speaker_id = ? AND person_id = ?
        """, [speaker_id, person_id])

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND person_id != ? AND status = 'suggested'
        """, [speaker_id, person_id])

        _assign_speaker_identity(conn, speaker_id, person_id, source="voice_id_validate")
        conn.execute(
            "UPDATE speakers SET identification_method = 'voice_id_composite' WHERE id = ?", [speaker_id]
        )

        remaining = conn.execute("""
            SELECT COUNT(*) as c FROM speaker_candidates
            WHERE person_id = ? AND status = 'suggested'
        """, [person_id]).fetchone()["c"]

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "person_id": person_id,
        "remaining_candidates": remaining,
    }


@router.post("/voice-id/mark-as-noise")
def voice_id_mark_as_noise(payload: dict = Body(...)):
    """Mark a speaker as noise (non-human voice — music, silence, crowd noise, etc).
    Sets speakers.is_noise = TRUE, nullifies person_id, rejects all pending candidates.
    """
    speaker_id = payload.get("speaker_id")
    if not speaker_id:
        raise HTTPException(status_code=400, detail="Missing speaker_id")

    with db.get_db() as conn:
        cursor = conn.execute("""
            UPDATE speakers
            SET is_noise = TRUE, person_id = NULL, updated_at = NOW()
            WHERE id = ?
        """, [speaker_id])
        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail=f"Speaker {speaker_id} not found")

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND status = 'suggested'
        """, [speaker_id])

    return {"status": "success", "speaker_id": speaker_id, "is_noise": True}


@router.post("/voice-id/reject")
def voice_id_reject(payload: dict = Body(...)):
    """Reject a speaker-person candidate."""
    speaker_id = payload.get("speaker_id")
    person_id = payload.get("person_id")

    if not speaker_id or not person_id:
        raise HTTPException(status_code=400, detail="Missing speaker_id or person_id")

    with db.get_db() as conn:
        cursor = conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND person_id = ?
        """, [speaker_id, person_id])

        if cursor.rowcount == 0:
            raise HTTPException(status_code=404, detail="Candidate not found")

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "person_id": person_id,
    }


@router.get("/voice-id/file/{file_id}/speakers")
def voice_id_file_speakers(file_id: int):
    """Get all speakers in a file with their identification status and candidates."""
    with db.get_db() as conn:
        file_row = conn.execute("SELECT id, filename FROM files WHERE id = ?", [file_id]).fetchone()
        if not file_row:
            raise HTTPException(status_code=404, detail="File not found")

        speakers = conn.execute("""
            SELECT s.id, s.speaker_label, s.total_speech_s, s.person_id,
                   p.name as person_name,
                   (SELECT COUNT(*) FROM speaker_candidates sc
                    WHERE sc.speaker_id = s.id AND sc.status = 'suggested') as n_candidates,
                   (SELECT MAX(sc.s_composite) FROM speaker_candidates sc
                    WHERE sc.speaker_id = s.id AND sc.status = 'suggested') as best_score
            FROM speakers s
            LEFT JOIN persons p ON s.person_id = p.id
            WHERE s.file_id = ?
            ORDER BY s.total_speech_s DESC
        """, [file_id]).fetchall()

        result = []
        for speaker in speakers:
            speaker_dict = dict(speaker)
            speaker_id = speaker_dict["id"]

            if speaker_dict["n_candidates"] and speaker_dict["n_candidates"] > 0:
                top_candidates = conn.execute("""
                    SELECT sc.speaker_id, sc.person_id, p.name,
                           sc.s_vocal, sc.s_gps, sc.s_cofile, sc.s_transcript, sc.s_opwin, sc.s_composite
                    FROM speaker_candidates sc
                    JOIN persons p ON sc.person_id = p.id
                    WHERE sc.speaker_id = ? AND sc.status = 'suggested'
                    ORDER BY sc.s_composite DESC
                    LIMIT 5
                """, [speaker_id]).fetchall()

                speaker_dict["top_candidates"] = [dict(c) for c in top_candidates]
            else:
                speaker_dict["top_candidates"] = []

            result.append(speaker_dict)

    return {
        "file_id": file_id,
        "filename": file_row["filename"],
        "speakers": result,
    }


@router.get("/voice-id/person/{person_id}/summary")
def voice_id_person_summary(person_id: int):
    """Get comprehensive summary for a person's voice identification status."""
    with db.get_db() as conn:
        person = conn.execute("""
            SELECT id, name, dossard, race_category, voice_centroid
            FROM persons WHERE id = ?
        """, [person_id]).fetchone()

        if not person:
            raise HTTPException(status_code=404, detail="Person not found")

        person_dict = dict(person)

        validated = conn.execute("""
            SELECT s.id, s.speaker_label, s.total_speech_s,
                   f.filename, f.operator, f.shoot_date,
                   ftr.wall_clock_start
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE s.person_id = ?
            ORDER BY f.shoot_date, ftr.wall_clock_start
        """, [person_id]).fetchall()

        person_dict["validated_speakers"] = [dict(v) for v in validated]

        candidates = conn.execute("""
            SELECT COUNT(*) as count,
                   MAX(s_composite) as best_score,
                   AVG(s_composite) as avg_score
            FROM speaker_candidates
            WHERE person_id = ? AND status = 'suggested'
        """, [person_id]).fetchone()

        person_dict["pending_candidates"] = dict(candidates) if candidates else {
            "count": 0,
            "best_score": None,
            "avg_score": None,
        }

        signals = conn.execute("""
            SELECT
                COUNT(*) as total,
                AVG(s_vocal) as avg_vocal,
                AVG(s_gps) as avg_gps,
                AVG(s_cofile) as avg_cofile,
                AVG(s_transcript) as avg_transcript,
                AVG(s_opwin) as avg_opwin
            FROM speaker_candidates
            WHERE person_id = ? AND status = 'suggested'
        """, [person_id]).fetchone()

        person_dict["signal_breakdown"] = dict(signals) if signals else {
            "total": 0,
            "avg_vocal": None,
            "avg_gps": None,
            "avg_cofile": None,
            "avg_transcript": None,
            "avg_opwin": None,
        }

    return person_dict


@router.get("/voice-id/person/{person_id}/candidate-clusters")
def voice_id_person_candidate_clusters(
    person_id: int,
    min_score: float = Query(default=0.0, ge=0.0, le=1.0,
                             description="Seuil minimal de similarité du centroïde (0 = tous)"),
):
    """Clusters de statut 'pending' candidats pour une personne.

    ⚠️ SANS APPELANT depuis la suppression de la page « Identification » (2026-08-08) :
    c'était son unique consommateur. Conservé volontairement — il reste la seule vue
    « clusters candidats d'une personne » et resservira si un écran de validation par
    groupe est reconstruit. À supprimer sur décision explicite, pas par inadvertance.

    Défaut connu si on le remet en service : la requête ne vérifie pas qu'un cluster
    possède au moins un membre. Douze clusters `pending` vides avaient ainsi été
    proposés comme candidats (dont un en tête de liste, avec « 0 voix »). Ils ont été
    supprimés par la migration 006, mais la garde manque toujours côté code —
    ajouter un `AND EXISTS (SELECT 1 FROM speaker_cluster_members ...)` avant toute
    réutilisation.


    C'est l'inverse de `cluster_suggestions` : celui-ci score des personnes pour un
    cluster donné ; ici on score les clusters `pending` par rapport à la référence
    vocale de la personne (`persons.voice_centroid`), et on les trie par similarité
    décroissante. Les signaux GPS / co-fichier / transcript déjà calculés dans
    `speaker_candidates` pour les membres du cluster sont agrégés par MAX : un cluster
    est d'autant plus candidat que son meilleur membre présente un signal fort (choix
    raisonnable — le maximum est le signal le plus discriminant, là où une moyenne
    diluerait un match ponctuel fort).
    """
    with db.get_db() as conn:
        person = conn.execute(
            "SELECT id, name, voice_centroid FROM persons WHERE id = ?", [person_id]
        ).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne non trouvée")

        vc = person["voice_centroid"]
        if vc is None:
            return {
                "person_id": person_id,
                "person_name": person["name"],
                "scored_by": "voice_centroid",
                "reason": "person_sans_centroide_de_reference",
                "candidate_clusters": [],
            }
        if isinstance(vc, str):
            vc = [float(x) for x in vc.strip("[]").split(",")]

        clusters = conn.execute("""
            SELECT id, centroid, n_speakers, total_speech_s, best_match_score, group_id
            FROM speaker_clusters
            WHERE status = 'pending' AND centroid IS NOT NULL
            ORDER BY best_match_score DESC NULLS LAST
        """).fetchall()

        results = []
        for c in clusters:
            emb = c["centroid"]
            if isinstance(emb, str):
                emb = [float(x) for x in emb.strip("[]").split(",")]
            sim = _cosine_sim(vc, emb)
            if sim < min_score:
                continue

            signals = conn.execute("""
                SELECT MAX(sc.s_gps) AS s_gps,
                       MAX(sc.s_cofile) AS s_cofile,
                       MAX(sc.s_transcript) AS s_transcript,
                       MAX(sc.s_composite) AS s_composite
                FROM speaker_cluster_members scm
                JOIN speaker_candidates sc
                  ON sc.speaker_id = scm.speaker_id AND sc.person_id = ?
                WHERE scm.cluster_id = ?
            """, [person_id, c["id"]]).fetchone()

            s = {}
            for sig in ("s_gps", "s_cofile", "s_transcript", "s_composite"):
                val = signals[sig] if signals else None
                s[sig] = round(float(val), 4) if val is not None else None

            results.append({
                "cluster_id": c["id"],
                "similarity": round(sim, 4),
                "n_speakers": c["n_speakers"],
                "total_speech_s": c["total_speech_s"],
                "best_match_score": c["best_match_score"],
                "group_id": c["group_id"],
                "signals": s,
            })

    results.sort(key=lambda x: x["similarity"], reverse=True)
    return {
        "person_id": person_id,
        "person_name": person["name"],
        "scored_by": "voice_centroid",
        "n_candidate_clusters": len(results),
        "candidate_clusters": results,
    }


@router.get("/voice-id/speaker/{speaker_id}/audio-info")
def voice_id_speaker_audio_info(speaker_id: int):
    """Audio file information for a speaker (for frontend player)."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT s.id as speaker_id, s.file_id, f.filename, f.extract_path,
                   s.speaker_label, s.total_speech_s
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            WHERE s.id = ?
        """, [speaker_id]).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")

        r = dict(row)
        if not r.get("extract_path"):
            raise HTTPException(status_code=404, detail="Audio non disponible")

        return r


@router.get("/voice-id/speaker/{speaker_id}/audio")
def voice_id_speaker_audio(speaker_id: int):
    """Stream the FLAC audio file for a speaker."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT f.extract_path
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            WHERE s.id = ?
        """, [speaker_id]).fetchone()

        if not row:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")

        extract_path = row["extract_path"]
        if not extract_path:
            raise HTTPException(status_code=404, detail="Audio non disponible")

    # Build full path — outside the db context manager (don't hold connection during streaming)
    file_path = Path(f"/lrt/{extract_path}")
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="Fichier audio introuvable sur le disque")

    return FileResponse(
        path=str(file_path),
        media_type="audio/flac",
        filename=f"speaker_{speaker_id}.flac"
    )


@router.get("/voice-id/speaker/{speaker_id}/segments")
def voice_id_speaker_segments(speaker_id: int):
    """Minutage des prises de parole d'un speaker, pour la bande de temps du lecteur.

    Retourne, lecture seule :
      - leur fichier et sa durée totale (largeur de la bande) ;
      - les segments du locuteur visé (start_s, end_s, is_solo, n_concurrent_voices,
        overlap_seconds) et, pour un segment en chevauchement, la liste des voix
        concurrentes avec leur nom de personne quand elle est déjà identifiée
        (concurrent_speakers) — permet de savoir AVEC QUI la voix se superpose ;
      - en fond, les segments des autres locuteurs du même fichier (avec leur
        speaker_label) pour que l'auditeur voie qui parle en même temps ;
      - des indicateurs de parole isolée (has_solo_segment, solo_speech_s,
        total_speech_s) calculés depuis `speaker_segments`, pour l'avertissement
        « cette voix ne parle jamais seule ».

    Liste de la table `speaker_segments` (méthode et données déjà vérifiées hors lot).
    """
    with db.get_db() as conn:
        speaker = conn.execute("""
            SELECT s.file_id, s.speaker_label
            FROM speakers s
            WHERE s.id = ?
        """, [speaker_id]).fetchone()

        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")

        file_id = speaker["file_id"]
        file_row = conn.execute(
            "SELECT duration_s FROM files WHERE id = ?", [file_id]
        ).fetchone()
        file_duration_s = file_row["duration_s"] if file_row else None

        target_rows = conn.execute("""
            SELECT start_s, end_s, is_solo, n_concurrent_voices, overlap_seconds,
                   concurrent_labels_json
            FROM speaker_segments
            WHERE speaker_id = ?
            ORDER BY start_s
        """, [speaker_id]).fetchall()

        context_segments = conn.execute("""
            SELECT speaker_label, start_s, end_s
            FROM speaker_segments
            WHERE file_id = ? AND speaker_id != ?
            ORDER BY start_s
        """, [file_id, speaker_id]).fetchall()

        # Mapping speaker_label -> nom de personne pour les voix du même fichier :
        # chaque label concurrent est celui d'une voix de ce fichier, identifiée ou non.
        label_to_name = {}
        for row in conn.execute("""
            SELECT s.speaker_label, p.name
            FROM speakers s
            JOIN files f ON f.id = s.file_id
            LEFT JOIN persons p ON p.id = s.person_id
            WHERE s.file_id = ? AND s.speaker_label IS NOT NULL
        """, [file_id]).fetchall():
            label_to_name.setdefault(row["speaker_label"], row["name"])

        # Indicateurs de parole isolée depuis speaker_segments (source de vérité de la
        # bande, pas speakers.total_solo_s dont le calcul diffère).
        solo = conn.execute("""
            SELECT COUNT(*) FILTER (WHERE is_solo) AS n_solo,
                   COALESCE(SUM(duration_s) FILTER (WHERE is_solo), 0) AS solo_s,
                   COALESCE(SUM(duration_s), 0) AS total_s
            FROM speaker_segments
            WHERE speaker_id = ?
        """, [speaker_id]).fetchone()

    target_segments = []
    for row in target_rows:
        seg = dict(row)
        labels = seg.pop("concurrent_labels_json", None) or []
        seg["concurrent_speakers"] = [
            {
                "speaker_label": lab,
                "person_name": label_to_name.get(lab),
            }
            for lab in labels
        ]
        target_segments.append(seg)

    return {
        "speaker_id": speaker_id,
        "file_id": file_id,
        "file_duration_s": file_duration_s,
        "speaker_label": speaker["speaker_label"],
        "has_segments": bool(target_segments),
        "has_solo_segment": bool(solo and solo["n_solo"] > 0),
        "solo_speech_s": round(float(solo["solo_s"]), 2) if solo else 0.0,
        "total_speech_s": round(float(solo["total_s"]), 2) if solo else 0.0,
        "target_segments": target_segments,
        "context_segments": [dict(s) for s in context_segments],
    }


@router.post("/voice-id/validate-and-refresh")
def voice_id_validate_and_refresh(payload: dict = Body(...)):
    """Validate a speaker-person match AND return the refreshed candidate list in one call."""
    speaker_id = payload.get("speaker_id")
    person_id = payload.get("person_id")
    # Aucun filtrage serveur par score dans le chemin d affichage (Mod 3) : le seuil
    # composite ne decide jamais de ce qui est visible, seuls les curseurs de
    # l interface le font. L ancien defaut 0.45 ecartait les candidats sous ce seuil
    # meme quand l interface demandait explicitement min_score=0.
    min_score = payload.get("min_score", 0)

    if not speaker_id or not person_id:
        raise HTTPException(status_code=400, detail="speaker_id et person_id requis")

    with db.get_db() as conn:
        speaker = conn.execute("SELECT id FROM speakers WHERE id = ?", [speaker_id]).fetchone()
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")
        person = conn.execute("SELECT id FROM persons WHERE id = ?", [person_id]).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne non trouvée")

        # Gestion des speaker_candidates (spécifique à cet endpoint)
        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'validated', computed_at = NOW()
            WHERE speaker_id = ? AND person_id = ?
        """, [speaker_id, person_id])

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND person_id != ? AND status = 'suggested'
        """, [speaker_id, person_id])

        outcome = _assign_speaker_identity(conn, speaker_id, person_id, source="voice_id_validate_and_refresh")
        conn.execute(
            "UPDATE speakers SET identification_method = 'voice_id_composite' WHERE id = ?", [speaker_id]
        )

        # Fetch refreshed candidates for this person (full format matching /person/{id}/candidates)
        candidates = conn.execute("""
            SELECT sc.speaker_id, sc.person_id,
                   sc.s_vocal, sc.s_gps, sc.s_cofile, sc.s_transcript, sc.s_opwin, sc.s_composite,
                   sc.file_id, sc.detail, sc.status,
                   f.filename, f.operator, f.shoot_date, f.duration_s,
                   ftr.wall_clock_start,
                   s.speaker_label, s.total_speech_s,
                   s.purity_pct, s.total_solo_s, s.total_overlap_s,
                   s.n_segments, s.max_concurrent_voices
            FROM speaker_candidates sc
            JOIN speakers s ON sc.speaker_id = s.id
            JOIN files f ON sc.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE sc.person_id = ? AND sc.status = 'suggested'
              AND sc.s_composite >= ?
            ORDER BY sc.s_composite DESC
            LIMIT 50
        """, [person_id, min_score]).fetchall()

        result = []
        for candidate in candidates:
            cand_dict = dict(candidate)
            spk_id = cand_dict["speaker_id"]
            fid = cand_dict["file_id"]

            cofile_persons = conn.execute("""
                SELECT DISTINCT p.id, p.name FROM speakers s
                JOIN persons p ON s.person_id = p.id
                WHERE s.file_id = ? AND s.person_id IS NOT NULL AND s.person_id != ?
                ORDER BY p.name
            """, [fid, person_id]).fetchall()
            cand_dict["cofile_persons"] = [dict(p) for p in cofile_persons]

            transcript_mentions = conn.execute("""
                SELECT tnm.mention_type, tnm.mention_count, tnm.context_snippet, tnm.confidence
                FROM transcript_name_mentions tnm
                WHERE tnm.file_id = ? AND tnm.person_id = ?
                ORDER BY tnm.mention_count DESC
            """, [fid, person_id]).fetchall()
            cand_dict["transcript_mentions"] = [dict(tm) for tm in transcript_mentions]

            alternatives = conn.execute("""
                SELECT p2.id AS person_id, p2.name, p2.dossard,
                       ROUND((s.acoustic_embedding <=> p2.voice_centroid)::numeric, 4) AS dist,
                       p2.centroid_n_speakers,
                       p2.centroid_target_reached
                FROM speakers s
                CROSS JOIN persons p2
                WHERE s.id = ?
                  AND p2.id != ?
                  AND p2.voice_centroid IS NOT NULL
                  AND s.acoustic_embedding IS NOT NULL
                ORDER BY s.acoustic_embedding <=> p2.voice_centroid ASC
                LIMIT 3
            """, [spk_id, person_id]).fetchall()
            cand_dict["alternatives"] = [dict(a) for a in alternatives]

            result.append(cand_dict)

        remaining = conn.execute("""
            SELECT COUNT(*) as c FROM speaker_candidates
            WHERE person_id = ? AND status = 'suggested'
        """, [person_id]).fetchone()["c"]

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "person_id": person_id,
        "remaining_candidates": remaining,
        "candidates": result,
        # Permet à l'interface d'annoncer l'ampleur réelle du geste : valider une
        # voix valide tout son groupe, ce qui peut identifier plusieurs dizaines
        # de voix d'un coup.
        "assignment": outcome,
    }


@router.get("/voice-id/person/{person_id}/timeline")
def voice_id_person_timeline(person_id: int):
    """Chronological timeline of all validated speakers for a person."""
    with db.get_db() as conn:
        person = conn.execute("SELECT id, name FROM persons WHERE id = ?", [person_id]).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne non trouvée")

        rows = conn.execute("""
            SELECT s.id as speaker_id, s.speaker_label, s.total_speech_s,
                   f.id as file_id, f.filename, f.operator, f.camera, f.shoot_date,
                   ftr.wall_clock_start, ftr.wall_clock_end
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE s.person_id = ?
            ORDER BY ftr.wall_clock_start ASC NULLS LAST, f.shoot_date ASC
        """, [person_id]).fetchall()

        total_speech_s = sum(r["total_speech_s"] or 0.0 for r in rows)

    return {
        "person_id": person["id"],
        "person_name": person["name"],
        "total_validated_speech_s": round(total_speech_s, 2),
        "n_files": len(rows),
        "timeline": [dict(r) for r in rows],
    }


@router.get("/voice-id/stats/signals")
def voice_id_stats_signals():
    """Signal quality statistics across all suggested candidates (for threshold calibration)."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*) as total,
                AVG(s_vocal) as avg_vocal, MIN(s_vocal) as min_vocal, MAX(s_vocal) as max_vocal,
                COUNT(CASE WHEN s_vocal IS NOT NULL THEN 1 END) as nn_vocal,
                COUNT(CASE WHEN s_vocal > 0.5 THEN 1 END) as above_vocal,

                AVG(s_gps) as avg_gps, MIN(s_gps) as min_gps, MAX(s_gps) as max_gps,
                COUNT(CASE WHEN s_gps IS NOT NULL THEN 1 END) as nn_gps,
                COUNT(CASE WHEN s_gps > 0.5 THEN 1 END) as above_gps,

                AVG(s_cofile) as avg_cofile, MIN(s_cofile) as min_cofile, MAX(s_cofile) as max_cofile,
                COUNT(CASE WHEN s_cofile IS NOT NULL THEN 1 END) as nn_cofile,
                COUNT(CASE WHEN s_cofile > 0.5 THEN 1 END) as above_cofile,

                AVG(s_transcript) as avg_transcript, MIN(s_transcript) as min_transcript, MAX(s_transcript) as max_transcript,
                COUNT(CASE WHEN s_transcript IS NOT NULL THEN 1 END) as nn_transcript,
                COUNT(CASE WHEN s_transcript > 0.5 THEN 1 END) as above_transcript,

                AVG(s_opwin) as avg_opwin, MIN(s_opwin) as min_opwin, MAX(s_opwin) as max_opwin,
                COUNT(CASE WHEN s_opwin IS NOT NULL THEN 1 END) as nn_opwin,
                COUNT(CASE WHEN s_opwin > 0.5 THEN 1 END) as above_opwin,

                AVG(s_composite) as avg_composite, MIN(s_composite) as min_composite, MAX(s_composite) as max_composite,
                COUNT(CASE WHEN s_composite IS NOT NULL THEN 1 END) as nn_composite,
                COUNT(CASE WHEN s_composite > 0.5 THEN 1 END) as above_composite
            FROM speaker_candidates
            WHERE status = 'suggested'
        """).fetchone()

        r = dict(row)
        signals = {}
        for sig in ["vocal", "gps", "cofile", "transcript", "opwin", "composite"]:
            signals[f"s_{sig}"] = {
                "avg": round(float(r[f"avg_{sig}"] or 0), 4),
                "min": round(float(r[f"min_{sig}"] or 0), 4),
                "max": round(float(r[f"max_{sig}"] or 0), 4),
                "count_non_null": r[f"nn_{sig}"],
                "count_above_05": r[f"above_{sig}"],
            }

    return {
        "total_candidates": r["total"],
        "signals": signals,
    }


@router.get("/voice-id/speaker/{speaker_id}/candidates")
def voice_id_speaker_candidates(
    speaker_id: int,
    seuil: int = Query(default=0, ge=0, le=100, description="Pourcentage de ressemblance vocale : ne remonte que les candidats au-dessus du seuil (0 = tous)"),
):
    """Get top person candidates for an unknown speaker, plus purity info and
    nearest persons fallback (used by V2 file-mode when no formal candidate exists).

    Le param `seuil` (pourcentage de ressemblance vocale) filtre les candidats
    formels proposes en mode fichier, de facon coherente avec le curseur Seuil
    du mode personne.
    """
    with db.get_db() as conn:
        speaker = conn.execute("""
            SELECT s.id, s.speaker_label, s.total_speech_s,
                   s.file_id, f.filename, f.operator, f.shoot_date,
                   ftr.wall_clock_start,
                   s.purity_pct, s.total_solo_s, s.total_overlap_s,
                   s.n_segments, s.max_concurrent_voices,
                   (s.acoustic_embedding IS NOT NULL) AS has_embedding
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE s.id = ?
        """, [speaker_id]).fetchone()

        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")

        candidates = conn.execute("""
            SELECT sc.person_id, p.name as person_name, p.dossard,
                   sc.s_vocal, sc.s_gps, sc.s_cofile, sc.s_transcript,
                   sc.s_opwin, sc.s_composite, sc.detail, sc.status
            FROM speaker_candidates sc
            JOIN persons p ON sc.person_id = p.id
            WHERE sc.speaker_id = ? AND sc.status = 'suggested'
              AND sc.s_vocal >= ?
            ORDER BY sc.s_composite DESC
            LIMIT 10
        """, [speaker_id, seuil / 100.0]).fetchall()

        # Top 10 personnes les plus proches par centroïde (fallback pour mode fichier V2
        # quand un speaker orphelin n'a aucun candidat formel dans speaker_candidates).
        candidate_person_ids = [c["person_id"] for c in candidates]
        exclude_clause = ""
        exclude_params = []
        if candidate_person_ids:
            placeholders = ",".join(["?"] * len(candidate_person_ids))
            exclude_clause = f" AND p2.id NOT IN ({placeholders})"
            exclude_params = candidate_person_ids

        nearest = conn.execute(f"""
            SELECT p2.id AS person_id, p2.name, p2.dossard,
                   ROUND((s.acoustic_embedding <=> p2.voice_centroid)::numeric, 4) AS dist,
                   p2.centroid_n_speakers,
                   p2.centroid_target_reached
            FROM speakers s
            CROSS JOIN persons p2
            WHERE s.id = ?
              AND p2.voice_centroid IS NOT NULL
              AND s.acoustic_embedding IS NOT NULL
              {exclude_clause}
            ORDER BY s.acoustic_embedding <=> p2.voice_centroid ASC
            LIMIT 10
        """, [speaker_id] + exclude_params).fetchall()

        # Doit rester DANS le bloc get_db : hors du with, la connexion est fermee
        # et l appel levait InterfaceError (mode fichier casse, HTTP 500).
        solo_stats = _speaker_solo_stats(conn, speaker_id)

    s = dict(speaker)
    return {
        "speaker_id": s["id"],
        "speaker_label": s["speaker_label"],
        "total_speech_s": s["total_speech_s"],
        "max_segment_s": solo_stats["max_segment_s"],
        "file_id": s["file_id"],
        "filename": s["filename"],
        "operator": s["operator"],
        "shoot_date": s["shoot_date"],
        "wall_clock_start": s["wall_clock_start"],
        "purity_pct": s["purity_pct"],
        "total_solo_s": s["total_solo_s"],
        "total_overlap_s": s["total_overlap_s"],
        "n_segments": s["n_segments"],
        "max_concurrent_voices": s["max_concurrent_voices"],
        "has_embedding": s["has_embedding"],
        "seg_solo_n": solo_stats["n_solo_segments"],
        "seg_solo_speech_s": solo_stats["solo_speech_s"],
        "candidates": [dict(c) for c in candidates],
        "nearest_persons": [dict(n) for n in nearest],
    }


@router.get("/voice-id/file/{file_id}/context")
def voice_id_file_context(file_id: int):
    """Full context for a file: all speakers + transcript mentions."""
    with db.get_db() as conn:
        file_info = conn.execute("""
            SELECT f.id, f.filename, f.operator, f.shoot_date,
                   f.duration_s, ftr.wall_clock_start, ftr.wall_clock_end
            FROM files f
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE f.id = ?
        """, [file_id]).fetchone()

        if not file_info:
            raise HTTPException(status_code=404, detail="Fichier non trouvé")

        speakers = conn.execute("""
            SELECT s.id, s.speaker_label, s.total_speech_s,
                   s.person_id, p.name as person_name
            FROM speakers s
            LEFT JOIN persons p ON s.person_id = p.id
            WHERE s.file_id = ?
            ORDER BY s.total_speech_s DESC
        """, [file_id]).fetchall()

        result_speakers = []
        for sp in speakers:
            sp_dict = dict(sp)
            top_candidates = []

            if sp_dict["person_id"] is None:
                cands = conn.execute("""
                    SELECT sc.person_id, p.name as person_name, sc.s_composite
                    FROM speaker_candidates sc
                    JOIN persons p ON sc.person_id = p.id
                    WHERE sc.speaker_id = ? AND sc.status = 'suggested'
                    ORDER BY sc.s_composite DESC
                    LIMIT 3
                """, [sp_dict["id"]]).fetchall()
                top_candidates = [dict(c) for c in cands]

            sp_dict["status"] = "identified" if sp_dict["person_id"] else "unidentified"
            sp_dict["top_candidates"] = top_candidates
            result_speakers.append(sp_dict)

        mentions = conn.execute("""
            SELECT p.name as person_name, tnm.person_id,
                   tnm.mention_type, tnm.mention_count, tnm.context_snippet, tnm.confidence
            FROM transcript_name_mentions tnm
            JOIN persons p ON tnm.person_id = p.id
            WHERE tnm.file_id = ?
            ORDER BY tnm.mention_count DESC
        """, [file_id]).fetchall()

    fi = dict(file_info)
    return {
        "file_id": fi["id"],
        "filename": fi["filename"],
        "operator": fi["operator"],
        "shoot_date": fi["shoot_date"],
        "wall_clock_start": fi["wall_clock_start"],
        "wall_clock_end": fi["wall_clock_end"],
        "duration_s": fi["duration_s"],
        "speakers": result_speakers,
        "transcript_mentions": [dict(m) for m in mentions],
    }


@router.post("/voice-id/assign-speaker")
def voice_id_assign_speaker(payload: dict = Body(...)):
    """Assign an unknown speaker to an existing person (from unknowns tab)."""
    speaker_id = payload.get("speaker_id")
    person_id = payload.get("person_id")

    if not speaker_id or not person_id:
        raise HTTPException(status_code=400, detail="speaker_id et person_id requis")

    with db.get_db() as conn:
        speaker = conn.execute("SELECT id, person_id FROM speakers WHERE id = ?", [speaker_id]).fetchone()
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")
        if speaker["person_id"] is not None:
            raise HTTPException(status_code=400, detail="Speaker déjà identifié")

        person = conn.execute("SELECT id, name FROM persons WHERE id = ?", [person_id]).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne non trouvée")

        # Gestion des speaker_candidates (spécifique à cet endpoint)
        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'validated', computed_at = NOW()
            WHERE speaker_id = ? AND person_id = ?
        """, [speaker_id, person_id])

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND person_id != ? AND status = 'suggested'
        """, [speaker_id, person_id])

        outcome = _assign_speaker_identity(conn, speaker_id, person_id, source="voice_id_assign_speaker")
        conn.execute(
            "UPDATE speakers SET identification_method = 'voice_id_composite' WHERE id = ?", [speaker_id]
        )

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "person_id": person_id,
        "person_name": person["name"],
        "assignment": outcome,
    }


@router.post("/voice-id/create-person")
def voice_id_create_person(payload: dict = Body(...)):
    """Create a new person and assign a speaker to them."""
    name = (payload.get("name") or "").strip()
    speaker_id = payload.get("speaker_id")
    dossard = payload.get("dossard")
    race_category = payload.get("race_category")

    if not name or not speaker_id:
        raise HTTPException(status_code=400, detail="name et speaker_id requis")

    with db.get_db() as conn:
        speaker = conn.execute("""
            SELECT id, person_id, acoustic_embedding FROM speakers WHERE id = ?
        """, [speaker_id]).fetchone()

        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouvé")
        if speaker["person_id"] is not None:
            raise HTTPException(status_code=400, detail="Speaker déjà identifié")

        existing = conn.execute("""
            SELECT id FROM persons WHERE LOWER(name) = LOWER(?)
        """, [name]).fetchone()
        if existing:
            raise HTTPException(status_code=409, detail=f"La personne '{name}' existe déjà (id={existing['id']})")

        embedding = speaker["acoustic_embedding"]
        new_person = conn.execute("""
            INSERT INTO persons (name, dossard, race_category, voice_centroid)
            VALUES (?, ?, ?, ?)
            RETURNING id
        """, [name, dossard, race_category, embedding]).fetchone()

        person_id = new_person["id"]

        # Passe par la porte commune : avant, cet endpoint posait `person_id`
        # directement sans toucher au cluster ni à `human_confirmed_at` — la voix
        # devenait identifiée alors que son cluster restait 'pending' sans personne,
        # exactement la désynchronisation que le lot 2 a éliminée partout ailleurs.
        outcome = _assign_speaker_identity(conn, speaker_id, person_id, source="voice_id_create_person")
        conn.execute("""
            UPDATE speakers
            SET identification_method = 'voice_id_new_person', updated_at = NOW()
            WHERE id = ?
        """, [speaker_id])

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND status = 'suggested'
        """, [speaker_id])

    return {
        "status": "success",
        "person_id": person_id,
        "person_name": name,
        "speaker_id": speaker_id,
        "assignment": outcome,
    }


@router.post("/voice-id/recompute")
def voice_id_recompute(payload: dict = Body(...)):
    """Trigger recompute of speaker candidates (snowball effect after validations).
    Runs compute_candidates.py inside the Docker container.
    """
    try:
        result = subprocess.run(
            ["python", "/scripts/voice/compute_candidates.py"],
            capture_output=True, text=True, timeout=300
        )
        return {
            "status": "success" if result.returncode == 0 else "error",
            "returncode": result.returncode,
            "stdout_tail": result.stdout[-500:] if result.stdout else "",
            "stderr_tail": result.stderr[-500:] if result.stderr else "",
        }
    except subprocess.TimeoutExpired:
        raise HTTPException(status_code=504, detail="Recompute timeout (>5min)")
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/voice-id/export/identifications")
def voice_id_export_identifications():
    """Export all voice identifications as JSON for montage workflow."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT s.id as speaker_id, s.speaker_label, s.total_speech_s,
                   s.identification_method,
                   p.id as person_id, p.name as person_name, p.dossard, p.race_category,
                   f.id as file_id, f.filename, f.operator, f.camera, f.shoot_date,
                   f.rel_path, f.duration_s,
                   ftr.wall_clock_start, ftr.wall_clock_end
            FROM speakers s
            JOIN persons p ON s.person_id = p.id
            JOIN files f ON s.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE s.person_id IS NOT NULL
            ORDER BY p.name, ftr.wall_clock_start ASC NULLS LAST
        """).fetchall()

    persons = {}
    for r in rows:
        d = dict(r)
        pid = d["person_id"]
        if pid not in persons:
            persons[pid] = {
                "person_id": pid,
                "name": d["person_name"],
                "dossard": d["dossard"],
                "race_category": d["race_category"],
                "total_speech_s": 0,
                "n_files": 0,
                "appearances": [],
            }
        persons[pid]["total_speech_s"] += d["total_speech_s"] or 0
        persons[pid]["n_files"] += 1
        persons[pid]["appearances"].append({
            "file_id": d["file_id"],
            "filename": d["filename"],
            "rel_path": d["rel_path"],
            "operator": d["operator"],
            "camera": d["camera"],
            "shoot_date": d["shoot_date"],
            "wall_clock_start": d["wall_clock_start"],
            "wall_clock_end": d["wall_clock_end"],
            "speaker_label": d["speaker_label"],
            "total_speech_s": d["total_speech_s"],
            "identification_method": d["identification_method"],
        })

    return {
        "total_persons": len(persons),
        "total_identifications": len(rows),
        "persons": sorted(persons.values(), key=lambda p: p["total_speech_s"], reverse=True),
    }


@router.get("/voice-id/dashboard")
def voice_id_dashboard():
    """Comprehensive dashboard data for voice identification progress."""
    with db.get_db() as conn:
        stats = conn.execute("""
            SELECT
                (SELECT COUNT(DISTINCT person_id) FROM speakers WHERE person_id IS NOT NULL) as identified_persons,
                (SELECT COUNT(*) FROM speakers WHERE person_id IS NOT NULL) as identified_speakers,
                (SELECT COUNT(*) FROM speakers WHERE person_id IS NULL) as unidentified_speakers,
                (SELECT COUNT(*) FROM speaker_candidates WHERE status = 'suggested') as pending_candidates,
                (SELECT COUNT(*) FROM speaker_candidates WHERE status = 'validated') as validated_candidates,
                (SELECT COUNT(*) FROM speaker_candidates WHERE status = 'rejected') as rejected_candidates,
                (SELECT COUNT(*) FROM persons) as total_persons,
                (SELECT COALESCE(SUM(total_speech_s), 0) FROM speakers WHERE person_id IS NOT NULL) as identified_speech_s,
                (SELECT COALESCE(SUM(total_speech_s), 0) FROM speakers WHERE person_id IS NULL) as unidentified_speech_s
        """).fetchone()

        top_persons = conn.execute("""
            SELECT p.id, p.name, p.dossard,
                   COUNT(s.id) as n_speakers,
                   COALESCE(SUM(s.total_speech_s), 0) as total_speech_s,
                   COUNT(DISTINCT f.shoot_date) as n_days
            FROM persons p
            JOIN speakers s ON s.person_id = p.id
            JOIN files f ON s.file_id = f.id
            GROUP BY p.id, p.name, p.dossard
            ORDER BY total_speech_s DESC
            LIMIT 20
        """).fetchall()

        per_day = conn.execute("""
            SELECT f.shoot_date,
                   COUNT(DISTINCT CASE WHEN s.person_id IS NOT NULL THEN s.id END) as identified,
                   COUNT(DISTINCT CASE WHEN s.person_id IS NULL THEN s.id END) as unidentified
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            WHERE f.shoot_date IS NOT NULL
            GROUP BY f.shoot_date
            ORDER BY f.shoot_date
        """).fetchall()

    s = dict(stats)
    total_speech = (s["identified_speech_s"] or 0) + (s["unidentified_speech_s"] or 0)
    pct_speech = round((s["identified_speech_s"] or 0) / total_speech * 100, 1) if total_speech > 0 else 0

    return {
        "stats": s,
        "pct_persons_identified": round(s["identified_persons"] / s["total_persons"] * 100, 1) if s["total_persons"] > 0 else 0,
        "pct_speakers_identified": round(s["identified_speakers"] / (s["identified_speakers"] + s["unidentified_speakers"]) * 100, 1) if (s["identified_speakers"] + s["unidentified_speakers"]) > 0 else 0,
        "pct_speech_identified": pct_speech,
        "top_persons": [dict(p) for p in top_persons],
        "per_day": [dict(d) for d in per_day],
    }


@router.get("/voice-id/unknown-speakers")
def voice_id_unknown_speakers(
    min_score: float = Query(default=0.0, ge=0.0, le=1.0),
    min_speech_s: float = Query(default=5.0, ge=0.0),
    operator: str = Query(default=None),
    shoot_date: str = Query(default=None),
    filename: str = Query(default=None, description="Filtre par nom de fichier (recherche partielle, insensible à la casse)"),
    has_candidates: str = Query(default=None, description="Filter: 'yes'=with candidates, 'no'=without candidates, null=all"),
    sort_by: str = Query(default="best_score"),
    limit: int = Query(default=100, le=500),
    offset: int = Query(default=0, ge=0),
):
    """
    Returns unidentified speakers sorted by best candidate score (speaker-centric view).
    """
    with db.get_db() as conn:
        where_clauses = [
            "s.person_id IS NULL",
            "s.total_speech_s >= ?",
        ]
        params = [min_speech_s]

        if min_score > 0:
            where_clauses.append(
                "(SELECT MAX(sc.s_composite) FROM speaker_candidates sc "
                "WHERE sc.speaker_id = s.id AND sc.status = 'suggested') >= ?"
            )
            params.append(min_score)

        if operator:
            where_clauses.append("f.operator = ?")
            params.append(operator)

        if shoot_date:
            where_clauses.append("f.shoot_date = ?")
            params.append(shoot_date)

        if filename:
            where_clauses.append("f.filename ILIKE ?")
            params.append("%" + filename + "%")

        if has_candidates == "yes":
            where_clauses.append(
                "EXISTS (SELECT 1 FROM speaker_candidates sc WHERE sc.speaker_id = s.id AND sc.status = 'suggested')"
            )
        elif has_candidates == "no":
            where_clauses.append(
                "NOT EXISTS (SELECT 1 FROM speaker_candidates sc WHERE sc.speaker_id = s.id AND sc.status = 'suggested')"
            )

        where_clause = " AND ".join(where_clauses)

        count_query = f"""
            SELECT COUNT(DISTINCT s.id) as total
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            WHERE {where_clause}
        """
        total = conn.execute(count_query, params).fetchone()["total"]

        order_by_map = {
            "best_score": "(SELECT MAX(sc.s_composite) FROM speaker_candidates sc WHERE sc.speaker_id = s.id AND sc.status = 'suggested') DESC NULLS LAST",
            "speech_duration": "s.total_speech_s DESC",
            "n_candidates": "(SELECT COUNT(*) FROM speaker_candidates sc WHERE sc.speaker_id = s.id AND sc.status = 'suggested') DESC",
        }
        order_by_clause = order_by_map.get(sort_by, order_by_map["best_score"])

        speakers_query = f"""
            SELECT
                s.id as speaker_id,
                s.speaker_label,
                s.total_speech_s,
                -- Lu par le mode fichier de voice_persons (badge de pureté) mais
                -- absent d'ici : le badge n'était jamais affiché.
                s.purity_pct,
                s.acoustic_embedding IS NOT NULL as has_embedding,
                f.id as file_id,
                f.filename,
                f.operator,
                f.shoot_date,
                f.camera,
                ftr.wall_clock_start,
                (SELECT MAX(sc.s_composite) FROM speaker_candidates sc
                 WHERE sc.speaker_id = s.id AND sc.status = 'suggested') as best_candidate_score,
                (SELECT sc.person_id FROM speaker_candidates sc
                 WHERE sc.speaker_id = s.id AND sc.status = 'suggested'
                 ORDER BY sc.s_composite DESC LIMIT 1) as best_candidate_person_id,
                (SELECT COUNT(*) FROM speaker_candidates sc
                 WHERE sc.speaker_id = s.id AND sc.status = 'suggested') as n_candidates
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON f.id = ftr.file_id
            WHERE {where_clause}
            ORDER BY {order_by_clause}
            LIMIT ? OFFSET ?
        """
        params_with_limit = params + [limit, offset]
        speakers_rows = conn.execute(speakers_query, params_with_limit).fetchall()

        speaker_list = [dict(row) for row in speakers_rows]

        best_person_ids = [s["best_candidate_person_id"] for s in speaker_list if s["best_candidate_person_id"]]

        if best_person_ids:
            unique_ids = list(set(best_person_ids))
            placeholders = ",".join(["?"] * len(unique_ids))
            persons = conn.execute(
                f"SELECT id, name, dossard FROM persons WHERE id IN ({placeholders})",
                unique_ids
            ).fetchall()
            persons_map = {p["id"]: p for p in persons}

            for s in speaker_list:
                if s["best_candidate_person_id"] in persons_map:
                    p = persons_map[s["best_candidate_person_id"]]
                    s["best_candidate_person_name"] = p["name"]
                    s["best_candidate_person_dossard"] = p["dossard"]
                else:
                    s["best_candidate_person_name"] = None
                    s["best_candidate_person_dossard"] = None
        else:
            for s in speaker_list:
                s["best_candidate_person_name"] = None
                s["best_candidate_person_dossard"] = None

        filters_where_clause = " AND ".join([
            "s.person_id IS NULL",
            "s.total_speech_s >= ?",
        ])
        filters_params = [min_speech_s]

        operators = conn.execute(f"""
            SELECT DISTINCT f.operator
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            WHERE {filters_where_clause} AND f.operator IS NOT NULL
            ORDER BY f.operator
        """, filters_params).fetchall()

        shoot_dates = conn.execute(f"""
            SELECT DISTINCT f.shoot_date
            FROM speakers s
            JOIN files f ON s.file_id = f.id
            WHERE {filters_where_clause} AND f.shoot_date IS NOT NULL
            ORDER BY f.shoot_date DESC
        """, filters_params).fetchall()

        return {
            "total": total,
            "speakers": speaker_list,
            "filters": {
                "operators": [row["operator"] for row in operators],
                "shoot_dates": [row["shoot_date"] for row in shoot_dates],
            },
        }


# ============================================================================
# PERSON SELFIES — Trombinoscope
# ============================================================================

async def _transcribe_selfie_gladia(selfie_id: int, person_id: int, audio_path: Path):
    """Transcribe a selfie audio via Gladia API (runs in background)."""
    import logging
    log = logging.getLogger("editmind.selfie_gladia")

    try:
        cfg = config.reload()
        api_key = cfg["gladia"]["api_key"]
        if api_key == "YOUR_API_KEY_HERE" or not api_key:
            log.error("Gladia API key not configured")
            return

        GLADIA_BASE = "https://api.gladia.io/v2"

        with db.get_db() as conn:
            conn.execute(
                "UPDATE person_selfies SET gladia_status = 'processing', updated_at = NOW() WHERE id = ?",
                (selfie_id,))

        async with httpx.AsyncClient(timeout=300) as client:
            # Step 1: Upload audio
            headers = {"x-gladia-key": api_key}
            with open(audio_path, "rb") as f:
                resp = await client.post(
                    f"{GLADIA_BASE}/upload",
                    headers=headers,
                    files={"audio": (audio_path.name, f, "audio/mp4")},
                )
            resp.raise_for_status()
            audio_url = resp.json()["audio_url"]
            log.info(f"Selfie {selfie_id}: uploaded to Gladia")

            # Step 2: Start transcription
            gladia_params = cfg["gladia"].get("params", {})
            payload = {"audio_url": audio_url, **gladia_params}
            resp = await client.post(
                f"{GLADIA_BASE}/pre-recorded",
                headers={"x-gladia-key": api_key, "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            rdata = resp.json()
            result_url = rdata["result_url"]
            job_id = rdata.get("id", "")

            with db.get_db() as conn:
                conn.execute(
                    "UPDATE person_selfies SET gladia_job_id = ?, updated_at = NOW() WHERE id = ?",
                    (job_id, selfie_id))

            log.info(f"Selfie {selfie_id}: transcription started ({job_id})")

            # Step 3: Poll for result (max 10 min)
            for _ in range(120):
                await asyncio.sleep(5)
                resp = await client.get(result_url, headers=headers)
                resp.raise_for_status()
                data = resp.json()
                if data.get("status") == "done":
                    break
            else:
                raise TimeoutError("Gladia transcription timed out after 10 minutes")

            # Step 4: Save result
            result = data
            transcription = result.get("result", {}).get("transcription", {})
            full_transcript = transcription.get("full_transcript", "")
            metadata = result.get("result", {}).get("metadata", {})
            duration_s = metadata.get("audio_duration")

            with db.get_db() as conn:
                conn.execute("""
                    UPDATE person_selfies
                    SET gladia_status = 'done',
                        gladia_result = ?::jsonb,
                        duration_s = COALESCE(?, duration_s),
                        updated_at = NOW()
                    WHERE id = ?
                """, (json.dumps(result), duration_s, selfie_id))

            log.info(f"Selfie {selfie_id}: transcription done ({len(full_transcript)} chars)")

    except Exception as e:
        import logging
        log = logging.getLogger("editmind.selfie_gladia")
        log.error(f"Selfie {selfie_id} Gladia error: {e}")
        try:
            with db.get_db() as conn:
                conn.execute(
                    "UPDATE person_selfies SET gladia_status = 'error', notes = ?, updated_at = NOW() WHERE id = ?",
                    (str(e)[:500], selfie_id))
        except Exception:
            pass


@router.post("/persons/{person_id}/selfies")
async def upload_selfie(person_id: int, file: UploadFile = File(...)):
    """Upload a selfie video for a person."""
    from datetime import datetime

    with db.get_db() as conn:
        person = conn.execute(
            "SELECT id, name FROM persons WHERE id = ?", (person_id,)
        ).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne introuvable")

    lrt_root = Path(config.get("paths.lrt_root", "/lrt"))
    selfies_dir = config.get("paths.selfies_dir", "SELFIES")
    slug = _slugify(person["name"])
    person_folder = lrt_root / selfies_dir / f"{person_id}_{slug}"
    person_folder.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    ext = Path(file.filename).suffix.lower() if file.filename else ".mp4"
    if ext not in (".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"):
        ext = ".mp4"
    filename = f"{slug}_{timestamp}{ext}"
    dest_path = person_folder / filename

    contents = await file.read()
    with open(dest_path, "wb") as f_out:
        f_out.write(contents)

    file_size = len(contents)

    with db.get_db() as conn:
        row = conn.execute(
            """
            INSERT INTO person_selfies (person_id, filename, original_filename, file_size_bytes, uploaded_at, created_at, updated_at)
            VALUES (?, ?, ?, ?, NOW(), NOW(), NOW())
            RETURNING id, person_id, filename, original_filename, file_size_bytes, uploaded_at, gladia_status, pyannote_status, vision_status
            """,
            (person_id, filename, file.filename, file_size),
        ).fetchone()

    selfie_data = dict(row)
    asyncio.create_task(_transcribe_selfie_gladia(selfie_data["id"], person_id, dest_path))

    return selfie_data


@router.get("/persons/{person_id}/selfies")
def list_selfies(person_id: int):
    """List selfie videos for a person."""
    with db.get_db() as conn:
        person = conn.execute(
            "SELECT id FROM persons WHERE id = ?", (person_id,)
        ).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne introuvable")

        rows = conn.execute(
            """
            SELECT id, person_id, filename, original_filename, file_size_bytes,
                   duration_s, uploaded_at, gladia_status, pyannote_status, vision_status, notes
            FROM person_selfies
            WHERE person_id = ?
            ORDER BY uploaded_at DESC
            """,
            (person_id,),
        ).fetchall()

    return [dict(r) for r in rows]


@router.delete("/persons/{person_id}/selfies/{selfie_id}")
def delete_selfie(person_id: int, selfie_id: int):
    """Delete a selfie video."""
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT id, filename FROM person_selfies WHERE id = ? AND person_id = ?",
            (selfie_id, person_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Selfie introuvable")

        person = conn.execute(
            "SELECT name FROM persons WHERE id = ?", (person_id,)
        ).fetchone()

    lrt_root = Path(config.get("paths.lrt_root", "/lrt"))
    selfies_dir = config.get("paths.selfies_dir", "SELFIES")
    slug = _slugify(person["name"])
    file_path = lrt_root / selfies_dir / f"{person_id}_{slug}" / row["filename"]
    if file_path.exists():
        file_path.unlink()

    with db.get_db() as conn:
        conn.execute(
            "DELETE FROM person_selfies WHERE id = ? AND person_id = ?",
            (selfie_id, person_id),
        )

    return {"deleted": selfie_id}


@router.get("/persons/{person_id}/selfies/{selfie_id}/video")
def stream_selfie(person_id: int, selfie_id: int):
    """Stream a selfie video file for in-browser preview."""
    with db.get_db() as conn:
        person = conn.execute(
            "SELECT id, name FROM persons WHERE id = ?", (person_id,)
        ).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne introuvable")
        row = conn.execute(
            "SELECT filename FROM person_selfies WHERE id = ? AND person_id = ?",
            (selfie_id, person_id),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Selfie introuvable")

    lrt_root = Path(config.get("paths.lrt_root", "/lrt"))
    selfies_dir = config.get("paths.selfies_dir", "SELFIES")
    slug = _slugify(person["name"])
    video_path = lrt_root / selfies_dir / f"{person_id}_{slug}" / row["filename"]
    if not video_path.exists():
        raise HTTPException(status_code=404, detail="Fichier selfie introuvable sur le disque")

    ext = video_path.suffix.lower()
    media_type = {".mp4": "video/mp4", ".mov": "video/quicktime", ".m4v": "video/mp4",
                  ".webm": "video/webm", ".mkv": "video/x-matroska", ".avi": "video/x-msvideo"
                 }.get(ext, "video/mp4")
    return FileResponse(str(video_path), media_type=media_type,
                        headers={"Accept-Ranges": "bytes"})


@router.post("/persons/{person_id}/selfies/{selfie_id}/queue-pyannote")
def queue_selfie_pyannote(person_id: int, selfie_id: int):
    """Mark a selfie as queued for Pyannote batch processing."""
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT id FROM person_selfies WHERE id = ? AND person_id = ?",
            (selfie_id, person_id),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Selfie introuvable")

        updated = conn.execute(
            """
            UPDATE person_selfies
            SET pyannote_status = 'queued', pyannote_queued_at = NOW(), updated_at = NOW()
            WHERE id = ? AND person_id = ?
            RETURNING id, pyannote_status, pyannote_queued_at
            """,
            (selfie_id, person_id),
        ).fetchone()

    return dict(updated)


@router.get("/selfies/stats")
def selfie_stats():
    """Stats for the selfie pipeline card on the voice-id page."""
    with db.get_db() as conn:
        row = conn.execute("""
            SELECT
                COUNT(*) as total,
                COUNT(CASE WHEN gladia_status = 'done' THEN 1 END) as gladia_done,
                COUNT(CASE WHEN gladia_status = 'processing' THEN 1 END) as gladia_processing,
                COUNT(CASE WHEN gladia_status = 'pending' THEN 1 END) as gladia_pending,
                COUNT(CASE WHEN gladia_status = 'error' THEN 1 END) as gladia_error,
                COUNT(CASE WHEN pyannote_status = 'done' THEN 1 END) as pyannote_done,
                COUNT(CASE WHEN pyannote_status = 'queued' THEN 1 END) as pyannote_queued,
                COUNT(CASE WHEN pyannote_status = 'pending' THEN 1 END) as pyannote_pending,
                COUNT(CASE WHEN pyannote_status = 'processing' THEN 1 END) as pyannote_processing,
                COUNT(CASE WHEN pyannote_status = 'error' THEN 1 END) as pyannote_error,
                COUNT(DISTINCT person_id) as distinct_persons
            FROM person_selfies
        """).fetchone()

        persons_with_centroid = conn.execute("""
            SELECT COUNT(DISTINCT ps.person_id) as c
            FROM person_selfies ps
            JOIN persons p ON p.id = ps.person_id
            WHERE ps.pyannote_status = 'done'
              AND p.voice_centroid IS NOT NULL
        """).fetchone()["c"]

    stats = dict(row)
    stats["persons_with_centroid_from_selfie"] = persons_with_centroid
    return stats


@router.post("/selfies/process-gladia")
async def process_selfies_gladia():
    """Manually trigger Gladia transcription for all pending selfies."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT ps.id, ps.person_id, ps.filename, p.name
            FROM person_selfies ps
            JOIN persons p ON p.id = ps.person_id
            WHERE ps.gladia_status = 'pending'
            ORDER BY ps.uploaded_at
        """).fetchall()

    if not rows:
        return {"status": "nothing_to_process", "count": 0}

    lrt_root = Path(config.get("paths.lrt_root", "/lrt"))
    selfies_dir = config.get("paths.selfies_dir", "SELFIES")

    launched = 0
    for r in rows:
        slug = _slugify(r["name"])
        audio_path = lrt_root / selfies_dir / f"{r['person_id']}_{slug}" / r["filename"]
        if audio_path.exists():
            asyncio.create_task(_transcribe_selfie_gladia(r["id"], r["person_id"], audio_path))
            launched += 1

    return {"status": "started", "count": launched}


@router.post("/selfies/queue-all-pyannote")
def queue_all_selfies_pyannote():
    """Queue all selfies that have Gladia done but Pyannote pending."""
    with db.get_db() as conn:
        result = conn.execute("""
            UPDATE person_selfies
            SET pyannote_status = 'queued', pyannote_queued_at = NOW(), updated_at = NOW()
            WHERE gladia_status = 'done'
              AND pyannote_status = 'pending'
            RETURNING id
        """).fetchall()

    return {"queued": len(result)}


# ============================================================================
# VOICE IDENTIFICATION — ERROR DETECTION API (/api/voice-id/errors/*)
# ============================================================================

@router.get("/voice-id/errors/overview")
def voice_id_errors_overview(
    threshold: float = Query(default=0.35),
    min_purity: float = Query(default=70.0, description="Seuil pureté pour identifier les vrais suspects (embedding propre)"),
    ambiguity_gap: float = Query(default=0.05, description="Écart max (distance cosinus) entre 1er et 2e ancrage pour qualifier un membre d'ambigu"),
):
    """Per-person stats for error detection. Shows outlier distances.

    - n_suspects_hi_purity = speakers avec distance > threshold ET purity_pct >= min_purity
      → vraies anomalies : l'embedding est propre mais pourtant loin du centroïde,
      donc probable erreur d'identification humaine.
    - n_suspects = ancien comptage (distance > threshold, sans filtrage pureté) pour rétrocompat.
    - n_ambiguous = membres dont le rattachement était ambigu au clustering (lot 1) :
      l'écart entre le 1er et le 2e meilleur ancrage (runner_up_dist, distance cosinus)
      et la distance au 1er (1 - similarity_to_centroid) est < ambiguity_gap. À vérifier
      en priorité même s'ils ne sortent pas dans les erreurs classiques.

    Confirmed speakers (human_confirmed_at) sont exclus des compteurs suspects.
    is_noise=true sont exclus partout.
    """
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT p.id as person_id, p.name, p.dossard,
                   COUNT(s.id) as n_speakers,
                   ROUND(AVG(CASE WHEN s.human_confirmed_at IS NULL
                                   THEN (s.acoustic_embedding <=> p.voice_centroid)
                                   END)::numeric, 4) as avg_dist,
                   ROUND(COALESCE(MAX(CASE WHEN s.human_confirmed_at IS NULL
                                           THEN (s.acoustic_embedding <=> p.voice_centroid)
                                           END), 0)::numeric, 4) as max_dist,
                   ROUND(MIN(CASE WHEN s.human_confirmed_at IS NULL
                                  THEN (s.acoustic_embedding <=> p.voice_centroid)
                                  END)::numeric, 4) as min_dist,
                   COUNT(CASE
                       WHEN (s.acoustic_embedding <=> p.voice_centroid) > ?
                         AND s.human_confirmed_at IS NULL
                       THEN 1 END) as n_suspects,
                   COUNT(CASE
                       WHEN (s.acoustic_embedding <=> p.voice_centroid) > ?
                         AND s.human_confirmed_at IS NULL
                         AND s.purity_pct IS NOT NULL
                         AND s.purity_pct >= ?
                       THEN 1 END) as n_suspects_hi_purity,
                   COUNT(CASE WHEN s.human_confirmed_at IS NOT NULL THEN 1 END) as n_confirmed,
                   COUNT(CASE
                       WHEN scm.runner_up_dist IS NOT NULL
                        AND scm.similarity_to_centroid IS NOT NULL
                        AND (scm.runner_up_dist - (1 - scm.similarity_to_centroid)) < ?
                       THEN 1 END) as n_ambiguous
            FROM speakers s
            JOIN persons p ON s.person_id = p.id
            LEFT JOIN speaker_cluster_members scm ON scm.speaker_id = s.id
            WHERE s.person_id IS NOT NULL
              AND NOT s.is_noise
              AND s.acoustic_embedding IS NOT NULL
              AND p.voice_centroid IS NOT NULL
            GROUP BY p.id, p.name, p.dossard
            ORDER BY n_suspects_hi_purity DESC, n_ambiguous DESC, max_dist DESC
        """, [threshold, threshold, min_purity, ambiguity_gap]).fetchall()

    return {
        "persons": [dict(r) for r in rows],
        "threshold": threshold,
        "min_purity": min_purity,
        "ambiguity_gap": ambiguity_gap,
    }


@router.get("/voice-id/errors/person/{person_id}")
def voice_id_errors_person(
    person_id: int,
    threshold: float = Query(default=0.35),
    ambiguity_gap: float = Query(default=0.05, description="Écart max (distance cosinus) entre 1er et 2e ancrage pour qualifier un membre d'ambigu"),
):
    """All speakers assigned to a person with cosine distance to centroid.

    Chaque speaker expose en plus similarity_to_centroid + runner_up_dist (traces du
    clustering lot 1) et un booléen `ambiguous` (voir docstring de errors/overview) :
    un membre dont le 1er et le 2e meilleur ancrage étaient très proches est à vérifier
    en priorité même s'il n'apparaît pas dans les erreurs classiques par distance.
    """
    with db.get_db() as conn:
        person = conn.execute("""
            SELECT id, name, dossard,
                   voice_centroid IS NOT NULL as has_centroid
            FROM persons WHERE id = ?
        """, [person_id]).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne non trouvee")

        if not person["has_centroid"]:
            return {
                "person": {"person_id": person["id"], "name": person["name"],
                           "dossard": person["dossard"], "n_speakers": 0, "avg_dist": None},
                "speakers": [], "threshold": threshold, "ambiguity_gap": ambiguity_gap
            }

        speakers = conn.execute("""
            SELECT s.id as speaker_id, s.speaker_label, s.file_id,
                   f.rel_path as filename, f.operator, f.shoot_date,
                   f.creation_time, s.total_speech_s,
                   ROUND((s.acoustic_embedding <=> p.voice_centroid)::numeric, 4) as cosine_dist,
                   s.identification_method,
                   s.human_confirmed_at,
                   s.purity_pct, s.total_solo_s, s.total_overlap_s,
                   ROUND(scm.similarity_to_centroid::numeric, 4) as similarity_to_centroid,
                   ROUND(scm.runner_up_dist::numeric, 4) as runner_up_dist,
                   CASE
                     WHEN s.human_confirmed_at IS NOT NULL THEN 'confirmed'
                     WHEN (s.acoustic_embedding <=> p.voice_centroid) > ?
                          AND s.purity_pct IS NOT NULL AND s.purity_pct >= ?
                       THEN 'high'
                     WHEN (s.acoustic_embedding <=> p.voice_centroid) > ?
                       THEN 'medium'
                     ELSE 'normal'
                   END as anomaly_level
            FROM speakers s
            JOIN persons p ON s.person_id = p.id
            JOIN files f ON s.file_id = f.id
            LEFT JOIN speaker_cluster_members scm ON scm.speaker_id = s.id
            WHERE s.person_id = ?
              AND NOT s.is_noise
              AND s.acoustic_embedding IS NOT NULL
              AND p.voice_centroid IS NOT NULL
            ORDER BY (s.human_confirmed_at IS NOT NULL),
                     (CASE WHEN s.purity_pct >= 70 AND (s.acoustic_embedding <=> p.voice_centroid) > ? THEN 0 ELSE 1 END),
                     (CASE WHEN scm.runner_up_dist IS NOT NULL AND scm.similarity_to_centroid IS NOT NULL
                           AND (scm.runner_up_dist - (1 - scm.similarity_to_centroid)) < ? THEN 0 ELSE 1 END),
                     (s.acoustic_embedding <=> p.voice_centroid) DESC
        """, [threshold, 70.0, threshold, person_id, threshold, ambiguity_gap]).fetchall()

        # Pour chaque speaker, récupérer les 3 meilleurs candidats ALTERNATIFS
        speakers_out = []
        for sp_row in speakers:
            sp = dict(sp_row)
            # Ambiguïté : écart entre 1er et 2e meilleur ancrage faible (voir docstring overview)
            if sp.get("runner_up_dist") is not None and sp.get("similarity_to_centroid") is not None:
                gap = float(sp["runner_up_dist"]) - (1.0 - float(sp["similarity_to_centroid"]))
                sp["ambiguous"] = bool(gap < ambiguity_gap)
            else:
                sp["ambiguous"] = False
            alts = conn.execute("""
                SELECT p2.id AS person_id, p2.name, p2.dossard,
                       ROUND((s.acoustic_embedding <=> p2.voice_centroid)::numeric, 4) AS dist,
                       p2.centroid_n_speakers,
                       p2.centroid_target_reached
                FROM speakers s
                CROSS JOIN persons p2
                WHERE s.id = ?
                  AND p2.id != ?
                  AND p2.voice_centroid IS NOT NULL
                ORDER BY s.acoustic_embedding <=> p2.voice_centroid ASC
                LIMIT 3
            """, [sp["speaker_id"], person_id]).fetchall()
            sp["alternatives"] = [dict(a) for a in alts]
            speakers_out.append(sp)
        speakers = speakers_out

        avg_dist = None
        n_ambiguous = 0
        if speakers:
            dists = [float(s["cosine_dist"]) for s in speakers]
            avg_dist = round(sum(dists) / len(dists), 4)
            n_ambiguous = sum(1 for s in speakers if s.get("ambiguous"))

    return {
        "person": {
            "person_id": person["id"], "name": person["name"],
            "dossard": person["dossard"],
            "n_speakers": len(speakers), "avg_dist": avg_dist,
            "n_ambiguous": n_ambiguous,
        },
        "speakers": [dict(s) for s in speakers],
        "threshold": threshold,
        "ambiguity_gap": ambiguity_gap,
    }


@router.get("/voice-id/errors/file/{file_id}")
def voice_id_errors_file(file_id: int):
    """All identified speakers in a file with person assignment and distances."""
    with db.get_db() as conn:
        file_row = conn.execute("""
            SELECT id, rel_path, operator, shoot_date, creation_time
            FROM files WHERE id = ?
        """, [file_id]).fetchone()
        if not file_row:
            raise HTTPException(status_code=404, detail="Fichier non trouve")

        speakers = conn.execute("""
            SELECT s.id as speaker_id, s.speaker_label,
                   s.person_id, p.name as person_name, p.dossard as person_dossard,
                   s.total_speech_s, s.identification_method,
                   s.human_confirmed_at,
                   CASE WHEN s.acoustic_embedding IS NOT NULL AND p.voice_centroid IS NOT NULL
                        THEN ROUND((s.acoustic_embedding <=> p.voice_centroid)::numeric, 4)
                        ELSE NULL END as cosine_dist
            FROM speakers s
            LEFT JOIN persons p ON s.person_id = p.id
            WHERE s.file_id = ?
              AND s.person_id IS NOT NULL
            ORDER BY s.speaker_label
        """, [file_id]).fetchall()

    return {
        "file": dict(file_row),
        "speakers": [dict(s) for s in speakers]
    }


@router.get("/voice-id/errors/search-files")
def voice_id_errors_search_files(q: str = Query(min_length=2)):
    """Search files by name pattern."""
    pattern = "%" + q + "%"
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT f.id as file_id, f.rel_path, f.operator, f.shoot_date,
                   COUNT(s.id) FILTER (WHERE s.person_id IS NOT NULL) as n_identified_speakers
            FROM files f
            LEFT JOIN speakers s ON s.file_id = f.id
            WHERE f.rel_path ILIKE ?
            GROUP BY f.id, f.rel_path, f.operator, f.shoot_date
            HAVING COUNT(s.id) FILTER (WHERE s.person_id IS NOT NULL) > 0
            ORDER BY n_identified_speakers DESC
            LIMIT 30
        """, [pattern]).fetchall()

    return [dict(r) for r in rows]


@router.post("/voice-id/errors/unassign")
def voice_id_errors_unassign(payload: dict = Body(...)):
    """Unassign a speaker from a person (revert to unidentified)."""
    speaker_id = payload.get("speaker_id")
    if not speaker_id:
        raise HTTPException(status_code=400, detail="speaker_id requis")

    with db.get_db() as conn:
        speaker = conn.execute("""
            SELECT s.id, s.person_id, p.name as person_name
            FROM speakers s
            LEFT JOIN persons p ON s.person_id = p.id
            WHERE s.id = ?
        """, [speaker_id]).fetchone()

        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouve")
        if speaker["person_id"] is None:
            raise HTTPException(status_code=400, detail="Speaker non assigne")

        prev_person_id = speaker["person_id"]
        prev_person_name = speaker["person_name"]

        conn.execute("""
            UPDATE speakers
            SET person_id = NULL, identification_method = NULL,
                human_confirmed_at = NULL, updated_at = NOW()
            WHERE id = ?
        """, [speaker_id])

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'suggested', computed_at = NOW()
            WHERE speaker_id = ? AND person_id = ? AND status = 'validated'
        """, [speaker_id, prev_person_id])

        cluster_row = conn.execute("""
            SELECT cluster_id FROM speaker_cluster_members WHERE speaker_id = ?
        """, [speaker_id]).fetchone()

        if cluster_row:
            other = conn.execute("""
                SELECT COUNT(*) as c FROM speaker_cluster_members scm
                JOIN speakers s ON s.id = scm.speaker_id
                WHERE scm.cluster_id = ? AND s.person_id = ? AND s.id != ?
            """, [cluster_row["cluster_id"], prev_person_id, speaker_id]).fetchone()

            if other["c"] == 0:
                conn.execute("""
                    UPDATE speaker_clusters SET person_id = NULL
                    WHERE id = ? AND person_id = ?
                """, [cluster_row["cluster_id"], prev_person_id])

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "previous_person_id": prev_person_id,
        "previous_person_name": prev_person_name,
    }


@router.post("/voice-id/errors/reassign")
def voice_id_errors_reassign(payload: dict = Body(...)):
    """Réattribue un speaker à une autre personne, ATOMIQUEMENT (une transaction).

    Remplaçait l'ancien antipattern front « 2 appels : unassign PUIS assign-speaker »
    (présent dans l'ancienne voice_errors.html) qui pouvait laisser une voix sans
    identité si le serveur plantait entre les deux étapes. Ici tout se passe dans un
    seul `with db.get_db()` : commit en sortie normale, rollback sur la moindre erreur →
    jamais d'état intermédiaire dangereux (une voix qui perd sa personne sans en retrouver).

    Étapes dans la transaction :
      1. retire l'identité courante (même logique que errors/unassign) ;
      2. pose la nouvelle via la porte unique `_apply_person_to_cluster`
         (même logique que assign-speaker).
    Schedules ensuite la consolidation des centroïdes (nouvelle + ancienne personne).
    """
    speaker_id = payload.get("speaker_id")
    person_id = payload.get("person_id")
    if not speaker_id or not person_id:
        raise HTTPException(status_code=400, detail="speaker_id et person_id requis")

    with db.get_db() as conn:
        speaker = conn.execute(
            "SELECT id, person_id FROM speakers WHERE id = ?", [speaker_id]
        ).fetchone()
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouve")
        person = conn.execute(
            "SELECT id, name FROM persons WHERE id = ?", [person_id]
        ).fetchone()
        if not person:
            raise HTTPException(status_code=404, detail="Personne non trouvee")

        prev_person_id = speaker["person_id"]
        prev_person_name = None
        cluster_row = conn.execute(
            "SELECT cluster_id FROM speaker_cluster_members WHERE speaker_id = ?",
            [speaker_id],
        ).fetchone()
        cluster_id = cluster_row["cluster_id"] if cluster_row else None

        # ── Étape 1 : retirer l'identité courante (équivalent d'unassign) ──
        if prev_person_id is not None:
            prow = conn.execute(
                "SELECT name FROM persons WHERE id = ?", [prev_person_id]
            ).fetchone()
            prev_person_name = prow["name"] if prow else None

            conn.execute("""
                UPDATE speakers
                SET person_id = NULL, identification_method = NULL,
                    human_confirmed_at = NULL, updated_at = NOW()
                WHERE id = ?
            """, [speaker_id])

            conn.execute("""
                UPDATE speaker_candidates
                SET status = 'suggested', computed_at = NOW()
                WHERE speaker_id = ? AND person_id = ? AND status = 'validated'
            """, [speaker_id, prev_person_id])

            # Si c'était le dernier membre du cluster aligné sur l'ancienne personne,
            # on lâche la personne du cluster (cohérence avec errors/unassign).
            if cluster_id:
                other = conn.execute("""
                    SELECT COUNT(*) as c FROM speaker_cluster_members scm
                    JOIN speakers s ON s.id = scm.speaker_id
                    WHERE scm.cluster_id = ? AND s.person_id = ? AND s.id != ?
                """, [cluster_id, prev_person_id, speaker_id]).fetchone()
                if other and other["c"] == 0:
                    conn.execute("""
                        UPDATE speaker_clusters SET person_id = NULL, updated_at = NOW()
                        WHERE id = ? AND person_id = ?
                    """, [cluster_id, prev_person_id])

        # ── Étape 2 : poser la nouvelle identité (porte unique, équivalent assign-speaker) ──
        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'validated', computed_at = NOW()
            WHERE speaker_id = ? AND person_id = ?
        """, [speaker_id, person_id])

        conn.execute("""
            UPDATE speaker_candidates
            SET status = 'rejected', computed_at = NOW()
            WHERE speaker_id = ? AND person_id != ? AND status = 'suggested'
        """, [speaker_id, person_id])

        outcome = _assign_speaker_identity(conn, speaker_id, person_id, source="voice_id_errors_reassign")
        conn.execute(
            "UPDATE speakers SET identification_method = 'voice_id_composite' WHERE id = ?",
            [speaker_id],
        )

        _schedule_person_consolidation(person_id, "voice_id_errors_reassign")
        if prev_person_id is not None and prev_person_id != person_id:
            _schedule_person_consolidation(prev_person_id, "voice_id_errors_reassign")

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "previous_person_id": prev_person_id,
        "previous_person_name": prev_person_name,
        "person_id": person_id,
        "person_name": person["name"],
        "assignment": outcome,
    }


# ============================================================================
# SANTÉ DES DONNÉES — filet de sécurité
# ============================================================================
# Expose les trois invariants de cohérence posés par la refonte (lot 2/migration 005) :
#   1. 0 cluster 'validated' SANS membre (fantômes)
#   2. 0 cluster 'pending' porteur d'un person_id
#   3. 0 conflit person_id (humain) ≠ best_match_person_id (machine)
# `repair` refait en une transaction la réparation ciblée de ces états, à rejouer
# depuis la page si une anomalie réapparaît (régression repérée visuellement).


@router.get("/voice-id/data-health")
def voice_id_data_health():
    """Compte les anomalies de cohérence des données vocales (évoquées ci-dessus)."""
    with db.get_db() as conn:
        ghost_clusters = conn.execute("""
            SELECT sc.id, sc.person_id, sc.n_speakers, sc.total_speech_s
            FROM speaker_clusters sc
            WHERE sc.status = 'validated'
              AND NOT EXISTS (
                  SELECT 1 FROM speaker_cluster_members scm WHERE scm.cluster_id = sc.id
              )
            ORDER BY sc.id
        """).fetchall()

        # Un cluster 'pending' porteur d'une personne a DEUX origines possibles,
        # qu'il faut distinguer — les confondre reviendrait à auto-valider par score
        # (interdit par P0-2) :
        #   - séquelle de l'ancien comportement à 4 portes : un humain avait validé,
        #     mais le statut n'avait pas suivi. Trace : au moins un membre porte
        #     `human_confirmed_at`. C'est une vraie anomalie, à réparer.
        #   - suggestion de la Phase A du regroupement (ingest_diar.py) : la machine
        #     a rapproché des voix du `voice_centroid` d'une personne et crée un
        #     cluster pending porteur de cette personne, EN ATTENTE de relecture
        #     humaine. Aucun membre n'est confirmé. Ce n'est pas une anomalie, c'est
        #     le fonctionnement normal — et surtout, la promouvoir automatiquement
        #     serait une auto-validation par score.
        pending_with_person = conn.execute("""
            SELECT sc.id, sc.person_id
            FROM speaker_clusters sc
            WHERE sc.status = 'pending' AND sc.person_id IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM speaker_cluster_members scm
                  JOIN speakers s ON s.id = scm.speaker_id
                  WHERE scm.cluster_id = sc.id AND s.human_confirmed_at IS NOT NULL
              )
            ORDER BY sc.id
        """).fetchall()

        machine_suggestions = conn.execute("""
            SELECT sc.id, sc.person_id, sc.n_speakers
            FROM speaker_clusters sc
            WHERE sc.status = 'pending' AND sc.person_id IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM speaker_cluster_members scm
                  JOIN speakers s ON s.id = scm.speaker_id
                  WHERE scm.cluster_id = sc.id AND s.human_confirmed_at IS NOT NULL
              )
            ORDER BY sc.id
        """).fetchall()

        conflicts = conn.execute("""
            SELECT sc.id, sc.person_id, sc.best_match_person_id, sc.best_match_score
            FROM speaker_clusters sc
            WHERE sc.person_id IS NOT NULL
              AND sc.best_match_person_id IS NOT NULL
              AND sc.person_id <> sc.best_match_person_id
            ORDER BY sc.id
        """).fetchall()

    return {
        "ghost_clusters": {
            "count": len(ghost_clusters),
            "ids": [r["id"] for r in ghost_clusters],
            "meaning": "cluster validated sans aucun membre",
            "target": 0,
        },
        "pending_with_person": {
            "count": len(pending_with_person),
            "ids": [r["id"] for r in pending_with_person],
            "meaning": "cluster pending validé par un humain dont le statut n'a pas suivi",
            "target": 0,
        },
        "machine_suggestions": {
            "count": len(machine_suggestions),
            "n_speakers": sum(r["n_speakers"] or 0 for r in machine_suggestions),
            "ids": [r["id"] for r in machine_suggestions],
            "meaning": "propositions du regroupement en attente de relecture — normal, pas une anomalie",
            "target": None,
        },
        "person_vs_best_match": {
            "count": len(conflicts),
            "items": [dict(r) for r in conflicts],
            "meaning": "conflit person_id (humain) ≠ best_match_person_id (machine)",
            "target": 0,
        },
    }


@router.post("/voice-id/data-health/repair")
def voice_id_data_health_repair():
    """Répare les trois anomalies ci-dessus, en une seule transaction atomique.

    Réplique les étapes de la migration 005 (invariants cibles — cf. son docstring) :
      1. supprime les clusters 'validated' sans membre (fantômes), avec les mêmes
         gardes de sécurité FK (aucune référence membre / merged_into_id) que la migration ;
      2. propage l'identité des clusters 'pending' porteurs d'une personne vers leurs
         membres puis les promeut en 'validated' (même logique que `_apply_person_to_cluster`) ;
      3. efface `best_match_person_id`/`best_match_score` sur les conflits
         (la valeur humaine person_id fait foi).
    Retourne le détail de ce qui a été corrigé — idempotent (si rien à faire, counts = 0).
    """
    with db.get_db() as conn:
        # ── 1. Fantômes : clusters validated sans membre ──
        ghosts = conn.execute("""
            SELECT id FROM speaker_clusters
            WHERE status = 'validated'
              AND NOT EXISTS (
                  SELECT 1 FROM speaker_cluster_members scm WHERE scm.cluster_id = speaker_clusters.id
              )
              AND NOT EXISTS (
                  SELECT 1 FROM speaker_clusters sc2 WHERE sc2.merged_into_id = speaker_clusters.id
              )
        """).fetchall()
        ghost_ids = [r["id"] for r in ghosts]
        if ghost_ids:
            placeholders = ",".join(["?"] * len(ghost_ids))
            conn.execute(
                f"DELETE FROM speaker_clusters WHERE id IN ({placeholders})",
                tuple(ghost_ids),
            )

        # ── 2. Clusters pending porteurs d'une personne : propage + promeut ──
        # UNIQUEMENT ceux qui portent une trace de décision humaine (un membre
        # `human_confirmed_at`). Les autres sont des propositions de la Phase A du
        # regroupement : les promouvoir serait une auto-validation par score,
        # interdite par P0-2. Elles attendent une relecture, pas une réparation.
        pend = conn.execute("""
            SELECT sc.id, sc.person_id
            FROM speaker_clusters sc
            WHERE sc.status = 'pending' AND sc.person_id IS NOT NULL
              AND EXISTS (
                  SELECT 1 FROM speaker_cluster_members scm
                  JOIN speakers s ON s.id = scm.speaker_id
                  WHERE scm.cluster_id = sc.id AND s.human_confirmed_at IS NOT NULL
              )
        """).fetchall()
        pending_updated = 0
        for cluster in pend:
            speakers_updated = _apply_person_to_cluster(
                conn, cluster["id"], cluster["person_id"], source="data_health_repair"
            )
            pending_updated += speakers_updated

        # ── 3. Conflits person_id vs best_match_person_id : la valeur humaine fait foi ──
        conflicts = conn.execute("""
            UPDATE speaker_clusters
            SET best_match_person_id = NULL, best_match_score = NULL, updated_at = NOW()
            WHERE person_id IS NOT NULL
              AND best_match_person_id IS NOT NULL
              AND person_id <> best_match_person_id
            RETURNING id
        """).fetchall()
        conflict_ids = [r["id"] for r in conflicts]

    return {
        "ok": True,
        "ghost_clusters_removed": len(ghost_ids),
        "pending_promoted": len(pend),
        "pending_speakers_identified": pending_updated,
        "conflicts_cleared": len(conflict_ids),
    }


@router.post("/voice-id/errors/confirm")
def voice_id_errors_confirm(payload: dict = Body(...)):
    """Mark a speaker as human-confirmed (double-checked, not an error).
    This excludes the speaker from the suspect count even if its cosine
    distance is above the threshold."""
    speaker_id = payload.get("speaker_id")
    if not speaker_id:
        raise HTTPException(status_code=400, detail="speaker_id requis")

    with db.get_db() as conn:
        speaker = conn.execute("""
            SELECT s.id, s.person_id, p.name as person_name
            FROM speakers s
            LEFT JOIN persons p ON s.person_id = p.id
            WHERE s.id = ?
        """, [speaker_id]).fetchone()

        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouve")
        if speaker["person_id"] is None:
            raise HTTPException(status_code=400, detail="Speaker non assigne")

        conn.execute("""
            UPDATE speakers SET human_confirmed_at = NOW(), updated_at = NOW()
            WHERE id = ?
        """, [speaker_id])

    return {
        "status": "success",
        "speaker_id": speaker_id,
        "person_id": speaker["person_id"],
        "person_name": speaker["person_name"],
    }


@router.post("/voice-id/errors/unconfirm")
def voice_id_errors_unconfirm(payload: dict = Body(...)):
    """Remove the human-confirmed flag from a speaker."""
    speaker_id = payload.get("speaker_id")
    if not speaker_id:
        raise HTTPException(status_code=400, detail="speaker_id requis")

    with db.get_db() as conn:
        speaker = conn.execute("SELECT id FROM speakers WHERE id = ?", [speaker_id]).fetchone()
        if not speaker:
            raise HTTPException(status_code=404, detail="Speaker non trouve")

        conn.execute("""
            UPDATE speakers SET human_confirmed_at = NULL, updated_at = NOW()
            WHERE id = ?
        """, [speaker_id])

    return {"status": "success", "speaker_id": speaker_id}


# --- Couture (voir docstring) ---

@router.get("/persons/detail")
def persons_detail():
    """Personnes avec leurs clusters et stats agrégées."""
    with db.get_db() as conn:
        persons = conn.execute(
            "SELECT id, name, role, voice_centroid IS NOT NULL AS voice_centroid_computed FROM persons ORDER BY name"
        ).fetchall()

        clusters = conn.execute("""
            SELECT sc.person_id, sc.id, sc.status, sc.n_files, sc.total_speech_s, sc.avg_intra_similarity
            FROM speaker_clusters sc
            WHERE sc.person_id IS NOT NULL
              AND sc.status IN ('validated', 'incertain')
            ORDER BY sc.person_id, sc.total_speech_s DESC
        """).fetchall()

    from collections import defaultdict
    by_person = defaultdict(list)
    for c in clusters:
        by_person[c["person_id"]].append(dict(c))

    result = []
    for p in persons:
        pid = p["id"]
        pclusters = by_person.get(pid, [])
        total_files = sum(c["n_files"] for c in pclusters)
        total_speech = sum(c["total_speech_s"] for c in pclusters)
        result.append({
            "id": pid,
            "name": p["name"],
            "role": p["role"],
            "voice_centroid_computed": p["voice_centroid_computed"],
            "clusters": pclusters,
            "total_clusters": len(pclusters),
            "total_files": total_files,
            "total_speech_s": total_speech,
        })

    return result


@router.get("/validate/queue")
def validate_queue(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=1, ge=1, le=10),
):
    """Clusters à valider, triés par durée totale décroissante (impact max en premier)."""
    with db.get_db() as conn:
        total = conn.execute(
            "SELECT COUNT(*) AS c FROM speaker_clusters WHERE status = 'pending' AND total_speech_s >= 30"
        ).fetchone()["c"]

        rows = conn.execute("""
            SELECT sc.id, sc.n_speakers, sc.n_files, sc.total_speech_s,
                   sc.avg_intra_similarity, sc.status, sc.label, sc.person_id
            FROM speaker_clusters sc
            WHERE sc.status = 'pending' AND sc.total_speech_s >= 30
            ORDER BY sc.total_speech_s DESC
            LIMIT ? OFFSET ?
        """, (limit, skip)).fetchall()

    if not rows:
        return {"total": total, "skip": skip, "cluster": None}

    cluster_row = dict(rows[0])
    cluster_id = cluster_row["id"]

    # Get top suggestion
    top_suggestion = None
    try:
        from collections import defaultdict
        with db.get_db() as conn:
            target = conn.execute(
                "SELECT centroid FROM speaker_clusters WHERE id = ? AND centroid IS NOT NULL",
                (cluster_id,),
            ).fetchone()

            if target:
                t_emb = target["centroid"]
                if isinstance(t_emb, str):
                    t_emb = [float(x) for x in t_emb.strip("[]").split(",")]

                # Use voice_centroid from persons
                prows = conn.execute("""
                    SELECT id, name, voice_centroid FROM persons
                    WHERE voice_centroid IS NOT NULL
                """).fetchall()

                best_sim, best_person = 0, None
                for pr in prows:
                    vc = pr["voice_centroid"]
                    if isinstance(vc, str):
                        vc = [float(x) for x in vc.strip("[]").split(",")]
                    dot = sum(a * b for a, b in zip(t_emb, vc))
                    na = sum(x * x for x in t_emb) ** 0.5
                    nb = sum(x * x for x in vc) ** 0.5
                    sim = dot / (na * nb) if na > 1e-8 and nb > 1e-8 else 0
                    if sim > best_sim:
                        best_sim = sim
                        best_person = pr

                if best_person and best_sim > 0.5:
                    top_suggestion = {
                        "person_id": best_person["id"],
                        "person_name": best_person["name"],
                        "confidence": round(best_sim, 4),
                    }
    except Exception:
        pass

    # Get samples (reuse cluster detail logic - top 3 from distinct files)
    samples = []
    with db.get_db() as conn:
        members = conn.execute("""
            SELECT f.id AS file_id, f.filename,
                   scm.similarity_to_centroid AS similarity
            FROM speaker_cluster_members scm
            JOIN speakers s ON s.id = scm.speaker_id
            JOIN files f ON f.id = s.file_id
            WHERE scm.cluster_id = ?
            ORDER BY scm.similarity_to_centroid DESC
            LIMIT 20
        """, (cluster_id,)).fetchall()

    seen = set()
    for m in members:
        if m["file_id"] in seen:
            continue
        seen.add(m["file_id"])
        samples.append({
            "file_id": m["file_id"],
            "filename": m["filename"],
            "audio_url": f"/api/voice/audio/{m['file_id']}",
        })
        if len(samples) >= 3:
            break

    return {
        "total": total,
        "skip": skip,
        "cluster": {
            "id": cluster_id,
            "label": cluster_row.get("label") or "",
            "duration_s": cluster_row["total_speech_s"],
            "file_count": cluster_row["n_files"],
            "purity": round(cluster_row["avg_intra_similarity"] * 100) if cluster_row.get("avg_intra_similarity") else 0,
            "status": cluster_row["status"],
            "top_suggestion": top_suggestion,
            "samples": samples,
        },
    }


# Seul rescapé de la famille legacy /voice/* (les 5 autres endpoints sont abandonnés,
# cf. DECISIONS/0003) : reclassé utilitaire média, il sert les extraits audio FLAC (/lrt/)
# référencés par les champs audio_url des écrans de pipeline (analyse, extraction, indexation…).
@router.get("/voice/audio/{file_id}")
def voice_audio(file_id: int):
    """Sert le fichier FLAC depuis /lrt/ pour lecture dans le navigateur."""
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT extract_path FROM files WHERE id = ?",
            (file_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Fichier introuvable")

    extract_path = row["extract_path"]
    candidates = [
        Path("/lrt") / extract_path,
        Path("/lrt") / extract_path.lstrip("/"),
    ]
    audio_path = next((p for p in candidates if p.exists()), None)
    if not audio_path:
        raise HTTPException(status_code=404, detail="Fichier audio introuvable")

    return FileResponse(
        str(audio_path),
        media_type="audio/flac",
        headers={"Accept-Ranges": "bytes"},
    )
