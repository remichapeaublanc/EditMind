"""sequence_manager — orchestration BDD <-> XMEML pour les sequences narratives.

Option C XMEML chirurgical (validee 2026-04-25, cf. audit_archive/
2_AUDIT.md §B). Le fichier XML d'archive sur disque (xml_source_path) est la
source de verite, la BDD `narrative.cached_clip` est un cache reconstruit a
chaque parse. OpenTimelineIO n'est plus une dependance : ni importe, ni lu,
ni ecrit par ce module (portage Jalon 2 — les anciennes fonctions OTIO
load_timeline/save_timeline/_get_clip_uuid/_detect_media_type/
inject_editmind_metadata/regenerate_cache, deja retirees du corps du fichier
source lors du cleanup Phase 5B du 2026-04-26, n'ont pas ete portees : seul
un commentaire d'en-tete perime les mentionnait encore comme "code mort",
corrige ici).

Versionning :
  v0.1            idee pure cree par l'humain (synopsis seul)
  v0.2, v0.3      modifs IA (ajout de plans) -> minor +1
  v1.1            1er upload XML par l'humain -> MAJOR +1, minor=1
  v1.2, v1.3      modifs IA apres v1.1
  v2.1            nouvel upload XML humain
  ...

5 fonctions publiques :
  - rename_axis(old_axis, new_axis) -> dict
  - create_idea(axis, title, synopsis, ...) -> sequence_id
  - preview_xml_import(xml_content) -> dict
  - import_xml_as_new_version(xml_content, target_sequence_id=None) -> dict
  - export_to_xmeml(sequence_id, *, mode, rushes_root, proxy_root, use_proxy) -> (xml, filename)
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime
from pathlib import Path
from typing import Literal
from xml.etree import ElementTree as ET

from core import db


# Racine sur disque (host: /mnt/system/appdata/EditMind_v0/data, container: /data)
SEQUENCES_DIR = Path("/data/narrative/sequences")
XML_ARCHIVE_DIR = Path("/data/narrative/xml_archive")
# Option C (Sprint refonte 2026-04-25) : dossier IMMUTABLE pour les XML brut
# uploades par Remi avant toute manipulation. La copie de travail (qui peut etre
# modifiee par append_clips) vit dans XML_ARCHIVE_DIR. L'original brut sert de
# safety net si la copie de travail est corrompue.
ORIGINAL_UPLOADS_DIR = Path("/data/narrative/original_uploads")


# ============================================================================
# Helpers internes
# ============================================================================

def _slugify_axis(name: str) -> str:
    """Normalise un nom de sequence en slug filesystem-safe (devient un nom
    de fichier .otio + .xml, donc ASCII strict).

    Etapes :
      1. Retire le suffixe version `-v{N}.{M}` (case-insensitive) en bout de nom
      2. Normalise les accents (NFD : "é" -> "e")
      3. Retire les caracteres non-ASCII (emojis, symboles)
      4. Remplace les non-alphanum par tiret, lowercase, strip tirets bordure

    Exemples :
      'Nicolas-depart-v0.8'    -> 'nicolas-depart'
      'Départ Nicolas'         -> 'depart-nicolas'
      'L''Adieu au fils 🎬'   -> 'l-adieu-au-fils'
      'Acte 1: Préparation !'  -> 'acte-1-preparation'
    """
    import unicodedata
    # 1) Retirer suffixe version
    s = re.sub(r'[-_]v\d+\.\d+$', '', name, flags=re.IGNORECASE)
    # 2) Normaliser les accents (decompose puis drop combining marks)
    s = unicodedata.normalize('NFD', s)
    s = ''.join(c for c in s if not unicodedata.combining(c))
    # 3) Drop tout ce qui n'est pas ASCII basique (emojis, hieroglyphes, etc.)
    s = s.encode('ascii', 'ignore').decode('ascii')
    # 4) Non-alphanum -> tiret + lowercase + strip
    s = re.sub(r'[^a-zA-Z0-9]+', '-', s).strip('-').lower()
    return s or 'untitled'


def rename_axis(old_axis: str, new_axis: str) -> dict:
    """Renomme un axe narratif partout : BDD + fichiers .otio + archives .xml.

    Atomicite best-effort :
      1. Verifier que new_axis n'existe pas deja (sinon conflit)
      2. Renommer le dossier sequences/{old_axis}/ -> sequences/{new_axis}/
      3. Renommer chaque archive XML qui commence par {old_axis}-
      4. Update narrative.sequence : narrative_axis + timeline_path + xml_source_path
      5. En cas d'erreur a une etape, on log mais on tente de continuer
         (le serveur peut etre dans un etat semi-renomme — diagnostiquable)

    Returns:
        dict avec narrative_axis, n_sequences_updated, files_renamed.

    Raises:
        ValueError si new_axis existe deja sur un autre axe (conflit).
    """
    if old_axis == new_axis:
        return {"narrative_axis": new_axis, "n_sequences_updated": 0, "files_renamed": [], "no_op": True}

    with db.get_db() as conn:
        # 1. Conflit ?
        existing = conn.execute(
            "SELECT 1 FROM narrative.sequence WHERE narrative_axis = ? LIMIT 1",
            (new_axis,)
        ).fetchone()
        if existing:
            raise ValueError(
                f"L'axe '{new_axis}' existe deja en BDD. "
                "Archive d'abord l'axe existant ou choisis un autre titre."
            )

        # Lister les sequences a renommer
        rows = conn.execute(
            "SELECT id, version_string, timeline_path, xml_source_path, xml_export_path "
            "FROM narrative.sequence WHERE narrative_axis = ?",
            (old_axis,)
        ).fetchall()
        if not rows:
            raise ValueError(f"Aucune sequence trouvee avec narrative_axis='{old_axis}'")

    files_renamed = []
    files_failed = []

    # 2. Renommer le dossier .otio
    old_dir = SEQUENCES_DIR / old_axis
    new_dir = SEQUENCES_DIR / new_axis
    if old_dir.exists() and old_dir.is_dir():
        try:
            old_dir.rename(new_dir)
            files_renamed.append(f"dir: {old_dir} -> {new_dir}")
        except Exception as e:
            files_failed.append(f"dir rename failed: {e}")

    # 3. Renommer les archives XML qui commencent par {old_axis}-
    if XML_ARCHIVE_DIR.exists():
        for f in XML_ARCHIVE_DIR.iterdir():
            if f.name.startswith(f"{old_axis}-"):
                new_name = f.name.replace(f"{old_axis}-", f"{new_axis}-", 1)
                try:
                    new_path = XML_ARCHIVE_DIR / new_name
                    f.rename(new_path)
                    files_renamed.append(f"xml: {f.name} -> {new_name}")
                except Exception as e:
                    files_failed.append(f"xml rename {f.name} failed: {e}")

    # 4. Update BDD : axis + paths
    with db.get_db() as conn:
        for row in rows:
            new_timeline_path = (str(row["timeline_path"]).replace(f"/{old_axis}/", f"/{new_axis}/")
                                 if row["timeline_path"] else None)
            new_xml_source_path = (str(row["xml_source_path"]).replace(f"/{old_axis}-", f"/{new_axis}-")
                                   if row["xml_source_path"] else None)
            new_xml_export_path = (str(row["xml_export_path"]).replace(f"/{old_axis}-", f"/{new_axis}-")
                                   if row["xml_export_path"] else None)
            conn.execute(
                "UPDATE narrative.sequence SET narrative_axis = ?, "
                "timeline_path = ?, xml_source_path = ?, xml_export_path = ?, "
                "updated_at = NOW() WHERE id = ?",
                (new_axis, new_timeline_path, new_xml_source_path, new_xml_export_path, row["id"])
            )

    return {
        "old_axis": old_axis,
        "new_axis": new_axis,
        "n_sequences_updated": len(rows),
        "files_renamed": files_renamed,
        "files_failed": files_failed,
    }


def _next_version(parent_id: int | None, mode: Literal['ai_minor', 'human_major']) -> tuple[int, int, str]:
    """Calcule la prochaine version selon le mode.

    - 'ai_minor'    : (parent.major, parent.minor + 1)
    - 'human_major' : (parent.major + 1, 1)

    Si parent_id is None : (1, 1) pour human_major, (0, 1) pour ai_minor (cas idee vierge).
    """
    if parent_id is None:
        return (1, 1, 'v1.1') if mode == 'human_major' else (0, 1, 'v0.1')

    with db.get_db() as conn:
        parent = conn.execute(
            "SELECT major_version, minor_version FROM narrative.sequence WHERE id = ?",
            (parent_id,)
        ).fetchone()
    if not parent:
        raise ValueError(f"Parent sequence {parent_id} not found")

    if mode == 'ai_minor':
        major, minor = parent['major_version'], parent['minor_version'] + 1
    elif mode == 'human_major':
        major, minor = parent['major_version'] + 1, 1
    else:
        raise ValueError(f"Invalid mode: {mode}")

    return major, minor, f'v{major}.{minor}'


def create_idea(
    narrative_axis: str,
    title: str,
    synopsis: str = '',
    intention: str = '',
    act_id: int | None = None,
    notes: str = '',
) -> int:
    """Cree une idee v0.1 : row BDD draft + .otio vide sur disque.

    Gestion des conflits sur narrative_axis (deux strategies) :

    1. **Reutilisation** : si une idee vide deja non-archivee existe pour cet
       axe (status='draft', 0 clips, non archivee), on UPDATE ses metadonnees
       au lieu d'INSERT. Pragmatique pour le cas ou Remi recree la meme idee
       apres avoir archive ses versions ulterieures (cas typique : "Depart
       Federico" recree apres archivage de v0.2).

    2. **Auto-suffix** : sinon, l'axe est suffixe avec -2, -3... pour eviter
       la collision sur la contrainte unique (narrative_axis, version_string).
       Ex : "depart-federico" existe et a des clips -> nouvelle idee creee
       sur "depart-federico-2". L'utilisateur peut renommer apres dans l'UI.

    Returns:
        sequence_id de la nouvelle row (ou de la row reutilisee).
    """
    base_slug = _slugify_axis(narrative_axis)
    version_string = 'v0.1'

    # 1) Tenter de reutiliser une idee vide existante.
    # Conditions strictes (toutes obligatoires) :
    #   a) v0.1 sur cet axe est en status='draft' et sans clip
    #   b) v0.1 n'est pas archivee
    #   c) v0.1 est la SEULE version active (non archivee) de l'axe
    #      -> evite d'ecraser le current d'une v0.2/v1.1 existante par accident
    with db.get_db() as conn:
        # Compter toutes les versions actives (non archivees) de l'axe
        n_active = conn.execute(
            """SELECT COUNT(*) AS n FROM narrative.sequence
               WHERE narrative_axis = ? AND archived_at IS NULL""",
            (base_slug,)
        ).fetchone()
        only_one_active = (n_active['n'] == 1)
        reusable = None
        if only_one_active:
            reusable = conn.execute(
                """SELECT s.id, s.timeline_path
                   FROM narrative.sequence s
                   WHERE s.narrative_axis = ?
                     AND s.version_string = 'v0.1'
                     AND s.status = 'draft'
                     AND s.archived_at IS NULL
                     AND NOT EXISTS (
                       SELECT 1 FROM narrative.cached_clip cc
                       WHERE cc.sequence_id = s.id
                     )
                   LIMIT 1""",
                (base_slug,)
            ).fetchone()

    if reusable:
        # Reutilisation : UPDATE metadonnees + activate is_current
        with db.get_db() as conn:
            conn.execute(
                "UPDATE narrative.sequence SET is_current = FALSE WHERE narrative_axis = ?",
                (base_slug,)
            )
            conn.execute(
                """UPDATE narrative.sequence
                   SET title = ?, synopsis = ?, intention = ?, notes = ?,
                       act_id = ?, is_current = TRUE, updated_at = NOW()
                   WHERE id = ?""",
                (title, synopsis, intention, notes, act_id, reusable['id'])
            )
        return reusable['id']

    # 2) Auto-suffix si l'axe existe deja avec d'autres versions/contenus
    axis_slug = base_slug
    suffix = 1
    while True:
        with db.get_db() as conn:
            conflict = conn.execute(
                "SELECT 1 FROM narrative.sequence WHERE narrative_axis = ? LIMIT 1",
                (axis_slug,)
            ).fetchone()
        if not conflict:
            break
        suffix += 1
        axis_slug = f"{base_slug}-{suffix}"

    # Phase 5 cleanup (2026-04-26) : on ne cree plus de fichier .otio sidecar.
    # timeline_path reste en BDD pour retrocompat schema (nullable depuis migration
    # 028) mais on stocke NULL desormais. La source de verite du montage est
    # xml_source_path (Option C XMEML chirurgical).

    # INSERT BDD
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
                timeline_path
            ) VALUES (?, ?, 0, 1, NULL, TRUE, 'draft', ?, ?, ?, ?, ?, ?)
            RETURNING id
            """,
            (axis_slug, version_string, title, synopsis, intention, notes, act_id, None)
        )
        new_id = cursor.fetchone()['id']
    return new_id


def _extract_relpath_from_target_url(target_url: str | None) -> str | None:
    """Extrait le rel_path d'un target_url XMEML pour lookup dans public.files.

    Cas geres :
      - file://localhost/Volumes/TEMP/DEMO-SHOOT/{rel_path}  (rush original)
      - file://localhost/.../PROXIES/{rel_path...}_proxy.mp4             (proxy Premiere)
      - file://.../RUSHES/.../{rel_path}                                  (autres roots)

    Le proxy est detecte via le suffixe `_proxy.mp4`/_proxy.MP4 sur le filename.
    Dans ce cas on retourne juste le filename original (sans _proxy) pour
    que le lookup _resolve_file_ids_from_relpaths puisse fallback sur filename.

    Retourne None si on ne sait pas extraire.
    """
    if not target_url:
        return None
    # 1) URL-decode (%20 -> espace, %C3%A9 -> e accent, etc.)
    from urllib.parse import unquote
    url = unquote(target_url)
    # 2) Strip protocol
    url = url.replace('file://localhost', '').replace('file://', '')
    # 3) Cas proxy : recuperer le filename original sans _proxy
    #    (le lookup batch fait un fallback sur public.files.filename si rel_path
    #    exact ne matche pas)
    filename = url.rsplit('/', 1)[1] if '/' in url else url
    if filename.lower().endswith('_proxy.mp4'):
        # Restituer filename original : DJI_xxx_proxy.mp4 -> DJI_xxx.MP4
        # On garde la casse .MP4 (uppercase) car les rushs DJI ACTION 6 sont en .MP4
        base = filename[:-len('_proxy.mp4')]  # retire _proxy.mp4
        # Le proxy est .mp4 mais le rush original peut etre .MP4 ou .mp4
        # On essaye d'abord .MP4, le fallback filename gere les deux casses
        return base + '.MP4'
    # 4) Cas DEMO-SHOOT racine (path contient le marker)
    marker = '/DEMO-SHOOT/'
    if marker in url:
        return url.split(marker, 1)[1]
    # 5) Fallback : retourner le filename brut (lookup tentera matching par filename)
    return filename


def _resolve_file_ids_from_relpaths(rel_paths: set[str]) -> dict[str, int]:
    """Lookup batch en BDD : rel_path -> file_id. Cherche aussi par filename
    en fallback si rel_path exact ne matche pas (cas import XML d'autres systemes).
    """
    if not rel_paths:
        return {}
    # 1. Match exact sur rel_path
    placeholders = ",".join(["?"] * len(rel_paths))
    with db.get_db() as conn:
        rows = conn.execute(
            f"SELECT id, rel_path, filename FROM public.files WHERE rel_path IN ({placeholders})",
            tuple(rel_paths)
        ).fetchall()
    by_relpath = {r['rel_path']: r['id'] for r in rows}
    # 2. Pour les rel_paths non resolus, fallback sur filename
    missing = [rp for rp in rel_paths if rp not in by_relpath]
    if missing:
        filenames = {rp.rsplit('/', 1)[-1] for rp in missing}
        if filenames:
            placeholders2 = ",".join(["?"] * len(filenames))
            with db.get_db() as conn:
                rows2 = conn.execute(
                    f"SELECT id, filename FROM public.files WHERE filename IN ({placeholders2})",
                    tuple(filenames)
                ).fetchall()
            by_filename = {r['filename']: r['id'] for r in rows2}
            for rp in missing:
                fn = rp.rsplit('/', 1)[-1]
                if fn in by_filename:
                    by_relpath[rp] = by_filename[fn]
    return by_relpath


# ============================================================================
# Option C (Sprint refonte 2026-04-25) : parser XML -> narrative.cached_clip
# ============================================================================
#
# Cette fonction remplace `regenerate_cache` qui dependait de OTIO. Elle parse
# directement le XMEML (xml.etree.ElementTree) et insere des rows dans
# narrative.cached_clip. La BDD devient une projection lecture-rapide du XML
# d'archive (source de verite). Conventions :
#  - Chaque <clipitem> sur une track Video genere 1 row cached_clip
#  - Les <clipitem> sur tracks Audio sont SKIPPES (ils sont la sync
#    correspondante des clipitems Video, pas des entites narratives autonomes)
#  - Les <generatoritem> (NOIR Color, titres GraphicAndType) generent aussi
#    des rows mais avec source_file_id NULL et media_type approprie
#  - Audio externe (musiques) sur track Audio sans clipitem video correspondant
#    est detecte via classification du pathurl (cf. _classify_file_for_bin).
#
# La fonction est idempotente sur la sequence cible : DELETE FROM cached_clip
# WHERE sequence_id=X avant les INSERT. Sauf si insert_only=True (cas Phase 3
# append_clips qui INSERT seulement les nouveaux clips IA en preservant les
# rows humains existants — pas pertinent ici car a l'import on tabula rasa).

def _detect_clipitem_media_type(clipitem_el) -> str:
    """Determine media_type d'un <clipitem> ou <generatoritem> XMEML."""
    # Si c'est un generatoritem
    if clipitem_el.tag == 'generatoritem':
        # Chercher l'<effect><effectid>...</effectid></effect>
        eff = clipitem_el.find('.//effect/effectid')
        if eff is not None and eff.text:
            eid = eff.text.lower()
            if 'color' in eid:
                return 'black'
            if 'graphicandtype' in eid or 'title' in eid:
                return 'title'
        return 'other'
    # Si c'est un clipitem avec un <file><pathurl>
    f = clipitem_el.find('file')
    if f is not None:
        pu = f.find('pathurl')
        url = (pu.text or '').lower() if pu is not None else ''
        if url.endswith(('.mp3', '.wav', '.m4a', '.flac', '.aiff', '.ogg')):
            return 'music'
        if '/rushes/' in url or '/proxies/' in url:
            return 'rush'
        # cas pas clair (image, autre)
        return 'other'
    return 'other'


def _frames_to_seconds(frames: int, timebase: int, ntsc: bool) -> float:
    """Convertit frames -> secondes en tenant compte de la base NTSC."""
    if ntsc:
        # Cadence reelle = timebase * 1000/1001
        return frames * 1001.0 / (timebase * 1000.0)
    return frames / float(timebase)


def _parse_xml_to_cached_clip_rows(
    xml_path: str,
    sequence_id: int,
    *,
    default_origin: str = 'human',
    delete_first: bool = True,
) -> int:
    """Parse un XMEML et INSERT des rows dans narrative.cached_clip.

    Args:
        xml_path: chemin du XML a parser (xml_source_path de la sequence).
        sequence_id: id BDD de la sequence cible.
        default_origin: 'human' ou 'ai' pour tagger les clips inseres.
        delete_first: si True (cas import humain tabula rasa), DELETE existing
            rows avant. Si False (cas append IA), juste INSERT des nouveaux.

    Returns:
        Nombre de rows inserees.
    """
    import xml.etree.ElementTree as ET
    tree = ET.parse(xml_path)
    root = tree.getroot()

    # Trouver l'element <sequence> (peut etre top-level ou sous <project>/<children>)
    seq_el = root.find('.//sequence')
    if seq_el is None:
        return 0

    # Timebase de la sequence (pour conversion frames -> secondes)
    seq_rate = seq_el.find('rate')
    seq_timebase = int(seq_rate.findtext('timebase', '25')) if seq_rate is not None else 25
    seq_ntsc = (seq_rate.findtext('ntsc', 'FALSE').upper() == 'TRUE') if seq_rate is not None else False

    # Pre-collecter les rel_paths pour resolution batch file_id
    target_urls: set[str] = set()
    file_pathurls: dict[str, str] = {}  # file id XML -> pathurl
    for f in root.iter('file'):
        fid = f.get('id')
        pu = f.find('pathurl')
        if fid and pu is not None and pu.text:
            file_pathurls[fid] = pu.text
            rp = _extract_relpath_from_target_url(pu.text)
            if rp:
                target_urls.add(rp)
    relpath_to_fileid = _resolve_file_ids_from_relpaths(target_urls)

    rows_to_insert: list[dict] = []

    # Iterer les tracks Video uniquement (les tracks Audio sont des miroirs sync)
    media = seq_el.find('media')
    if media is None:
        return 0
    video = media.find('video')
    if video is None:
        return 0

    track_idx = 0
    for track_el in video.findall('track'):
        track_idx += 1
        track_index = f"V{track_idx}"
        for child in track_el:
            if child.tag not in ('clipitem', 'generatoritem'):
                continue
            ci = child
            ci_id = ci.get('id') or ''
            name = ci.findtext('name') or ''
            start_f = int(ci.findtext('start', '0') or '0')
            end_f = int(ci.findtext('end', '0') or '0')
            in_f = int(ci.findtext('in', '0') or '0')
            out_f = int(ci.findtext('out', '0') or '0')

            # Conversions frames -> secondes
            timeline_pos = _frames_to_seconds(max(0, start_f), seq_timebase, seq_ntsc)
            duration_seq = _frames_to_seconds(max(0, end_f - start_f), seq_timebase, seq_ntsc)

            # Pour les clipitems rush, source_tc en secondes via in/out + rate du file
            source_tc_in = source_tc_out = None
            f_el = ci.find('file')
            source_file_id = None
            is_external = False
            if f_el is not None:
                fid = f_el.get('id') or ''
                pu_text = file_pathurls.get(fid, '')
                # Lire la base de temps du fichier source si dispo (sinon timebase seq)
                src_rate = f_el.find('rate')
                if src_rate is not None:
                    src_tb = int(src_rate.findtext('timebase', str(seq_timebase)) or seq_timebase)
                    src_ntsc = (src_rate.findtext('ntsc', 'FALSE').upper() == 'TRUE')
                else:
                    src_tb, src_ntsc = seq_timebase, seq_ntsc
                source_tc_in = _frames_to_seconds(max(0, in_f), src_tb, src_ntsc)
                source_tc_out = _frames_to_seconds(max(0, out_f), src_tb, src_ntsc)
                # Resoudre source_file_id depuis pathurl
                if pu_text:
                    rp = _extract_relpath_from_target_url(pu_text)
                    if rp:
                        source_file_id = relpath_to_fileid.get(rp)
                        if source_file_id is None:
                            # Pathurl present mais pas dans public.files -> rush externe
                            is_external = True

            media_type = _detect_clipitem_media_type(ci)

            rows_to_insert.append({
                'sequence_id': sequence_id,
                'editmind_clip_id': str(uuid.uuid4()),
                'track_index': track_index,
                'timeline_position_s': timeline_pos,
                'duration_s': duration_seq,
                'media_type': media_type,
                'source_file_id': source_file_id,
                'source_tc_in_s': source_tc_in,
                'source_tc_out_s': source_tc_out,
                'title': name,
                'origin': default_origin,
                'xml_clipitem_id': ci_id,
                'is_external_media': is_external,
            })

    # Iterer les tracks Audio pour detecter les musiques externes (audio sans
    # video sync correspondant). Heuristique : audio dont le file n'est pas
    # un rush (pathurl ne contient pas /RUSHES/ ou /PROXIES/).
    #
    # Phase 7+1.C : Premiere "explose" les fichiers stereo en 2 clipitems
    # distincts sur 2 tracks audio (A2 = canal L, A3 = canal R), avec le meme
    # <file id>. Pour eviter d'afficher la musique 2 fois dans l'UI EditMind,
    # on dedupliqe : 1 seule row cached_clip par (file_xml_id, start, end).
    # On garde la 1ere occurrence (track A2 typiquement). Le XML reste tel
    # quel a l'export (Premiere a besoin des 2 clipitems pour la stereo).
    seen_external_keys: set[tuple] = set()
    audio = media.find('audio')
    if audio is not None:
        a_track_idx = 0
        for track_el in audio.findall('track'):
            a_track_idx += 1
            track_index = f"A{a_track_idx}"
            for ci in track_el.findall('clipitem'):
                f_el = ci.find('file')
                if f_el is None:
                    continue
                fid = f_el.get('id') or ''
                pu_text = file_pathurls.get(fid, '')
                pu_lower = pu_text.lower()
                # Skip les rushs (deja gere via tracks video)
                if '/rushes/' in pu_lower or '/proxies/' in pu_lower or fid in {
                    r['xml_clipitem_id'] for r in rows_to_insert if r.get('xml_clipitem_id')
                }:
                    continue
                # Audio externe (musique, voice over, etc.)
                ci_id = ci.get('id') or ''
                name = ci.findtext('name') or ''
                start_f = int(ci.findtext('start', '0') or '0')
                end_f = int(ci.findtext('end', '0') or '0')
                in_f = int(ci.findtext('in', '0') or '0')
                out_f = int(ci.findtext('out', '0') or '0')

                # Phase 7+1.C : dedup stereo "exploded" par (fid, start, end)
                dedup_key = (fid, start_f, end_f)
                if dedup_key in seen_external_keys:
                    continue
                seen_external_keys.add(dedup_key)

                timeline_pos = _frames_to_seconds(max(0, start_f), seq_timebase, seq_ntsc)
                duration_seq = _frames_to_seconds(max(0, end_f - start_f), seq_timebase, seq_ntsc)
                media_type = _detect_clipitem_media_type(ci)
                if media_type not in ('music', 'other'):
                    media_type = 'music'
                rows_to_insert.append({
                    'sequence_id': sequence_id,
                    'editmind_clip_id': str(uuid.uuid4()),
                    'track_index': track_index,
                    'timeline_position_s': timeline_pos,
                    'duration_s': duration_seq,
                    'media_type': media_type,
                    'source_file_id': None,
                    'source_tc_in_s': _frames_to_seconds(max(0, in_f), seq_timebase, seq_ntsc),
                    'source_tc_out_s': _frames_to_seconds(max(0, out_f), seq_timebase, seq_ntsc),
                    'title': name,
                    'origin': default_origin,
                    'xml_clipitem_id': ci_id,
                    'is_external_media': True,  # par definition (pas de file_id BDD)
                })

    # INSERT BDD
    with db.get_db() as conn:
        if delete_first:
            conn.execute("DELETE FROM narrative.cached_clip WHERE sequence_id = ?", (sequence_id,))
        for r in rows_to_insert:
            conn.execute(
                """
                INSERT INTO narrative.cached_clip (
                    sequence_id, editmind_clip_id, track_index,
                    timeline_position_s, duration_s, media_type,
                    source_file_id, source_tc_in_s, source_tc_out_s,
                    title, origin, xml_clipitem_id, is_external_media
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    r['sequence_id'], r['editmind_clip_id'], r['track_index'],
                    r['timeline_position_s'], r['duration_s'], r['media_type'],
                    r['source_file_id'], r['source_tc_in_s'], r['source_tc_out_s'],
                    r['title'], r['origin'], r['xml_clipitem_id'], r['is_external_media'],
                )
            )

    return len(rows_to_insert)


def preview_xml_import(xml_content: bytes) -> dict:
    """Analyse un XML uploade SANS rien creer en BDD ni sur disque.

    Returns dict avec :
      sequence_name : nom de la sequence dans le XML (titre humain)
      detected_axis : slug calcule depuis sequence_name
      match_in_db   : {id, title, version_string, n_versions} si l'axe matche
                      une sequence is_current existante, sinon None
      existing_axes : [{id, narrative_axis, title, version_string}, ...] —
                      tous les axes is_current actifs (pour dropdown choix)
    """
    root = ET.fromstring(xml_content)
    seq_el = root.find('.//sequence')
    if seq_el is None:
        raise ValueError("XML invalide : pas de <sequence> trouvee")
    seq_name = seq_el.findtext('name') or 'untitled'
    axis_slug = _slugify_axis(seq_name)

    with db.get_db() as conn:
        match = conn.execute(
            """SELECT s.id, s.title, s.version_string, s.major_version, s.minor_version,
                      (SELECT COUNT(*) FROM narrative.sequence s2
                       WHERE s2.narrative_axis = s.narrative_axis) AS n_versions
               FROM narrative.sequence s
               WHERE s.narrative_axis = ? AND s.is_current = TRUE
                     AND s.archived_at IS NULL""",
            (axis_slug,)
        ).fetchone()
        existing_rows = conn.execute(
            """SELECT id, narrative_axis, title, version_string
               FROM narrative.sequence
               WHERE is_current = TRUE AND archived_at IS NULL
               ORDER BY narrative_axis"""
        ).fetchall()

    return {
        "sequence_name": seq_name,
        "detected_axis": axis_slug,
        "match_in_db": dict(match) if match else None,
        "existing_axes": [dict(r) for r in existing_rows],
    }


def import_xml_as_new_version(xml_content: bytes, target_sequence_id: int | None = None) -> dict:
    """Importe un XML uploade. 2 modes :

    - target_sequence_id fourni : force update de la sequence ciblee.
      L'axe et le titre de la nouvelle version reprennent ceux de la
      target (peu importe le nom dans le XML).
    - target_sequence_id None (auto-detection) :
      - Si l'axe match en BDD : nouvelle version majeure
      - Sinon : nouveau axe (creation v1.1)

    Returns:
        dict avec sequence_id, version_string, narrative_axis, archive_path,
        otio_path, was_new_axis, parent_sequence_id, n_clips_cached.
    """
    XML_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)

    root = ET.fromstring(xml_content)
    seq_el = root.find('.//sequence')
    if seq_el is None:
        raise ValueError("XML invalide : pas de <sequence> trouvee")
    seq_name = seq_el.findtext('name') or 'untitled'

    # Determiner l'axe cible + parent_id + metadonnees a heriter (mode explicit)
    # ou creer un nouvel axe (mode auto)
    inherited_meta: dict = {}  # title, synopsis, intention, notes, act_id, status, rating_human, rating_ai, order_in_act
    if target_sequence_id is not None:
        # MODE EXPLICIT : update de la sequence ciblee
        # On HERITE toutes les metadonnees de la version is_current de l'axe
        # cible (titre, synopsis, intention, notes, act, statut, ratings, ordre).
        # Seul le contenu de montage (timeline + xml) est mis a jour.
        with db.get_db() as conn:
            target = conn.execute(
                """SELECT id, narrative_axis, major_version, minor_version,
                          title, synopsis, intention, notes, act_id, status,
                          rating_human, rating_ai, order_in_act
                   FROM narrative.sequence
                   WHERE id = ? AND archived_at IS NULL""",
                (target_sequence_id,)
            ).fetchone()
        if not target:
            raise ValueError(f"Sequence cible {target_sequence_id} introuvable ou archivee")
        axis_slug = target['narrative_axis']
        # Trouver le row is_current de cet axe pour parent_id + metadonnees a heriter
        with db.get_db() as conn:
            current_row = conn.execute(
                """SELECT id, major_version,
                          title, synopsis, intention, notes, act_id, status,
                          rating_human, rating_ai, order_in_act
                   FROM narrative.sequence
                   WHERE narrative_axis = ? AND is_current = TRUE""",
                (axis_slug,)
            ).fetchone()
        # Source des metadonnees : la version is_current si elle existe, sinon
        # la cible explicite (cas edge ou la cible n'est pas current).
        meta_source = current_row if current_row else target
        inherited_meta = {
            'title':        meta_source['title'],
            'synopsis':     meta_source['synopsis'],
            'intention':    meta_source['intention'],
            'notes':        meta_source['notes'],
            'act_id':       meta_source['act_id'],
            'status':       meta_source['status'] or 'populated',
            'rating_human': meta_source['rating_human'],
            'rating_ai':    meta_source['rating_ai'],
            'order_in_act': meta_source['order_in_act'],
        }
        if current_row:
            major, minor = current_row['major_version'] + 1, 1
            parent_id = current_row['id']
        else:
            major, minor = target['major_version'] + 1, 1
            parent_id = target['id']
        was_new_axis = False
    else:
        # MODE AUTO-DETECTION (slug calcule depuis le nom XML)
        axis_slug = _slugify_axis(seq_name)
        with db.get_db() as conn:
            existing = conn.execute(
                """SELECT id, major_version, minor_version,
                          title, synopsis, intention, notes, act_id, status,
                          rating_human, rating_ai, order_in_act
                   FROM narrative.sequence
                   WHERE narrative_axis = ? AND is_current = TRUE""",
                (axis_slug,)
            ).fetchone()
        was_new_axis = existing is None
        if existing:
            # Match auto : on herite aussi les metadonnees (meme logique que mode explicit)
            inherited_meta = {
                'title':        existing['title'],
                'synopsis':     existing['synopsis'],
                'intention':    existing['intention'],
                'notes':        existing['notes'],
                'act_id':       existing['act_id'],
                'status':       existing['status'] or 'populated',
                'rating_human': existing['rating_human'],
                'rating_ai':    existing['rating_ai'],
                'order_in_act': existing['order_in_act'],
            }
            major, minor = existing['major_version'] + 1, 1
            parent_id = existing['id']
        else:
            # Nouvel axe : pas de metadonnees a heriter, on prend le seq_name comme titre
            inherited_meta = {
                'title':        seq_name,
                'synopsis':     None,
                'intention':    None,
                'notes':        None,
                'act_id':       None,
                'status':       'populated',
                'rating_human': None,
                'rating_ai':    None,
                'order_in_act': None,
            }
            major, minor = 1, 1
            parent_id = None
    version_string = f'v{major}.{minor}'

    # ================================================================
    # Option C (Sprint refonte 2026-04-25) : pipeline simplifie
    # ================================================================
    # 1. Sauver l'XML brut UPLOADE dans original_uploads/ (immutable safety net)
    # 2. Sauver une COPIE de travail dans xml_archive/ (= xml_source_path)
    # 3. Plus de creation de .otio sidecar (OTIO abandonne)
    # 4. Parser le XML directement vers narrative.cached_clip (origin='human')
    #
    # Tabula rasa : tous les clips inseres ont origin='human'. Le matching
    # algorithmique entre versions n'est PAS fait (decision Remi Q3.1.a).

    XML_ARCHIVE_DIR.mkdir(parents=True, exist_ok=True)
    ORIGINAL_UPLOADS_DIR.mkdir(parents=True, exist_ok=True)

    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    # Brut immutable : conserve a l'identique le fichier uploade par Remi
    original_path = ORIGINAL_UPLOADS_DIR / f"{axis_slug}-{ts}-original.xml"
    original_path.write_bytes(xml_content)
    # Copie de travail : modifiable par append_clips (XML chirurgical)
    archive_xml = XML_ARCHIVE_DIR / f"{axis_slug}-{version_string}-{ts}.xml"
    archive_xml.write_bytes(xml_content)

    # INSERT BDD : on copie TOUTES les metadonnees heritees + on ne change que
    # version_string + major/minor + parent + xml_source_path (= contenu de montage)
    # NOTE Option C : timeline_path reste pour retrocompat schema mais N'EST PAS
    # utilise en lecture (plus de OTIO). On y met le chemin xml_archive a defaut.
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
                axis_slug, version_string, major, minor,
                parent_id,
                inherited_meta['status'],
                inherited_meta['title'],
                inherited_meta['synopsis'],
                inherited_meta['intention'],
                inherited_meta['notes'],
                inherited_meta['act_id'],
                inherited_meta['rating_human'],
                inherited_meta['rating_ai'],
                inherited_meta['order_in_act'],
                str(archive_xml), str(archive_xml),
            )
        )
        new_id = cursor.fetchone()['id']

    # Parser l'XML vers narrative.cached_clip (origin='human')
    n_clips = _parse_xml_to_cached_clip_rows(
        str(archive_xml), new_id,
        default_origin='human', delete_first=True,
    )

    return {
        'sequence_id': new_id,
        'version_string': version_string,
        'narrative_axis': axis_slug,
        # Le titre affiche est celui herite (cible existante) ou seq_name (nouvel axe)
        'sequence_title': inherited_meta['title'] or seq_name,
        # Nom dans le XML uploade (peut differer du title herite si update existant)
        'xml_sequence_name': seq_name,
        'archive_path': str(archive_xml),
        'original_upload_path': str(original_path),
        'was_new_axis': was_new_axis,
        'parent_sequence_id': parent_id,
        'n_clips_cached': n_clips,
    }


def export_to_xmeml(
    sequence_id: int,
    *,
    mode: str = "originals",  # "originals" ou "proxies"
    rushes_root: str | None = None,
    proxy_root: str | None = None,
    use_proxy: bool | None = None,  # DEPRECATED, mappe vers mode="proxies" si True
) -> tuple[str, str]:
    """Renvoie le XML d'archive de la sequence (xml_source_path) avec rewrite
    optionnel des pathurls (proxies, rushes_root different).

    Sprint Option C (2026-04-25). Refonte simplifiee : plus d'OTIO, plus de
    generation from scratch. Le XML d'archive est la source de verite — on le
    lit tel quel sur disque et on applique uniquement les rewrites pathurl
    optionnels via rewrite_pathurls (helper deja existant).

    Returns:
        (xml_string, filename)
    """
    from modules.narrative.pathurls import normalize_pathurls, rewrite_pathurls

    with db.get_db() as conn:
        row = conn.execute(
            """SELECT timeline_path, xml_source_path, title, narrative_axis, version_string
               FROM narrative.sequence WHERE id = ?""",
            (sequence_id,)
        ).fetchone()
    if not row:
        raise ValueError(f"Sequence {sequence_id} not found")
    if not row['xml_source_path']:
        raise ValueError(f"Sequence {sequence_id} has no xml_source_path (Option C)")

    # Option C : on lit directement le XML d'archive (source de verite).
    # Plus de OTIO, plus de regeneration from scratch.
    xml_path = Path(row['xml_source_path'])
    if not xml_path.exists():
        raise ValueError(f"xml_source_path missing on disk: {xml_path}")
    xml = xml_path.read_text(encoding='utf-8')

    title = row['title'] or row['narrative_axis'] or 'sequence'
    version = row['version_string'] or 'unknown'

    # Mettre a jour le <sequence><name> dans le XML pour refleter le titre +
    # version actuels en BDD (sinon le nom dans Premiere reste celui de l'XML
    # original uploade). Format "{title}-{version}" reste matchable par
    # _slugify_axis a un futur re-import.
    import re as _re
    new_seq_name = f"{title}-{version}"
    # Remplacer la 1ere occurrence de <sequence ...><...><name>...</name>
    # par <sequence ...><...><name>{new_seq_name}</name>
    xml = _re.sub(
        r'(<sequence[^>]*>(?:[^<]*(?:<(?!name>)[^<]*)*)?<name>)[^<]*(</name>)',
        lambda m: m.group(1) + new_seq_name + m.group(2),
        xml, count=1
    )

    # Compat retroactive : use_proxy=True implique mode="proxies"
    if use_proxy is True:
        mode = "proxies"

    # Defaults explicites pour les roots si non fournis
    effective_rushes_root = rushes_root or "/Volumes/TEMP/DEMO-SHOOT/RUSHES"
    effective_proxy_root = proxy_root  # peut etre None si mode=originals

    # Toujours normaliser : meme si mode=originals, on assure que TOUS les
    # pathurls (potentiellement mixes proxy+SMB dans l XML d archive) sont
    # ramenes vers la cible coherente.
    xml, stats = normalize_pathurls(
        xml,
        mode=mode,
        rushes_root=effective_rushes_root,
        proxy_root=effective_proxy_root,
    )

    # Log warnings si paths non reconstructibles (visibles dans les logs Docker)
    if stats.get("warnings"):
        import logging
        logger = logging.getLogger("editmind_legacy.export")
        for w in stats["warnings"][:5]:  # Max 5 pour eviter le spam
            logger.warning("normalize_pathurls: %s", w)
        if len(stats["warnings"]) > 5:
            logger.warning("normalize_pathurls: ... and %d more warnings",
                           len(stats["warnings"]) - 5)

    # Filename de download : sanitize titre humain (espace -> _, drop chars
    # filesystem-unsafe) + suffix version. Ex: "Depart_Nicolas_France-v3.1.xml"
    base = title.replace(' ', '_').replace('/', '_').replace('·', '-')
    filename = f"{base}.xml" if base.endswith(version) else f"{base}-{version}.xml"

    return xml, filename
