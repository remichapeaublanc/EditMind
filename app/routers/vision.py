"""Module Vision — description visuelle des rushes (dossards, plaques).

Routeurs serveur du module vision : file d'attente (vision_jobs), quota
(vision_quota), interrupteur (vision_controle), résultats (vision_analyses /
vision_segments / vision_observations) et analyse détaillée par rush.

Accès base exclusivement via `editmind_client.get_db()` (hoisted ici sous
`core.db.get_db()` — la façade de l'app). Jamais de psycopg2 direct.
Ne touche pas au worker (`scripts/vision/`), qui tourne en production.

Référence schéma : migrations/007_vision_module.sql.
"""

import os
import re
from datetime import datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse

from core import db

router = APIRouter(prefix="/api", tags=["vision"])

MOTEURS = ["gemma-4-31b-it", "gemini-3.6-flash"]

# Plafonds Google des deux moteurs (rpm/rpd/tpm, cf. scripts/vision/worker.py).
QUOTAS = {
    "gemma-4-31b-it": {"req_min": 30, "tokens_min": 16000, "req_jour": 14400},
    # tokens_min corrigé de 250 000 à 125 000 le 2026-08-12 : le tableau de bord
    # Google affiche « 81k/125K TPM ». La valeur trop haute a fait envoyer quatre
    # vidéos en rafale et provoqué des 429 en cascade.
    "gemini-3.6-flash": {"req_min": 5, "tokens_min": 125000, "req_jour": 20},
}

# Racine des images d'analyse conservées sur disque (cf. scripts/vision/worker.py
# qui écrit dans <VISION_WORK>/images/<file_id>/img_{k:03d}_t{instant}.jpg).
#
# Les images vivent hors du docker, sur le cache, à côté des rushes : ~69 Go
# projetés sur le corpus complet, qui n'ont rien à faire dans l'appdata
# sauvegardé. Seules les archives JSON restent sous VISION_DATA.
VISION_DATA = Path(os.environ.get("VISION_DATA", "/data/vision"))
VISION_IMAGES = Path(os.environ.get("VISION_WORK", "/vision_work")) / "images"


def _iso(value) -> str | None:
    """Datetime -> ISO 8601 (JSON-safe), None si absent."""
    return value.isoformat() if value else None


def _paris(wall_clock_start) -> str | None:
    """Heure réelle du rush en fuseau Europe/Paris (source timing fiabilisée,
    jamais files.creation_time qui peut être fausse de plusieurs heures)."""
    if wall_clock_start is None:
        return None
    return wall_clock_start.astimezone(ZoneInfo("Europe/Paris")).strftime(
        "%Y-%m-%d %H:%M:%S"
    )


# 400 caractères et non 80 : la troncature VISUELLE revient à la CSS, qui la
# fait au pixel près selon la largeur réellement disponible chez l'utilisateur
# (`-webkit-line-clamp`). Couper à 80 côté serveur imposait la même longueur à
# tout le monde et laissait la moitié de la ligne vide sur un écran large.
# Le plafond ne sert plus qu'à éviter d'envoyer un pavé dans la liste.
def _apercu(description: str, max_len: int = 400) -> str:
    """Première phrase utile de la description, en aperçu pour la liste.

    Les modèles ouvrent souvent par une formule de politesse (« Voici la
    description… ») suivie du balisage de timecode (`**[00:00] - [00:04]** :`).
    Repris tels quels, tous les aperçus se ressemblent et n'apprennent rien.
    On écarte donc le préambule et le balisage pour ne garder que la première
    phrase qui décrit vraiment quelque chose.
    """
    if not description:
        return ""
    texte = description.strip().replace("\n", " ")
    # Les modèles empilent DEUX entrées en matière avant leur contenu : une
    # phrase d'annonce (« Voici une description détaillée des rushes de
    # tournage. ») puis l'étiquette qu'ils se donnent (« Résumé global »).
    # L'ancien motif n'écartait qu'un préambule terminé par « : » — or
    # l'annonce se termine par un POINT. Même règle que `extraire_resume`
    # dans scripts/vision/parse_description.py, appliquée ici au repli sur
    # la description quand aucun résumé n'a été extrait.
    for _ in range(4):
        avant = texte
        texte = re.sub(r"^\W*(?:voici|voilà|voila|ci-dessous)\b[^.]{0,200}\.\s*",
                       "", texte, count=1, flags=re.IGNORECASE)
        texte = re.sub(r"^\W*(?:résumé\s*(?:global|général|de la vidéo)?"
                       r"|en résumé|synthèse|description(?:\s+chronologique)?)"
                       r"\s*[:\-–—]?\s*", "", texte, count=1, flags=re.IGNORECASE)
        if texte == avant:
            break
    texte = re.sub(r"^[^.:]{0,90}:\s*", "", texte)
    # Balisage de timecode laissé par le modèle, sous ses différentes formes
    texte = re.sub(r"\*{0,2}\[?\d{1,2}:\d{2}\]?\s*(?:[-–—]\s*\*{0,2}\[?\d{1,2}:\d{2}\]?)?"
                   r"\*{0,2}\s*:?\s*", "", texte)
    texte = re.sub(r"\*+", "", texte).strip()
    idx = texte.find(". ")
    if idx > 0:
        texte = texte[: idx + 1]
    if len(texte) > max_len:
        texte = texte[: max_len].rstrip() + "…"
    return texte


_ETIQUETTE_RESUME = re.compile(
    r"^\W*(?:résumé\s*(?:global|de la vidéo|général)?|en résumé|synthèse)"
    r"\s*[:\-–—]?\s*",
    re.IGNORECASE,
)


def _sans_etiquette_resume(resume: str | None) -> str | None:
    """Retire, seulement en tête du résumé, l'étiquette que le modèle ouvre
    souvent par (« Résumé global », « En résumé », « Synthèse : »…).
    Ne s'applique qu'à l'aperçu du titre : le résumé complet garde son texte."""
    if not resume:
        return resume
    return _ETIQUETTE_RESUME.sub("", resume)


# --- Filtres partagés de /vision/analyses ---

def _va_where(q: str | None, moteur: str | None):
    """Conditions de filtrage pour /vision/analyses. (frag, params).

    Niveau FICHIER (alors que la requête principale joint `f` et
    `file_timing_resolved ftr`) : la recherche large porte sur la description
    ET le résumé de l'analyse, le nom de fichier, les métadonnées (caméra,
    opérateur, date/heure) et les identifications (valeur lue + personne
    rapprochée), le tout dans un unique `OR`, avec le même terme.
    """
    parts, params = [], []
    if q:
        terme = f"%{q}%"
        parts.append(
            "(va.description ILIKE ? OR va.resume ILIKE ? OR f.filename ILIKE ?"
            " OR to_char(ftr.wall_clock_start, 'YYYY-MM-DD HH24:MI') ILIKE ?"
            " OR EXISTS (SELECT 1 FROM vision_observations vo"
            " LEFT JOIN persons p ON p.id = vo.person_id"
            " WHERE vo.file_id = f.id"
            " AND (vo.valeur ILIKE ? OR p.name ILIKE ?)))"
        )
        params.extend([terme] * 6)
    if moteur:
        parts.append("va.moteur = ?")
        params.append(moteur)
    return " AND ".join(parts), params


# ============================================================================
# Suivi (page vision-suivi)
# ============================================================================

@router.get("/vision/progress")
def vision_progress():
    """Synthèse pour la page de suivi : état, jobs par moteur, débit réel,
    estimation du temps restant, quotas du jour (cycle Pacifique) et contrôle."""
    with db.get_db() as conn:
        # --- Interrupteur général ---
        controle = conn.execute(
            "SELECT id, etat, maj_le, note FROM vision_controle WHERE id = 1"
        ).fetchone()
        controle_out = (
            {
                "etat": controle["etat"],
                "maj_le": _iso(controle["maj_le"]),
                "note": controle["note"],
            }
            if controle
            else {"etat": "inconnu", "maj_le": None, "note": None}
        )

        # --- Débit réel : 30 dernières analyses terminées ---
        dones = conn.execute("""
            SELECT fin_le FROM vision_jobs
            WHERE statut = 'fait' AND fin_le IS NOT NULL
            ORDER BY fin_le DESC
            LIMIT 30
        """).fetchall()
        debit = None
        if len(dones) >= 2:
            t0, t1 = dones[0]["fin_le"], dones[-1]["fin_le"]
            if t0 and t1 and t0 > t1:
                span_s = (t0 - t1).total_seconds()
                if span_s > 0:
                    debit = round(len(dones) / (span_s / 3600.0), 2)

        # --- Jour Pacifique (cycle de réinitialisation Google) ---
        maintenant = datetime.now(ZoneInfo("America/Los_Angeles"))
        jour = maintenant.date()
        prochaine = datetime.combine(
            jour + timedelta(days=1), time.min
        ).replace(tzinfo=ZoneInfo("America/Los_Angeles"))
        temps_bascule_s = int((prochaine - maintenant).total_seconds())

        moteurs_out = []
        for m in MOTEURS:
            rows = conn.execute(
                "SELECT statut, COUNT(*) AS n FROM vision_jobs WHERE moteur = ? GROUP BY statut",
                (m,),
            ).fetchall()
            comptes = {r["statut"]: r["n"] for r in rows}
            fait = comptes.get("fait", 0)
            en_attente = comptes.get("en_attente", 0)
            en_cours = comptes.get("en_cours", 0)
            echec = comptes.get("echec", 0)
            ignore = comptes.get("ignore", 0)
            total = fait + en_attente + en_cours + echec
            pourcentage = round(fait / total * 100, 1) if total else 0.0
            restants = en_attente + en_cours + echec

            quota = conn.execute("""
                SELECT requetes, tokens_entree, tokens_sortie
                FROM vision_quota WHERE jour_pacifique = ? AND moteur = ?
            """, (jour, m)).fetchone()
            usage = (
                dict(quota) if quota else {"requetes": 0, "tokens_entree": 0, "tokens_sortie": 0}
            )

            # --- Vivacité de CE moteur ---
            #
            # Le 14 août, une panne DNS de quelques secondes a tué les deux fils
            # de Gemini. Le processus est resté vivant, Gemma a continué deux
            # jours durant, et le battement de cœur global battait : rien ne
            # signalait qu'un moteur sur deux était mort. La file Gemini est
            # passée de 51 à 323 rushes en attente, 40 contre-analyses perdues.
            #
            # Le signal qui l'aurait montré n'exige aucune colonne nouvelle :
            # un moteur qui a du travail en attente, du quota disponible, et qui
            # n'a rien produit depuis des heures, est en panne. Le seuil est
            # large pour Gemini, qui ne fait que 20 appels par jour et reste
            # légitimement silencieux entre deux.
            derniere = conn.execute(
                "SELECT MAX(cree_le) AS m FROM vision_analyses WHERE moteur = ?",
                (m,),
            ).fetchone()["m"]
            quota_restant = QUOTAS[m]["req_jour"] - usage["requetes"]
            silence_h = None
            if derniere:
                silence_h = round(
                    (datetime.now(derniere.tzinfo) - derniere).total_seconds() / 3600, 1
                )
            muet = bool(
                en_attente > 0 and quota_restant > 0
                and (silence_h is None or silence_h > 3)
            )

            moteurs_out.append({
                "moteur": m,
                "sante": {
                    "derniere_analyse": _iso(derniere),
                    "silence_h": silence_h,
                    "quota_restant": quota_restant,
                    "muet": muet,
                },
                "jobs": {
                    "fait": fait,
                    "en_attente": en_attente,
                    "en_cours": en_cours,
                    "echec": echec,
                    "ignore": ignore,
                },
                "total": total,
                "pourcentage": pourcentage,
                "temps_restant_h": (round(restants / debit, 2) if debit else None),
                "quota": {
                    "jour_pacifique": jour.isoformat(),
                    "plafonds": QUOTAS[m],
                    "usage": usage,
                    "prochaine_bascule_at": prochaine.isoformat(),
                    "temps_bascule_s": temps_bascule_s,
                },
            })

        # --- Activité : dernière analyse écrite, dernier job commencé, en cours ---
        activite = {
            "en_marche_depuis": (
                _iso(controle["maj_le"])
                if controle and controle["etat"] == "en_marche"
                else None
            ),
            "derniere_analyse": _iso(
                conn.execute(
                    "SELECT MAX(cree_le) AS m FROM vision_analyses"
                ).fetchone()["m"]
            ),
            "dernier_debut": _iso(
                conn.execute(
                    "SELECT MAX(debut_le) AS m FROM vision_jobs"
                ).fetchone()["m"]
            ),
            "en_cours": conn.execute(
                "SELECT COUNT(*) AS n FROM vision_jobs WHERE statut = 'en_cours'"
            ).fetchone()["n"],
        }

    return {
        "controle": controle_out,
        "debit_rushes_h": debit,
        "moteurs": moteurs_out,
        "activite": activite,
    }


@router.post("/vision/control")
def vision_control(body: dict = Body(...)):
    """Interrupteur général du module : en_marche | pause | arrete (ligne id=1)."""
    etat = body.get("etat")
    if etat not in ("en_marche", "pause", "arrete"):
        raise HTTPException(
            status_code=400, detail="etat invalide — en_marche | pause | arrete"
        )
    with db.get_db() as conn:
        conn.execute(
            "UPDATE vision_controle SET etat = ?, maj_le = NOW() WHERE id = 1",
            (etat,),
        )
    return {"status": "ok", "etat": etat}


@router.get("/vision/errors")
def vision_errors():
    """Jobs en échec : fichier, moteur, tentatives, message d'erreur."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT vj.id, vj.file_id, vj.moteur, vj.tentatives, vj.erreur,
                   vj.prochaine_le, vj.fin_le, f.filename
            FROM vision_jobs vj
            JOIN files f ON f.id = vj.file_id
            WHERE vj.statut = 'echec'
            ORDER BY vj.fin_le DESC NULLS LAST, vj.id DESC
        """).fetchall()
    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "file_id": r["file_id"],
            "filename": r["filename"],
            "moteur": r["moteur"],
            "tentatives": r["tentatives"],
            "erreur": r["erreur"],
            "prochaine_le": _iso(r["prochaine_le"]),
            "fin_le": _iso(r["fin_le"]),
        })
    return {"items": items}


@router.post("/vision/retry")
def vision_retry(body: dict = Body(...)):
    """Remet en file des jobs en échec : {\"job_id\": N} ou {\"tous\": true}.
    Réinitialise tentatives, cooldown et erreur."""
    job_id = body.get("job_id")
    tous = body.get("tous", False)
    with db.get_db() as conn:
        if tous:
            cur = conn.execute(
                """UPDATE vision_jobs
                   SET statut='en_attente', tentatives=0, prochaine_le=NULL,
                       erreur=NULL, debut_le=NULL, fin_le=NULL
                   WHERE statut='echec'"""
            )
            count = cur.rowcount
        elif job_id:
            cur = conn.execute(
                """UPDATE vision_jobs
                   SET statut='en_attente', tentatives=0, prochaine_le=NULL,
                       erreur=NULL, debut_le=NULL, fin_le=NULL
                   WHERE id = ? AND statut='echec'""",
                (job_id,),
            )
            count = cur.rowcount
        else:
            raise HTTPException(
                status_code=400, detail="préciser job_id ou tous=true"
            )
    return {"status": "ok", "updated": count}


@router.post("/vision/priority")
def vision_priority(body: dict = Body(...)):
    """Met des rushes en file Gemini prioritaire (priorite=1) —
    body {\"file_ids\": [1,2,3]}. Un job existant voit seulement sa priorité
    relevée (pas de remise à zéro de son état)."""
    file_ids = body.get("file_ids") or []
    if not isinstance(file_ids, list) or not file_ids:
        raise HTTPException(status_code=400, detail="file_ids requis (liste non vide)")
    file_ids = [int(x) for x in file_ids]

    with db.get_db() as conn:
        in_sql = ",".join("?" for _ in file_ids)
        existants = conn.execute(
            f"SELECT id FROM files WHERE id IN ({in_sql})", file_ids
        ).fetchall()
        ids = [r["id"] for r in existants]
        for fid in ids:
            conn.execute(
                """INSERT INTO vision_jobs (file_id, moteur, priorite, statut)
                   VALUES (?, 'gemini-3.6-flash', 1, 'en_attente')
                   ON CONFLICT (file_id, moteur)
                   DO UPDATE SET priorite = GREATEST(vision_jobs.priorite, EXCLUDED.priorite)""",
                (fid,),
            )
        count = len(ids)
    return {"status": "ok", "prioritaires": count}


@router.get("/vision/attente-gemini")
def vision_attente_gemini():
    """Rushes en file Gemini (auto + prioritaire), avec priorité : la liste
    depuis laquelle l'utilisateur peut promouvoir un rush."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT vj.id, vj.file_id, vj.priorite, vj.statut, vj.cree_le,
                   f.filename, f.thumbnail_path
            FROM vision_jobs vj
            JOIN files f ON f.id = vj.file_id
            WHERE vj.moteur = 'gemini-3.6-flash'
              AND vj.statut = 'en_attente'
              AND NOT EXISTS (SELECT 1 FROM vision_analyses va
                              WHERE va.file_id = vj.file_id
                                AND va.moteur = 'gemini-3.6-flash')
            ORDER BY vj.priorite DESC, vj.id
        """).fetchall()
    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "file_id": r["file_id"],
            "filename": r["filename"],
            "thumbnail_path": r["thumbnail_path"],
            "priorite": r["priorite"],
            "statut": r["statut"],
            "cree_le": _iso(r["cree_le"]),
        })
    return {"items": items}


# ============================================================================
# Résultats (page vision-resultats)
# ============================================================================

@router.get("/vision/analyses")
def vision_analyses(
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    q: str | None = None,
    moteur: str | None = None,
    gemini: bool = False,
    identifications: bool = False,
):
    """Liste paginée des rushes analysés pour la page Résultats."""
    va_where, va_params = _va_where(q, moteur)
    conds = []
    if va_where:
        conds.append(va_where)
    if gemini:
        conds.append(
            "EXISTS (SELECT 1 FROM vision_analyses va2"
            " WHERE va2.file_id = f.id AND va2.moteur = 'gemini-3.6-flash')"
        )
    if identifications:
        conds.append(
            "EXISTS (SELECT 1 FROM vision_observations vo2 WHERE vo2.file_id = f.id)"
        )
    file_conditions = " AND ".join(conds)
    where_sql = f"WHERE {file_conditions}" if file_conditions else ""

    with db.get_db() as conn:
        total = conn.execute(f"""
            SELECT COUNT(DISTINCT f.id) AS n
            FROM files f
            JOIN vision_analyses va ON va.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON ftr.file_id = f.id
            {where_sql}
        """, va_params).fetchone()["n"]

        rows = conn.execute(f"""
            SELECT f.id AS file_id, f.filename, f.thumbnail_path, f.camera,
                   f.operator, f.duration_s, ftr.wall_clock_start,
                   (SELECT COUNT(DISTINCT (vc.type, vc.valeur))
                    FROM vision_observations vc
                    WHERE vc.file_id = f.id) AS n_observations,
                   NOT EXISTS (SELECT 1 FROM vision_analyses va3
                               WHERE va3.file_id = f.id AND va3.moteur = 'gemini-3.6-flash')
                   AND NOT EXISTS (SELECT 1 FROM vision_jobs vj3
                                   WHERE vj3.file_id = f.id AND vj3.moteur = 'gemini-3.6-flash')
                       AS gemini_possible
            FROM files f
            JOIN vision_analyses va ON va.file_id = f.id
            LEFT JOIN file_timing_resolved ftr ON ftr.file_id = f.id
            {where_sql}
            GROUP BY f.id, f.filename, f.thumbnail_path, f.camera,
                     f.operator, f.duration_s, ftr.wall_clock_start
            ORDER BY ftr.wall_clock_start DESC NULLS LAST, f.id DESC
            LIMIT ? OFFSET ?
        """, va_params + [limit, offset]).fetchall()

        file_ids = [r["file_id"] for r in rows]
        descr_par_fichier: dict[int, list] = {}
        if file_ids:
            in_sql = ",".join("?" for _ in file_ids)
            # `_va_where` est désormais une condition au niveau FICHIER
            # (recherche large sur f, ftr, observations…) : inutilisable ici,
            # où seule la table `va` est présente. On ne garde que le filtre
            # moteur, le seul à devoir restreindre les analyses d'un fichier.
            sub_filtre, sub_params = "", file_ids
            if moteur:
                sub_filtre = " AND va.moteur = ?"
                sub_params = file_ids + [moteur]
            desc_rows = conn.execute(f"""
                SELECT va.id, va.file_id, va.moteur, va.description, va.resume
                FROM vision_analyses va
                WHERE va.file_id IN ({in_sql}){sub_filtre}
                ORDER BY va.file_id, va.id
            """, sub_params).fetchall()
            for d in desc_rows:
                descr_par_fichier.setdefault(d["file_id"], []).append(d)

    items = []
    for r in rows:
        fid = r["file_id"]
        ds = descr_par_fichier.get(fid, [])
        premier = min(ds, key=lambda x: x["id"]) if ds else None
        items.append({
            "file_id": fid,
            "filename": r["filename"],
            "thumbnail_path": r["thumbnail_path"],  # null si pas de vignette
            "camera": r["camera"],
            "operator": r["operator"],
            "horodatage": _paris(r["wall_clock_start"]),
            "duration_s": r["duration_s"],
            "moteurs": sorted({d["moteur"] for d in ds}),
            "apercu": (
                _apercu(_sans_etiquette_resume(premier["resume"]))
                if premier and premier["resume"]
                else _apercu(premier["description"]) if premier else ""
            ),
            "n_observations": r["n_observations"] or 0,
            "gemini_possible": bool(r["gemini_possible"]),
        })

    return {"total": total, "limit": limit, "offset": offset, "items": items}


@router.get("/vision/analyse/{file_id}")
def vision_analyse(file_id: int):
    """Détail déplié d'un rush : une analyse par moteur, avec ses segments
    temporels (triés par t_debut_s) et ses observations (personne résolue)."""
    with db.get_db() as conn:
        fichier = conn.execute(
            "SELECT id, filename FROM files WHERE id = ?", (file_id,)
        ).fetchone()
        if not fichier:
            raise HTTPException(status_code=404, detail="Rush inconnu")

        analyses = conn.execute("""
            SELECT id, moteur, description, resume, n_images, source_images,
                   tokens_entree, tokens_sortie, duree_appel_s,
                   prompt_version, cree_le
            FROM vision_analyses WHERE file_id = ? ORDER BY id
        """, (file_id,)).fetchall()

        analyse_ids = [a["id"] for a in analyses]
        segments_par: dict[int, list] = {}
        obs_par: dict[int, list] = {}
        person_ids: set[int] = set()
        if analyse_ids:
            in_sql = ",".join("?" for _ in analyse_ids)
            segs = conn.execute(f"""
                SELECT analyse_id, id, t_debut_s, t_fin_s, texte
                FROM vision_segments WHERE analyse_id IN ({in_sql})
                ORDER BY analyse_id, t_debut_s
            """, analyse_ids).fetchall()
            for s in segs:
                segments_par.setdefault(s["analyse_id"], []).append(dict(s))

            obs = conn.execute(f"""
                SELECT id, analyse_id, type, valeur, certitude, t_debut_s,
                       person_id, plausible
                FROM vision_observations WHERE analyse_id IN ({in_sql})
                ORDER BY analyse_id, t_debut_s
            """, analyse_ids).fetchall()
            for o in obs:
                obs_par.setdefault(o["analyse_id"], []).append(dict(o))
                if o["person_id"] is not None:
                    person_ids.add(o["person_id"])

        personnes = {}
        if person_ids:
            in_sql = ",".join("?" for _ in person_ids)
            p_rows = conn.execute(
                f"SELECT id, name FROM persons WHERE id IN ({in_sql})",
                list(person_ids),
            ).fetchall()
            personnes = {p["id"]: p["name"] for p in p_rows}

    analyses_out = []
    for a in analyses:
        observations = []
        for o in obs_par.get(a["id"], []):
            observations.append(
                {**o, "personne": personnes.get(o["person_id"])}
            )
        analyses_out.append({
            "analyse_id": a["id"],
            "moteur": a["moteur"],
            "description": a["description"],
            "resume": a["resume"],
            "n_images": a["n_images"],
            "source_images": a["source_images"],
            "tokens_entree": a["tokens_entree"],
            "tokens_sortie": a["tokens_sortie"],
            "duree_appel_s": a["duree_appel_s"],
            "prompt_version": a["prompt_version"],
            "cree_le": _iso(a["cree_le"]),
            "segments": segments_par.get(a["id"], []),
            "observations": observations,
        })

    return {
        "file_id": fichier["id"],
        "filename": fichier["filename"],
        "analyses": analyses_out,
    }


@router.get("/vision/json/{analyse_id}")
def vision_json(analyse_id: int):
    """Télécharge le JSON brut archivé de l'analyse (audit). 404 si disparu."""
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT chemin_json FROM vision_analyses WHERE id = ?",
            (analyse_id,),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Analyse inconnue")
    chemin = row["chemin_json"]
    if not chemin:
        raise HTTPException(status_code=404, detail="Aucun JSON archivé pour cette analyse")
    path = Path(chemin)
    if not path.is_file():
        raise HTTPException(
            status_code=404, detail=f"Fichier JSON introuvable ({path.name})"
        )
    return FileResponse(str(path), media_type="application/json", filename=path.name)


@router.get("/vision/vignette/{file_id}")
def vision_vignette(file_id: int, t: float | None = Query(default=None)):
    """Image capturée la plus proche de l'instant `t` (secondes) pour un rush.

    Les captures sont conservées dans <VISION_WORK>/images/<file_id>/ sous le
    nom `img_{k:03d}_t{instant:07.2f}.jpg` (ex. `img_005_t0005.00.jpg`) —
    l'instant en secondes est dans le nom de fichier.
    `file_id` est un entier de chemin FastAPI (aucune traversée possible, le
    chemin n'est jamais construit depuis une chaîne client).
    """
    dossier = VISION_IMAGES / str(file_id)
    if not dossier.is_dir():
        raise HTTPException(status_code=404, detail="Aucune image pour ce rush")

    candidates = []
    try:
        for f in dossier.glob("*.jpg"):
            m = re.search(r"_t([0-9]+(?:\.[0-9]+)?)\.jpg$", f.name)
            if m:
                candidates.append((float(m.group(1)), f))
    except OSError:
        raise HTTPException(status_code=404, detail="Impossible de lister les images")
    if not candidates:
        raise HTTPException(status_code=404, detail="Aucune image exploitable")

    if t is None:
        # Sans instant demandé : prise la plus ancienne (déterministe — l'ordre
        # de glob() est arbitraire, on ne s'appuie jamais dessus).
        _, meilleur = min(candidates, key=lambda c: c[0])
    elif len(candidates) == 1:
        _, meilleur = candidates[0]
    else:
        meilleur = min(candidates, key=lambda c: abs(c[0] - t))[1]

    return FileResponse(
        str(meilleur),
        media_type="image/jpeg",
        headers={"Cache-Control": "public, max-age=86400"},
    )
