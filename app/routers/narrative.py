"""Endpoints API narratif — sequences (Option C XMEML) + arcs + actes.

Portage Jalon 2 depuis EditMind_v0 :
  - app/routes/narrative_sequences.py (18 endpoints, integralement portes) :
      POST   /sequences/idea
      POST   /sequences/import_xml/preview
      POST   /sequences/import_xml
      GET    /sequences/{id}/export_xml
      GET    /sequences
      GET    /sequences/{id}
      POST   /sequences/{id}/activate
      PATCH  /sequences/{id}
      POST   /sequences/{id}/validate
      POST   /sequences/{id}/unvalidate
      POST   /sequences/{id}/archive
      POST   /sequences/{id}/unarchive
      DELETE /sequences/{id}
      GET    /sequences/{id}/versions
      POST   /sequences/order
      POST   /sequences/{id}/append_clips
      GET    /sequences/{id}/state_for_ai
      GET    /archived-sequences

  - app/routes/narrative_api.py — seuls les endpoints vivants demandes pour ce
    portage (arcs, actes) :
      GET    /arcs
      POST   /arcs
      GET    /acts
      POST   /acts
      PATCH  /acts/{act_id}
      DELETE /acts/{act_id}

    NON portes (cf. audit_archive/2_AUDIT.md §B, "3 endpoints casses
    dans narrative_api.py") :
      - GET  /cuts/tree        : lisait narrative.sequence_tree, vue jamais
                                  creee cote LRT (endpoint mort a la source).
      - POST /cuts/{id}/activate : desactivait is_current sur TOUS les axes a
                                  la fois (logique mono-axe dangereuse) —
                                  remplace par POST /sequences/{id}/activate
                                  (scope correct : un seul axe a la fois),
                                  deja porte ci-dessus.
    Egalement non portes, hors du perimetre explicite (arcs, actes) de ce
    portage — a trancher separement si l'UI en a besoin :
      - GET  /cuts, GET /cuts/current : alias retro-compat de /sequences et
                                  /sequences?only_current=true, deja couverts.
    Les modeles Pydantic orphelins de narrative_api.py (IllustrationCreate/
    Update, CutSequenceAttach, PlanCreate/Update, UnarchivePayload, IdeaUpdate,
    SequencePlacement — deja sans endpoint associe cote source, vestiges du
    Sprint 2D) ne sont pas repris non plus.

  - GET /stats — porte depuis narrative_api.py a l'occasion du portage du
    template narrative.html (Jalon 2, compteurs d'en-tete). La requete source
    comptait via narrative.block_arc (table droppee, cf. §B ci-dessus) et
    d'autres colonnes absentes du schema actuel. Reecrite ici sur les tables
    vivantes narrative.sequence/cached_clip/act : compteurs par statut sur les
    sequences is_current non archivees (= la liste "Mes sequences" par
    defaut), total d'actes, total de plans en cache sur ce meme perimetre, et
    total de sequences archivees (tous axes/versions, meme perimetre que
    GET /archived-sequences).

Egalement absents de narrative.html mais NON portes ici (fonctions JS mortes
deja dans la source EditMind_v0, aucun bouton ne les appelle — cf.
loadOurs/loadIdeas/loadSequences/openVersionTree/activateCut/saveCut/
forkCut/exportFcpxml/newAxisCut dans le template) : GET /ideas_full,
GET /sequences_full, GET /cuts/current, GET /cuts/tree, POST
/cuts/{id}/activate, POST /cuts/{id}/save, POST /cuts/{id}/fork, POST
/cuts/new_axis, GET /cuts/{id}/export_xml. Ces endpoints n'existaient deja
plus dans le narrative_api.py source (remplaces par le systeme /sequences
Option C) ; le JS mort correspondant a ete porte tel quel (discipline
"ne pas retirer le code mort preexistant") mais reste inatteignable depuis
l'UI.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, HTTPException, Query, UploadFile, File, Form
from fastapi.responses import Response
from pydantic import BaseModel, field_validator

from core import db
from modules.narrative import sequence_manager


router = APIRouter(prefix="/v2/narratif/api", tags=["narrative"])


# ============================================================================
# Pydantic models — sequences
# ============================================================================

class IdeaCreate(BaseModel):
    narrative_axis: str
    title: str
    synopsis: Optional[str] = ""
    intention: Optional[str] = ""
    act_id: Optional[int] = None
    notes: Optional[str] = ""


# ============================================================================
# Endpoints — sequences (portes depuis narrative_sequences.py)
# ============================================================================

@router.post("/sequences/idea")
def create_idea_endpoint(payload: IdeaCreate):
    """Cree une idee v0.1 : row BDD draft + .otio vide."""
    try:
        sequence_id = sequence_manager.create_idea(
            narrative_axis=payload.narrative_axis,
            title=payload.title,
            synopsis=payload.synopsis or "",
            intention=payload.intention or "",
            act_id=payload.act_id,
            notes=payload.notes or "",
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Idea creation failed: {e}")
    return {"ok": True, "sequence_id": sequence_id, "version_string": "v0.1"}


@router.post("/sequences/import_xml/preview")
async def preview_import_xml_endpoint(file: UploadFile = File(...)):
    """Analyse un XML SANS rien creer : retourne sequence_name, axe detecte,
    match en BDD si applicable, et liste des axes existants pour dropdown."""
    if not file.filename or not file.filename.lower().endswith(".xml"):
        raise HTTPException(status_code=400, detail="Fichier .xml attendu")
    content = await file.read()
    try:
        return {"ok": True, **sequence_manager.preview_xml_import(content)}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Preview failed: {e}")


@router.post("/sequences/import_xml")
async def import_xml_endpoint(
    file: UploadFile = File(...),
    target_sequence_id: Optional[int] = Form(None,
        description="Si fourni : force update de cette sequence (incrément major sur son axe). "
                    "Si None : auto-detection de l'axe depuis <sequence><name>."),
):
    """Upload XML.

    - Sans target_sequence_id : auto-detection de l'axe depuis <sequence><name>.
      Si l'axe matche : nouvelle version majeure. Sinon : nouvel axe v1.1.
    - Avec target_sequence_id : force update de la sequence ciblee
      (l'axe et le titre de la cible sont preserves, peu importe le nom XML).
    """
    if not file.filename or not file.filename.lower().endswith(".xml"):
        raise HTTPException(status_code=400, detail="Fichier .xml attendu")

    content = await file.read()
    try:
        result = sequence_manager.import_xml_as_new_version(content, target_sequence_id=target_sequence_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Import failed: {e}")

    return {
        "ok": True,
        **result,
        # Compat ancien format pour l'UI existante
        "new_cut_id": result["sequence_id"],
    }


@router.get("/sequences/{sequence_id}/export_xml")
def export_xml_endpoint(
    sequence_id: int,
    mode: str = Query("originals", regex="^(originals|proxies)$",
                       description="Cible des pathurls : 'originals' (rushes SMB) ou 'proxies' (locaux Mac)"),
    rushes_root: Optional[str] = Query(None,
                       description="Racine des rushes SMB (default /Volumes/TEMP/DEMO-SHOOT/RUSHES)"),
    proxy_root: Optional[str] = Query(None,
                       description="Racine des proxies locaux (requis si mode=proxies)"),
    proxy: Optional[bool] = Query(None,
                       description="DEPRECATED — utiliser mode=proxies a la place. Si True, force mode=proxies."),
):
    """Export XMEML d une sequence avec normalisation systematique des pathurls.

    Refonte 2026-04-26 : tous les pathurls sont canonicalises puis reconstruits
    selon le mode demande, eliminant les melanges proxy+SMB qui survenaient
    apres un round-trip Premiere.

    - mode=originals : tous les rushes pointent vers SMB (default)
    - mode=proxies : tous les rushes pointent vers les proxies locaux
    - Les fichiers externes (musique, .prproj) sont preserves tels quels.
    """
    # Backward compat : proxy=true mappe vers mode=proxies
    if proxy is True:
        mode = "proxies"

    try:
        xml, filename = sequence_manager.export_to_xmeml(
            sequence_id,
            mode=mode,
            rushes_root=rushes_root,
            proxy_root=proxy_root,
        )
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Export failed: {e}")

    # Archive cote NAS pour reference
    archive_dir = Path("/data/narrative/xml_archive")
    archive_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    archive_path = archive_dir / f"{filename.replace('.xml','')}-export-{ts}.xml"
    try:
        archive_path.write_text(xml, encoding="utf-8")
        with db.get_db() as conn:
            conn.execute(
                "UPDATE narrative.sequence SET xml_export_path = ? WHERE id = ?",
                (str(archive_path), sequence_id),
            )
    except Exception as e:
        print(f"[export_xml] archive write failed (non-blocking): {e}")

    return Response(
        content=xml,
        media_type="application/xml",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/sequences")
def list_sequences(
    only_current: bool = Query(True, description="Si True, ne retourne que les versions is_current"),
    include_archived: bool = Query(False, description="Si True, inclut les sequences archivees"),
):
    """Liste les sequences narratives. Par defaut : versions is_current
    non archivees (= la liste principale de l'UI)."""
    where = []
    if only_current:
        where.append("is_current = TRUE")
    if not include_archived:
        where.append("archived_at IS NULL")
    where_sql = ("WHERE " + " AND ".join(where)) if where else ""
    with db.get_db() as conn:
        rows = conn.execute(
            f"""SELECT id, narrative_axis, version_string, major_version, minor_version,
                       status, title, synopsis, intention, act_id, order_in_act,
                       rating_human, rating_ai, timeline_path, xml_source_path,
                       archived_at, created_at, updated_at,
                       (SELECT COUNT(*) FROM narrative.cached_clip cc
                        WHERE cc.sequence_id = narrative.sequence.id) AS n_clips
               FROM narrative.sequence
               {where_sql}
               ORDER BY narrative_axis, major_version DESC, minor_version DESC"""
        ).fetchall()
    return {"ok": True, "sequences": [dict(r) for r in rows]}


@router.get("/sequences/{sequence_id}")
def get_sequence(sequence_id: int):
    """Detail d'une sequence + ses cached_clips."""
    with db.get_db() as conn:
        seq = conn.execute(
            "SELECT * FROM narrative.sequence WHERE id = ?", (sequence_id,)
        ).fetchone()
        if not seq:
            raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
        clips = conn.execute(
            """SELECT * FROM narrative.cached_clip
               WHERE sequence_id = ?
               ORDER BY track_index, timeline_position_s""",
            (sequence_id,)
        ).fetchall()
    return {"ok": True, "sequence": dict(seq), "clips": [dict(c) for c in clips]}


@router.post("/sequences/{sequence_id}/activate")
def activate_sequence(sequence_id: int):
    """Bascule is_current sur cette sequence (pour son axe). Toutes les autres
    versions de cet axe passent a is_current=FALSE."""
    with db.get_db() as conn:
        seq = conn.execute(
            "SELECT narrative_axis FROM narrative.sequence WHERE id = ?", (sequence_id,)
        ).fetchone()
        if not seq:
            raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
        conn.execute(
            "UPDATE narrative.sequence SET is_current = FALSE WHERE narrative_axis = ?",
            (seq["narrative_axis"],)
        )
        conn.execute(
            "UPDATE narrative.sequence SET is_current = TRUE WHERE id = ?",
            (sequence_id,)
        )
    return {"ok": True, "sequence_id": sequence_id}


# ============================================================================
# Endpoints utilitaires Sprint 2C : update in-place, validate, archive, etc.
# ============================================================================

class SequencePatch(BaseModel):
    title: Optional[str] = None
    synopsis: Optional[str] = None
    intention: Optional[str] = None
    notes: Optional[str] = None
    act_id: Optional[int] = None
    rating_human: Optional[int] = None


@router.patch("/sequences/{sequence_id}")
def patch_sequence(sequence_id: int, payload: SequencePatch):
    """UPDATE in-place des metadonnees d'une sequence (sans nouvelle version).

    Pour modifs texte simples : title, synopsis, intention, notes, act_id, rating_human.
    Ces modifs ne creent PAS de nouvelle version (Q4 validation Remi).

    Cas special TITRE : si le nouveau titre genere un slug different du
    narrative_axis actuel, on declenche un renommage complet (BDD + fichiers
    sur disque). Comportement valide par Remi : "le titre est aussi le nom
    de fichier, donc il faut que tout soit synchronise".
    """
    # 1. Recuperer la row actuelle pour comparer
    with db.get_db() as conn:
        current = conn.execute(
            "SELECT narrative_axis, title FROM narrative.sequence WHERE id = ?",
            (sequence_id,)
        ).fetchone()
        if not current:
            raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")

    rename_result = None
    # 2. Detecter si le titre change ET si son slug est different de l'axe actuel
    if payload.title is not None and payload.title.strip():
        new_axis = sequence_manager._slugify_axis(payload.title)
        old_axis = current["narrative_axis"]
        if new_axis and new_axis != old_axis:
            try:
                rename_result = sequence_manager.rename_axis(old_axis, new_axis)
            except ValueError as e:
                raise HTTPException(status_code=409, detail=str(e))
            except Exception as e:
                raise HTTPException(status_code=500, detail=f"Rename failed: {e}")

    # 3. UPDATE classique des autres champs (sur le row, narrative_axis deja
    #    mis a jour par rename_axis si applicable)
    fields = []
    values = []
    for k in ('title', 'synopsis', 'intention', 'notes', 'act_id', 'rating_human'):
        v = getattr(payload, k)
        if v is not None:
            fields.append(f"{k} = ?")
            values.append(v)
    if fields:
        fields.append("updated_at = NOW()")
        values.append(sequence_id)
        with db.get_db() as conn:
            conn.execute(
                f"UPDATE narrative.sequence SET {', '.join(fields)} WHERE id = ?",
                tuple(values),
            )

    response = {"ok": True, "sequence_id": sequence_id}
    if rename_result:
        response["renamed"] = rename_result
    return response


@router.post("/sequences/{sequence_id}/validate")
def validate_sequence(sequence_id: int):
    """Bascule status='validated'. Affiche la sequence dans la zone "Mon film"."""
    with db.get_db() as conn:
        row = conn.execute(
            "UPDATE narrative.sequence SET status = 'validated', updated_at = NOW() "
            "WHERE id = ? RETURNING id, status",
            (sequence_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
    return {"ok": True, "sequence_id": sequence_id, "status": "validated"}


@router.post("/sequences/{sequence_id}/unvalidate")
def unvalidate_sequence(sequence_id: int):
    """Annule la validation : status revient a 'populated' (= avait des plans).
    Si status etait 'draft', reste a 'draft'."""
    with db.get_db() as conn:
        seq = conn.execute(
            "SELECT id, status FROM narrative.sequence WHERE id = ?", (sequence_id,)
        ).fetchone()
        if not seq:
            raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
        new_status = 'draft' if seq['status'] == 'draft' else 'populated'
        conn.execute(
            "UPDATE narrative.sequence SET status = ?, updated_at = NOW() WHERE id = ?",
            (new_status, sequence_id)
        )
    return {"ok": True, "sequence_id": sequence_id, "status": new_status}


@router.post("/sequences/{sequence_id}/archive")
def archive_sequence(sequence_id: int):
    """Soft-delete : marque archived_at = NOW(). La sequence reste en BDD mais
    n'apparait plus dans les listes principales (cf zone Archives)."""
    with db.get_db() as conn:
        row = conn.execute(
            "UPDATE narrative.sequence SET archived_at = NOW() "
            "WHERE id = ? AND archived_at IS NULL RETURNING id",
            (sequence_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found or already archived")
    return {"ok": True, "sequence_id": sequence_id, "archived": True}


@router.post("/sequences/{sequence_id}/unarchive")
def unarchive_sequence(sequence_id: int):
    """Restore d'une sequence archivee. archived_at = NULL."""
    with db.get_db() as conn:
        row = conn.execute(
            "UPDATE narrative.sequence SET archived_at = NULL "
            "WHERE id = ? RETURNING id",
            (sequence_id,)
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
    return {"ok": True, "sequence_id": sequence_id, "archived": False}


@router.delete("/sequences/{sequence_id}")
def delete_sequence(sequence_id: int):
    """Hard delete : supprime la row + le fichier .otio + l'archive XML.
    Action destructive, pas de retour en arriere. Si tu veux juste cacher la
    sequence, utiliser /archive."""
    from pathlib import Path as _Path

    with db.get_db() as conn:
        seq = conn.execute(
            "SELECT id, timeline_path, xml_source_path, xml_export_path, narrative_axis "
            "FROM narrative.sequence WHERE id = ?",
            (sequence_id,)
        ).fetchone()
        if not seq:
            raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
        conn.execute("DELETE FROM narrative.sequence WHERE id = ?", (sequence_id,))

    # Nettoyer les fichiers sur disque (best-effort, non bloquant)
    for path_key in ('timeline_path', 'xml_source_path', 'xml_export_path'):
        path = seq.get(path_key)
        if path:
            try:
                _Path(path).unlink(missing_ok=True)
            except Exception as e:
                print(f"[delete_sequence] Failed to remove {path}: {e}")

    return {"ok": True, "sequence_id": sequence_id, "deleted": True}


@router.get("/sequences/{sequence_id}/versions")
def list_versions(sequence_id: int):
    """Retourne toutes les versions du meme axe que la sequence donnee.

    Utilise par la modale Historique (Sprint 2C.2a) : choix de version active +
    rollback (POST /sequences/{id}/activate)."""
    with db.get_db() as conn:
        seq = conn.execute(
            "SELECT narrative_axis FROM narrative.sequence WHERE id = ?", (sequence_id,)
        ).fetchone()
        if not seq:
            raise HTTPException(status_code=404, detail=f"Sequence {sequence_id} not found")
        rows = conn.execute(
            """SELECT id, version_string, major_version, minor_version,
                      parent_sequence_id, is_current, status, created_at,
                      title, notes
               FROM narrative.sequence
               WHERE narrative_axis = ?
               ORDER BY major_version DESC, minor_version DESC""",
            (seq['narrative_axis'],)
        ).fetchall()
    return {"narrative_axis": seq['narrative_axis'], "versions": [dict(r) for r in rows]}


class SequenceOrderUpdate(BaseModel):
    sequence_id: int
    act_id: Optional[int] = None
    order_in_act: Optional[int] = None


@router.post("/sequences/order")
def update_order(payload: list[SequenceOrderUpdate]):
    """Met a jour act_id + order_in_act pour une liste de sequences.

    Utilise par le drag-and-drop de la zone "Mon film" (Sprint 2C.2c) : a chaque
    drop, le frontend envoie la liste des sequences impactees avec leur nouvel
    act_id + order_in_act."""
    with db.get_db() as conn:
        for item in payload:
            conn.execute(
                "UPDATE narrative.sequence SET act_id = ?, order_in_act = ?, updated_at = NOW() "
                "WHERE id = ?",
                (item.act_id, item.order_in_act, item.sequence_id)
            )
    return {"ok": True, "n_updated": len(payload)}


# ============================================================================
# Sprint 4 — endpoints API pour les sous-agents IA narratifs
# ============================================================================

class ClipToAppend(BaseModel):
    track: str = "V1"                   # V1, V2, V3 (video) ou A3 (musique externe)
    source_file_id: int                 # public.files.id du rush a utiliser
    source_tc_in_s: float               # TC in dans le rush original (secondes)
    source_tc_out_s: float              # TC out dans le rush original
    title: str                          # titre narratif court
    synopsis: Optional[str] = None
    intention: Optional[str] = None
    justification: Optional[str] = None     # pourquoi l'IA propose ce plan
    citation_verbatim: Optional[str] = None  # extrait du transcript si pertinent
    rating_ai: Optional[int] = None
    score_composite: Optional[float] = None

    # Tolerance Karpathy (post-Phase 7+1) : les sous-agents IA renvoient parfois
    # rating_ai en float (ex 4.5, moyenne calculee LLM, arrondi imprecis).
    # Pydantic strict rejette en 422 silencieusement et fait perdre 5 min
    # d'investigation a l'agent. On coerce vers int [1-5] automatiquement
    # (le contrat API reste "int", on accepte juste les float en INPUT).
    @field_validator('rating_ai', mode='before')
    @classmethod
    def _coerce_rating_ai(cls, v):
        if v is None:
            return None
        try:
            n = int(round(float(v)))
            return max(1, min(5, n))
        except (TypeError, ValueError):
            return None


class AppendClipsRequest(BaseModel):
    clips: list[ClipToAppend]
    save_mode: str = "ai_minor"         # ai_minor | overwrite (deconseille)


@router.post("/sequences/{sequence_id}/append_clips")
def append_clips(sequence_id: int, payload: AppendClipsRequest):
    """Ajoute des Clips IA en fin de track V1 d'une sequence + cree une nouvelle
    version mineure (incrément minor : v0.1 -> v0.2, v3.1 -> v3.2).

    Sprint Option C (2026-04-25). Refonte complete : abandon de OTIO, manipulation
    XML chirurgicale via narrative_xml_inject. Le XMEML d'archive devient la source
    de verite — on charge l'XML parent, on injecte de nouveaux <clipitem> en fin
    de V1 + paires audio sync, on sauvegarde le XML modifie comme nouvelle version.

    Usage : sous-agents IA narratifs qui peuplent une idee vide ou enrichissent
    une sequence existante.

    Garantie d'invariant : ne MODIFIE ni ne RETIRE aucun clipitem existant.
    Les nouveaux clipitems sont APPENDED a la fin de V1.

    Args:
        sequence_id : id de la version courante a enrichir (sera le parent
                      de la nouvelle version mineure)
        payload : liste de clips a ajouter avec leurs metadonnees narratives

    Returns:
        {ok, new_sequence_id, new_version_string, narrative_axis, title,
         n_added, added_xml_clipitem_ids}
    """
    from datetime import datetime
    from pathlib import Path
    from xml.etree import ElementTree as ET
    from modules.narrative import xml_inject as xinj
    from modules.narrative import sequence_manager

    if not payload.clips:
        raise HTTPException(400, "Aucun clip a ajouter")

    # 1. Lookup parent + heritage metadonnees (cf. import_xml_as_new_version)
    with db.get_db() as conn:
        parent = conn.execute(
            """SELECT id, narrative_axis, version_string, major_version, minor_version,
                      title, synopsis, intention, notes, act_id, status,
                      rating_human, rating_ai, order_in_act, xml_source_path
               FROM narrative.sequence
               WHERE id = ? AND archived_at IS NULL""",
            (sequence_id,)
        ).fetchone()
    if not parent:
        raise HTTPException(404, f"Sequence {sequence_id} introuvable ou archivee")

    axis_slug = parent['narrative_axis']
    new_major = parent['major_version']
    new_minor = parent['minor_version'] + 1
    new_version = f"v{new_major}.{new_minor}"

    # 2. Lookup BDD pour les files (un seul SELECT pour tous)
    file_ids = list({c.source_file_id for c in payload.clips})
    placeholders = ",".join(["?"] * len(file_ids))
    with db.get_db() as conn:
        files = conn.execute(
            f"SELECT id, filename, rel_path, video_fps, video_resolution, "
            f"audio_channels, audio_sample_rate, has_ltc, extract_best_channel, "
            f"duration_s "
            f"FROM public.files WHERE id IN ({placeholders})",
            tuple(file_ids)
        ).fetchall()
    files_by_id = {f['id']: dict(f) for f in files}
    missing = [fid for fid in file_ids if fid not in files_by_id]
    if missing:
        raise HTTPException(404, f"file_ids inconnus : {missing}")

    # 3. Charger le XML parent ou creer un XML minimal (cas idee vide)
    parent_xml_path = parent['xml_source_path']
    if parent_xml_path and Path(parent_xml_path).exists():
        # Cas standard : on charge le XML d'archive et on l'enrichit
        tree = ET.parse(parent_xml_path)
        xml_root = tree.getroot()
    else:
        # Cas idee vide : on construit un XMEML minimal from scratch
        xml_root = xinj.build_minimal_xmeml(
            title=parent['title'] or axis_slug,
            axis=axis_slug,
            version=new_version,
        )

    # 4. Injecter les nouveaux clipitems IA dans le XML
    clips_dicts = [
        {
            'source_file_id':    c.source_file_id,
            'source_tc_in_s':    c.source_tc_in_s,
            'source_tc_out_s':   c.source_tc_out_s,
            'title':             c.title,
            'synopsis':          c.synopsis,
            'intention':         c.intention,
            'justification':     c.justification,
            'citation_verbatim': c.citation_verbatim,
            'rating_ai':         c.rating_ai,
        }
        for c in payload.clips
    ]
    # rushes_root=None active la detection auto du pattern proxy/original
    # (Phase 7.D) : si le XML parent pointe vers /PROXIES/, les nouveaux clips
    # IA pointeront aussi vers les proxies (coherence avec le travail humain).
    injected_xml_ids = xinj.inject_clipitems(
        xml_root, clips_dicts, files_by_id,
        rushes_root=None,
    )

    # 5. Sauvegarder le XML modifie dans xml_archive/
    sequence_manager.XML_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    new_xml_path = sequence_manager.XML_ARCHIVE_DIR / f"{axis_slug}-{new_version}-{ts}.xml"
    ET.ElementTree(xml_root).write(str(new_xml_path), encoding='utf-8', xml_declaration=True)

    # 6. INSERT BDD : nouvelle version mineure, status auto draft -> populated
    new_status = parent['status'] or 'populated'
    if new_status == 'draft':
        new_status = 'populated'  # on vient d'ajouter des clips

    with db.get_db() as conn:
        conn.execute(
            "UPDATE narrative.sequence SET is_current = FALSE WHERE narrative_axis = ?",
            (axis_slug,)
        )
        cursor = conn.execute(
            """
            INSERT INTO narrative.sequence (
                narrative_axis, version_string, major_version, minor_version,
                parent_sequence_id, is_current, status,
                title, synopsis, intention, notes, act_id,
                rating_human, rating_ai, order_in_act,
                timeline_path, xml_source_path
            ) VALUES (?, ?, ?, ?, ?, TRUE, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (
                axis_slug, new_version, new_major, new_minor,
                sequence_id, new_status,
                parent['title'], parent['synopsis'], parent['intention'],
                parent['notes'], parent['act_id'],
                parent['rating_human'], parent['rating_ai'], parent['order_in_act'],
                str(new_xml_path), str(new_xml_path),
            )
        )
        new_seq_id = cursor.fetchone()['id']

    # 7. Parser le XML pour cached_clip (origin='human' par defaut)
    sequence_manager._parse_xml_to_cached_clip_rows(
        str(new_xml_path), new_seq_id,
        default_origin='human', delete_first=True,
    )
    # Re-tagger les clips IA injectes via xml_clipitem_id
    if injected_xml_ids:
        with db.get_db() as conn:
            placeholders_ids = ",".join(["?"] * len(injected_xml_ids))
            conn.execute(
                f"UPDATE narrative.cached_clip SET origin = 'ai' "
                f"WHERE sequence_id = ? AND xml_clipitem_id IN ({placeholders_ids})",
                (new_seq_id, *injected_xml_ids)
            )

    return {
        "ok": True,
        "new_sequence_id": new_seq_id,
        "new_version_string": new_version,
        "narrative_axis": axis_slug,
        "title": parent['title'],
        "n_added": len(injected_xml_ids),
        "added_xml_clipitem_ids": injected_xml_ids,
        # Retro-compat avec l'ancien nom (UI peut afficher au choix)
        "added_uuids": injected_xml_ids,
    }


@router.get("/sequences/{sequence_id}/state_for_ai")
def state_for_ai(sequence_id: int):
    """Retourne le contexte narratif complet d'une sequence pour permettre
    aux sous-agents IA de proposer des plans pertinents.

    Inclus :
      - Metadonnees de la sequence (title, synopsis, intention, axe, version,
        status, act_id) — l'IA en a besoin pour comprendre l'intention
        narrative
      - Plans deja dans la timeline (cached_clip) avec source_file_id +
        TC in/out + titre — pour ne pas dupliquer ni reproposer
      - Stats files disponibles (rushs avec transcripts, speakers, etc.)
        pour donner contexte des ressources

    Usage : narrative-orchestrator appelle cet endpoint en debut de session
    pour comprendre ou il en est avant de deleguer aux sous-agents.
    """
    with db.get_db() as conn:
        seq = conn.execute(
            """SELECT s.id, s.title, s.synopsis, s.intention, s.notes,
                      s.narrative_axis, s.version_string, s.major_version, s.minor_version,
                      s.status, s.act_id, s.rating_human, s.rating_ai,
                      s.timeline_path, s.is_current,
                      a.title AS act_title, a.position AS act_position
               FROM narrative.sequence s
               LEFT JOIN narrative.act a ON a.id = s.act_id
               WHERE s.id = ?""",
            (sequence_id,)
        ).fetchone()
        if not seq:
            raise HTTPException(404, f"Sequence {sequence_id} not found")
        clips = conn.execute(
            """SELECT cc.editmind_clip_id, cc.track_index, cc.timeline_position_s,
                      cc.duration_s, cc.media_type, cc.source_file_id,
                      cc.source_tc_in_s, cc.source_tc_out_s,
                      cc.title, cc.synopsis, cc.justification, cc.citation_verbatim,
                      cc.rating_ai, cc.rating_human, cc.score_composite,
                      f.filename, f.rel_path, f.shoot_date, f.camera
               FROM narrative.cached_clip cc
               LEFT JOIN public.files f ON f.id = cc.source_file_id
               WHERE cc.sequence_id = ?
               ORDER BY cc.track_index, cc.timeline_position_s""",
            (sequence_id,)
        ).fetchall()
        # Stats files (donnees disponibles pour les sous-agents)
        n_files_done = conn.execute(
            "SELECT COUNT(*) AS c FROM public.files WHERE status_index = 'done'"
        ).fetchone()['c']

    used_file_ids = {c['source_file_id'] for c in clips if c['source_file_id']}

    return {
        "sequence": dict(seq),
        "current_clips": [dict(c) for c in clips],
        "current_clips_count": len(clips),
        "used_source_file_ids": sorted(used_file_ids),
        "available_files_summary": {
            "n_files_done": n_files_done,
            "note": "Pour proposer des plans pertinents : utiliser narrative-text-finder "
                    "pour chercher dans les transcripts (Whisper/Gladia), narrative-speaker-"
                    "identifier pour identifier les locuteurs, narrative-gps-analyst pour la "
                    "co-presence, etc. Eviter de proposer un source_file_id deja dans "
                    "used_source_file_ids (ou alors avec un TC clairement different).",
        },
    }


@router.get("/archived-sequences")
def list_archived():
    """Liste les sequences archivees (modale Archives)."""
    with db.get_db() as conn:
        rows = conn.execute(
            """SELECT id, narrative_axis, version_string, status, title,
                      archived_at, created_at
               FROM narrative.sequence
               WHERE archived_at IS NOT NULL
               ORDER BY archived_at DESC"""
        ).fetchall()
    return {"sequences": [dict(r) for r in rows]}


@router.get("/stats")
def narrative_stats():
    """Compteurs d'en-tete pour la page narratif.

    Voir docstring de module pour le detail du portage (endpoint source
    casse — narrative.block_arc droppee — reecrit sur les tables vivantes).
    Perimetre des compteurs par statut/plans : sequences is_current non
    archivees (= la liste "Mes sequences" par defaut de GET /sequences).
    sequences_archived couvre tous les axes/versions archives (meme
    perimetre que GET /archived-sequences).
    """
    with db.get_db() as conn:
        row = conn.execute(
            """SELECT
                   COUNT(*) FILTER (WHERE status = 'draft')     AS sequences_draft,
                   COUNT(*) FILTER (WHERE status = 'populated') AS sequences_populated,
                   COUNT(*) FILTER (WHERE status = 'validated') AS sequences_validated,
                   COUNT(*)                                     AS sequences_total
               FROM narrative.sequence
               WHERE is_current = TRUE AND archived_at IS NULL"""
        ).fetchone()
        archived = conn.execute(
            "SELECT COUNT(*) AS c FROM narrative.sequence WHERE archived_at IS NOT NULL"
        ).fetchone()
        acts = conn.execute("SELECT COUNT(*) AS c FROM narrative.act").fetchone()
        clips = conn.execute(
            """SELECT COUNT(*) AS c
               FROM narrative.cached_clip cc
               JOIN narrative.sequence s ON s.id = cc.sequence_id
               WHERE s.is_current = TRUE AND s.archived_at IS NULL"""
        ).fetchone()

    result = dict(row)
    result["sequences_archived"] = archived["c"]
    result["acts"] = acts["c"]
    result["clips_cached"] = clips["c"]
    return result


# ============================================================================
# Pydantic models — arcs / actes (portes depuis narrative_api.py)
# ============================================================================

class ArcCreate(BaseModel):
    title: str
    description: Optional[str] = None
    arc_type: str  # participant / thematic / emotional
    person_id: Optional[int] = None


class ActCreate(BaseModel):
    position: Optional[int] = None
    title: str
    description: Optional[str] = None


class ActUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    position: Optional[int] = None


# ============================================================================
# Endpoints — arcs narratifs (portes depuis narrative_api.py)
# ============================================================================

@router.get("/arcs")
def list_arcs():
    """Liste tous les arcs narratifs.

    CORRECTIF (audit_archive/2_AUDIT.md §B) : la requete source
    comptait via un sous-SELECT sur narrative.block_arc, table droppee par la
    migration 026 (endpoint casse cote LRT). Aucune table de liaison
    equivalente n'existe dans le schema narrative actuel — ni cached_clip, ni
    sequence, n'ont de colonne de rattachement vers narrative_arc. n_blocks
    est donc fige a 0 en attendant qu'un mecanisme de liaison arc<->clip soit
    redefini pour EditMind (a trancher separement, hors perimetre de ce
    portage).
    """
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT a.id, a.title, a.description, a.arc_type, a.person_id, a.allan_revelation_level,
                   p.name AS person_name,
                   0 AS n_blocks
            FROM narrative.narrative_arc a
            LEFT JOIN public.persons p ON p.id = a.person_id
            WHERE a.deleted_at IS NULL
            ORDER BY a.arc_type, a.title
        """).fetchall()
    arcs = [dict(r) for r in rows]
    return {"arcs": arcs}


@router.post("/arcs")
def create_arc(payload: ArcCreate):
    """Créer un arc narratif."""
    if payload.arc_type not in ("participant", "thematic", "emotional"):
        raise HTTPException(status_code=400, detail="invalid arc_type")
    with db.get_db() as conn:
        row = conn.execute(
            "INSERT INTO narrative.narrative_arc (title, description, arc_type, person_id) "
            "VALUES (?, ?, ?, ?) RETURNING id",
            (payload.title, payload.description, payload.arc_type, payload.person_id),
        ).fetchone()
    return {"id": row["id"], "ok": True}


# ============================================================================
# Endpoints — actes (portes depuis narrative_api.py)
# ============================================================================

@router.get("/acts")
def list_acts():
    """Liste tous les actes ordonnes par position. v6.0 : compte les sequences
    populated/validated non archivees dans chaque acte."""
    with db.get_db() as conn:
        rows = conn.execute("""
            SELECT a.id, a.position, a.title, a.description,
                   (SELECT COUNT(*) FROM narrative.sequence s
                    WHERE s.act_id = a.id AND s.archived_at IS NULL) AS n_sequences
            FROM narrative.act a
            ORDER BY a.position
        """).fetchall()
    acts = [dict(r) for r in rows]
    return {"acts": acts}


@router.post("/acts")
def create_act(payload: ActCreate):
    """Créer un nouvel acte. Si position non fournie, placé à la fin."""
    with db.get_db() as conn:
        if payload.position is None:
            max_row = conn.execute("SELECT COALESCE(MAX(position), 0) AS mx FROM narrative.act").fetchone()
            pos = (max_row["mx"] or 0) + 1
        else:
            pos = payload.position
            # Décaler les actes suivants
            conn.execute("UPDATE narrative.act SET position = position + 1 WHERE position >= ?", (pos,))
        row = conn.execute(
            "INSERT INTO narrative.act (position, title, description) VALUES (?, ?, ?) RETURNING id",
            (pos, payload.title, payload.description),
        ).fetchone()
    return {"id": row["id"], "position": pos, "ok": True}


@router.patch("/acts/{act_id}")
def update_act(act_id: int, payload: ActUpdate):
    with db.get_db() as conn:
        if payload.title is not None:
            conn.execute("UPDATE narrative.act SET title = ? WHERE id = ?", (payload.title, act_id))
        if payload.description is not None:
            conn.execute("UPDATE narrative.act SET description = ? WHERE id = ?", (payload.description, act_id))
        if payload.position is not None:
            conn.execute("UPDATE narrative.act SET position = ? WHERE id = ?", (payload.position, act_id))
    return {"ok": True}


@router.delete("/acts/{act_id}")
def delete_act(act_id: int):
    """Supprime un acte. Les séquences liées ont act_id mis à NULL (acte non défini)."""
    with db.get_db() as conn:
        # Vérifier qu'il reste au moins un acte
        count = conn.execute("SELECT COUNT(*) AS c FROM narrative.act").fetchone()
        if count["c"] <= 1:
            raise HTTPException(status_code=400, detail="Can't delete the last act")
        conn.execute("DELETE FROM narrative.act WHERE id = ?", (act_id,))
    return {"ok": True}
