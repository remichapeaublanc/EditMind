"""xml_inject — manipulation XMEML chirurgicale pour append_clips IA.

Sprint Option C (2026-04-25). Remplace l'ancien `append_clips` qui passait par OTIO.
Le principe : modifier directement le XML d'archive (xml_source_path) en y injectant
de nouveaux <clipitem> sur la track V1 + paires audio sync, sans toucher au reste.

INVARIANT FONDAMENTAL : append-only strict. Le code n'altere JAMAIS les clipitems
existants ni leur ordre. Les nouveaux clipitems sont ajoutes a la fin des tracks
existantes (V1 et 2 paires audio mono pour LTC-safety).

Strategie d'injection (Karpathy "minimum de code qui marche") :
  - Si parent.xml_source_path existe : on parse l'XML, on trouve un clipitem
    template existant sur V1, on le clone via copy.deepcopy, on modifie les
    elements (id, name, start/end/in/out, masterclipid, file, marker custom),
    on append a la fin de V1 + on duplique pour les paires audio A1+A2.
  - Si idee vide (pas de xml_source_path) : on construit un XMEML minimal
    from scratch (juste <xmeml v=5><sequence><media><video><track>...).

Cette approche garantit que la structure du XMEML produit reste 100% coherente
avec ce que Premiere accepte (puisqu'on copie son propre format au pixel pres).

Helpers reutilises de narrative_export.py :
  - _path_to_uri (encodage URI)
  - _add_master_clip (declaration <file> complet pour bin RUSHES — non utilise
    ici car on inline les <file> dans les clipitems)
"""
from __future__ import annotations

import copy
import re
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET


# Constantes timeline (synchro avec narrative_export.py SEQ_TIMEBASE)
SEQ_TIMEBASE = 25
SEQ_NTSC = False
SEQ_WIDTH = 3840
SEQ_HEIGHT = 2160
SEQ_AUDIO_RATE = 48000
SEQ_AUDIO_DEPTH = 16
DEFAULT_ROOT = "/Volumes/TEMP/DEMO-SHOOT"


# ============================================================================
# Helpers internes
# ============================================================================

def _se(parent, tag, text=None, **attrs):
    """SubElement helper."""
    el = ET.SubElement(parent, tag, **attrs)
    if text is not None:
        el.text = str(text)
    return el


def _add_rate(parent, timebase: int, ntsc: bool):
    rate = _se(parent, "rate")
    _se(rate, "timebase", timebase)
    _se(rate, "ntsc", "TRUE" if ntsc else "FALSE")


def _path_to_uri(path: str) -> str:
    """Convertit chemin POSIX en URI XMEML (file://localhost/...).

    Reproduit le comportement de narrative_export._path_to_uri pour coherence.
    """
    p = path.replace("\\", "/")
    encoded = quote(p, safe="/:")
    if p.startswith("//"):
        return f"file://{encoded}"
    if len(p) > 1 and p[1] == ":":
        return f"file://localhost/{encoded}"
    return f"file://localhost{encoded}"


def _sanitize_id(name: str) -> str:
    """Nettoie un nom pour en faire un id XML safe."""
    s = re.sub(r'[^a-zA-Z0-9_]', '_', name)
    return s[:60] or "id"


def _s_to_frames(seconds: float, timebase: int = SEQ_TIMEBASE, ntsc: bool = SEQ_NTSC) -> int:
    """Convertit secondes -> frames @ timebase donne (NTSC pris en compte)."""
    if ntsc:
        # 24fps NTSC = 23.976, 30fps NTSC = 29.97
        return int(round(seconds * timebase * 1000.0 / 1001.0))
    return int(round(seconds * timebase))


# ============================================================================
# Detection des refs file existantes dans un XML
# ============================================================================

def _scan_existing_files(root: ET.Element) -> tuple[dict[str, str], int]:
    """Scanne tous les <file id="..."> du XML et retourne :
      - dict {rel_path -> file_xml_id} pour reuse (par exemple si DJI_xxx.MP4 a deja un file-3)
      - max_file_xml_num pour generer un ID nouveau non-conflictuel

    rel_path : on extrait depuis le pathurl (en url-decode + retire prefixe).
    """
    from urllib.parse import unquote
    rel_to_id: dict[str, str] = {}
    max_num = 0
    for f in root.iter('file'):
        fid = f.get('id') or ''
        # Extraire le numero du file-N
        m = re.match(r'file-(\d+)$', fid)
        if m:
            n = int(m.group(1))
            if n > max_num:
                max_num = n
        pu = f.find('pathurl')
        if pu is not None and pu.text:
            url = unquote(pu.text).replace('file://localhost', '').replace('file://', '')
            # Stocker le filename (clef de matching robuste)
            filename = url.rsplit('/', 1)[-1] if '/' in url else url
            # Cas proxy : retrouver original .MP4 (suffixe _proxy.mp4 → .MP4)
            if filename.lower().endswith('_proxy.mp4'):
                base = filename[:-len('_proxy.mp4')]
                filename = base + '.MP4'
            if filename and filename not in rel_to_id:
                rel_to_id[filename] = fid
    return rel_to_id, max_num


def _find_max_clipitem_id_num(root: ET.Element) -> int:
    """Retourne le max N parmi les ids 'clipitem-N' du XML pour ne pas collisionner."""
    max_num = 0
    for ci in root.iter('clipitem'):
        cid = ci.get('id') or ''
        m = re.match(r'clipitem-(\d+)$', cid)
        if m:
            n = int(m.group(1))
            if n > max_num:
                max_num = n
    return max_num


def _last_end_frame_in_track(track_el: ET.Element) -> int:
    """Retourne le max <end> parmi les clipitems d'une track. 0 si vide."""
    max_end = 0
    for ci in track_el:
        if ci.tag in ('clipitem', 'generatoritem'):
            end_text = ci.findtext('end', '0')
            try:
                end_val = int(end_text or '0')
                if end_val > max_end:
                    max_end = end_val
            except ValueError:
                pass
    return max_end


def _last_end_frame_all_tracks(media_el: ET.Element) -> int:
    """Retourne le max <end> parmi tous les clipitems/generatoritems sur TOUTES
    les tracks (video ET audio).

    Indispensable pour append_clips IA : si une musique externe (track audio)
    s'etend plus loin que le dernier clip video sur V1, les nouveaux clips IA
    doivent etre poses APRES la musique pour eviter toute superposition. La
    regle stricte est : "append apres le dernier element, toutes pistes
    confondues" (validee Remi Phase 7).
    """
    max_end = 0
    for kind_el in (media_el.find('video'), media_el.find('audio')):
        if kind_el is None:
            continue
        for track_el in kind_el.findall('track'):
            t_max = _last_end_frame_in_track(track_el)
            if t_max > max_end:
                max_end = t_max
    return max_end


def _detect_path_pattern(xml_root: ET.Element) -> tuple[str, bool]:
    """Detecte le pattern des pathurls existants dans le XML pour appliquer le
    MEME pattern aux nouveaux clipitems IA injectes.

    Retourne (rushes_root, use_proxy) :
      - use_proxy=True : majorite des pathurls contiennent /PROXIES/ ou
        suffixe _proxy.mp4 -> on applique le meme pour les IA
        rushes_root extrait depuis l'un de ces pathurls (jusqu'a /PROXIES inclus)
      - use_proxy=False : pathurls pointent vers les rushs originaux
        (/Volumes/TEMP/DEMO-SHOOT/) -> on garde DEFAULT_ROOT

    Regle Karpathy : si le XML humain est en proxies, l'IA DOIT aussi etre en
    proxies (sinon mismatch a l'ouverture Premiere). Pas de mix.
    """
    from urllib.parse import unquote
    pathurls = []
    for f in xml_root.iter('file'):
        pu = f.find('pathurl')
        if pu is not None and pu.text:
            pathurls.append(pu.text)

    if not pathurls:
        return DEFAULT_ROOT, False

    n_proxies = sum(
        1 for p in pathurls
        if '/PROXIES/' in p or p.lower().endswith('_proxy.mp4')
    )
    if n_proxies >= max(1, len(pathurls) // 2):
        # Majorite proxies -> extraire le proxy_root depuis un pathurl proxy
        for p in pathurls:
            if '/PROXIES/' in p:
                decoded = unquote(p).replace('file://localhost', '').replace('file://', '')
                idx = decoded.find('/PROXIES/')
                if idx >= 0:
                    # rushes_root = path absolu jusqu'a /PROXIES (inclus)
                    return decoded[:idx + len('/PROXIES')], True
        # Fallback proxy root standard si on ne sait pas extraire
        return '/Users/example/Desktop/LRT/PROXIES', True

    return DEFAULT_ROOT, False


def _proxy_filename_from_original(filename: str) -> str:
    """Convertit un filename original en filename proxy Premiere.

    Regles observees sur les exports Premiere CC 2026 :
      DJI_xxx.MP4 -> DJI_xxx_proxy.mp4
      VID_xxx.insv -> VID_xxx_proxy.mp4 (Premiere transcode tout en mp4)
      filename.MOV -> filename_proxy.mp4

    Conserve la base + remplace l'extension par '_proxy.mp4'.
    """
    if '.' in filename:
        base = filename.rsplit('.', 1)[0]
    else:
        base = filename
    return f"{base}_proxy.mp4"


def _proxy_relpath_from_original(rel_path: str) -> str:
    """Adapte le rel_path d'un rush original pour pointer vers son proxy.

    Convention Premiere observee sur Depart_Nicolas_France-v3.1.xml :
    - rushes_root proxy = `/Users/.../PROXIES` (pas /Users/.../PROXIES/RUSHES)
    - Donc le proxy remplace le dossier racine RUSHES/ par PROXIES/
    - L'arborescence sous-jacente (PARTICIPANTS/.../DCIM/DJI_001/file.MP4) est conservee

    Transformation :
      "RUSHES/PARTICIPANTS/.../DJI_xxx.MP4"
        -> "PARTICIPANTS/.../DJI_xxx_proxy.mp4"   (le RUSHES/ initial est strippe
                                                    car remplace par PROXIES via rushes_root)

    Egalement applique le suffixe _proxy.mp4 sur le filename.
    """
    # 1) Stripper le prefixe RUSHES/ initial s'il existe (Premiere convention)
    if rel_path.startswith('RUSHES/'):
        rel_path = rel_path[len('RUSHES/'):]
    elif rel_path.startswith('/RUSHES/'):
        rel_path = rel_path[len('/RUSHES/'):]
    # 2) Adapter le filename : *.MP4 -> *_proxy.mp4
    if '/' in rel_path:
        dir_path, fname = rel_path.rsplit('/', 1)
        return f"{dir_path}/{_proxy_filename_from_original(fname)}"
    return _proxy_filename_from_original(rel_path)


# ============================================================================
# Construction d'un <file> complet inline (cas premier usage d'un file_id)
# ============================================================================

def _build_file_complete(
    parent_clipitem: ET.Element,
    file_xml_id: str,
    file_info: dict,
    rushes_root: str = DEFAULT_ROOT,
    use_proxy: bool = False,
) -> ET.Element:
    """Construit un <file id="..."> complet (avec <pathurl>, <rate>, <duration>,
    <timecode>, <media>) en tant qu'enfant du clipitem parent.

    Reproduit le format du legacy `_add_master_clip` (narrative_export.py L.443),
    qui est conforme a ce que Premiere accepte (test empirique sur v3.1).

    Args:
        parent_clipitem : <clipitem> dans lequel inserer le <file>
        file_xml_id : valeur de l'attribut id (ex "file-12")
        file_info : dict avec rel_path, filename, video_fps, video_resolution,
                    audio_channels, audio_sample_rate, duration_s, etc.
        rushes_root : prefixe absolu pour le pathurl
        use_proxy : si True, le filename + rel_path sont adaptes pour pointer
                    vers le proxy Premiere (suffixe _proxy.mp4). Cela permet
                    une coherence avec les clipitems humains existants quand
                    le XML provient d'un export proxy.
    """
    file_el = _se(parent_clipitem, "file", id=file_xml_id)

    # Determiner timebase + ntsc du fichier source
    src_fps = file_info.get('video_fps') or SEQ_TIMEBASE
    ntsc = False
    tb = int(round(src_fps))
    if abs(src_fps - 23.976) < 0.05:
        tb, ntsc = 24, True
    elif abs(src_fps - 29.97) < 0.05:
        tb, ntsc = 30, True
    elif abs(src_fps - 59.94) < 0.05:
        tb, ntsc = 60, True

    # Resolution
    width, height = SEQ_WIDTH, SEQ_HEIGHT
    res = file_info.get('video_resolution') or ''
    if 'x' in res:
        try:
            w, h = res.split('x', 1)
            width, height = int(w), int(h)
        except Exception:
            pass

    # Duration en frames
    dur_s = file_info.get('duration_s') or 0
    if ntsc:
        dur_frames = int(round(dur_s * tb * 1000.0 / 1001.0))
    else:
        dur_frames = int(round(dur_s * tb))
    if dur_frames <= 0:
        dur_frames = 60 * tb  # fallback 60s

    rel_path = file_info.get('rel_path') or file_info.get('filename') or ''
    filename_for_xml = file_info.get('filename') or rel_path
    if use_proxy:
        # Adapter rel_path et filename pour pointer vers le proxy Premiere
        rel_path = _proxy_relpath_from_original(rel_path)
        filename_for_xml = _proxy_filename_from_original(filename_for_xml)
    full_path = f"{rushes_root.rstrip('/')}/{rel_path.lstrip('/')}"

    _se(file_el, "name", filename_for_xml)
    _se(file_el, "pathurl", _path_to_uri(full_path))
    _se(file_el, "duration", dur_frames)
    _add_rate(file_el, tb, ntsc)

    # Timecode (placeholder 00:00:00:00, Premiere reconstruit a la lecture)
    tc = _se(file_el, "timecode")
    _add_rate(tc, tb, ntsc)
    _se(tc, "string", "00:00:00:00")
    _se(tc, "frame", "0")
    _se(tc, "displayformat", "NDF" if not ntsc else "DF")

    # <media> : video + audio samplecharacteristics
    media = _se(file_el, "media")
    fvideo = _se(media, "video")
    vsample = _se(fvideo, "samplecharacteristics")
    _add_rate(vsample, tb, ntsc)
    _se(vsample, "width", width)
    _se(vsample, "height", height)
    _se(vsample, "anamorphic", "FALSE")
    _se(vsample, "pixelaspectratio", "square")
    _se(vsample, "fielddominance", "none")

    audio_channels = file_info.get('audio_channels') or 2
    audio_channels = max(1, min(audio_channels, 2))
    audio_rate = file_info.get('audio_sample_rate') or SEQ_AUDIO_RATE
    faudio = _se(media, "audio")
    asample = _se(faudio, "samplecharacteristics")
    _se(asample, "depth", SEQ_AUDIO_DEPTH)
    _se(asample, "samplerate", audio_rate)
    _se(faudio, "channelcount", audio_channels)

    return file_el


# ============================================================================
# Build minimal XMEML pour les idees vides (Option C cas idea-only)
# ============================================================================

def build_minimal_xmeml(title: str, axis: str, version: str) -> ET.Element:
    """Construit un XMEML minimal pour une sequence vide (idee).

    Structure produite (conforme D1 Remi : bins top-level, pas de wrapper project) :

      <xmeml version="5">
        <sequence id="...">
          <name>...</name>
          <duration>0</duration>
          <rate><timebase>25</timebase><ntsc>FALSE</ntsc></rate>
          <timecode>00:00:00:00</timecode>
          <in>-1</in><out>-1</out>
          <media>
            <video><format>...</format><track></track></video>
            <audio><format>...</format><outputs>...</outputs>
              <track></track><track></track>
            </audio>
          </media>
        </sequence>
      </xmeml>

    Returns: ET.Element root <xmeml>
    """
    seq_name = f"{title}-{version}" if title else axis
    seq_id = f"{_sanitize_id(seq_name)}_seq"

    root = ET.Element("xmeml", version="5")
    seq = _se(root, "sequence", id=seq_id)
    _se(seq, "updatebehavior", "add")
    _se(seq, "name", seq_name)
    _se(seq, "duration", "0")
    _add_rate(seq, SEQ_TIMEBASE, SEQ_NTSC)

    # Timecode origine sequence
    tc = _se(seq, "timecode")
    _add_rate(tc, SEQ_TIMEBASE, SEQ_NTSC)
    _se(tc, "string", "01:00:00:00")
    _se(tc, "frame", "90000")
    _se(tc, "source", "source")
    _se(tc, "displayformat", "NDF")

    _se(seq, "in", "-1")
    _se(seq, "out", "-1")

    media = _se(seq, "media")
    video = _se(media, "video")

    # format video
    vfmt = _se(video, "format")
    vsample = _se(vfmt, "samplecharacteristics")
    _se(vsample, "width", SEQ_WIDTH)
    _se(vsample, "height", SEQ_HEIGHT)
    _se(vsample, "anamorphic", "FALSE")
    _se(vsample, "pixelaspectratio", "Square")
    _se(vsample, "fielddominance", "none")
    _add_rate(vsample, SEQ_TIMEBASE, SEQ_NTSC)
    _se(vsample, "colordepth", "24")

    # 1 track video V1 vide
    v1_track = _se(video, "track")
    _se(v1_track, "enabled", "TRUE")
    _se(v1_track, "locked", "FALSE")

    audio = _se(media, "audio")
    afmt = _se(audio, "format")
    asample = _se(afmt, "samplecharacteristics")
    _se(asample, "depth", SEQ_AUDIO_DEPTH)
    _se(asample, "samplerate", SEQ_AUDIO_RATE)
    outputs = _se(audio, "outputs")
    for idx in (1, 2):
        g = _se(outputs, "group")
        _se(g, "index", idx)
        _se(g, "numchannels", "1")
        _se(g, "downmix", "0")
        c = _se(g, "channel")
        _se(c, "index", idx)
    _se(audio, "in", "-1")
    _se(audio, "out", "-1")
    # 2 tracks audio A1+A2 vides (paires stereo single-mono pour LTC)
    for ch in (1, 2):
        a_track = _se(audio, "track")
        a_track.set("premiereTrackType", "Stereo")
        a_track.set("PannerName", "Balance")
        a_track.set("PannerCurrentValue", "0.5")
        a_track.set("currentExplodedTrackIndex", str(ch - 1))
        a_track.set("totalExplodedTrackCount", "2")
        _se(a_track, "enabled", "TRUE")
        _se(a_track, "locked", "FALSE")
        _se(a_track, "outputchannelindex", ch)

    return root


# ============================================================================
# Injection des nouveaux clipitems IA dans un XML existant
# ============================================================================

def inject_clipitems(
    xml_root: ET.Element,
    clips_to_inject: list[dict],
    files_by_id: dict[int, dict],
    *,
    rushes_root: str | None = None,
) -> list[str]:
    """Injecte des clipitems IA dans le XMEML en respectant strictement les
    conventions Premiere CC 2026 (validees Phase 7).

    Conventions applicables (Karpathy : reproduire fidelement ce que Premiere
    fait lui-meme dans le XML qui MARCHE) :

    1. Position : append apres le max END parmi TOUTES les tracks (V + A).
       Evite la superposition avec une musique externe qui s'etend au-dela
       de V1 (cf. cas Boudicca - Quick.mp3).

    2. Audio sync rush : 1 SEUL clipitem mono sur A1 (PAS de paire A1+A2).
       L'attribut premiereChannelType="mono".

    3. Liens (<link>) coherents :
       - Sur le clipitem video : 2 liens (1 self vers video + 1 vers son audio)
       - Sur le clipitem audio : 2 liens (1 vers la video sync + 1 self)
       - clipindex = position TEMPORELLE du clip dans sa track (pas un
         placeholder "1") pour eviter les liens parasites avec d'autres clips
         qui partagent le meme clipindex.

    4. Pathurl pattern : detection auto via _detect_path_pattern. Si le XML
       existant pointe en majorite vers /PROXIES/ on applique la meme
       convention pour les nouveaux IA (suffixe _proxy.mp4 + proxy_root).

    Args:
        xml_root : ET.Element <xmeml> a modifier in-place
        clips_to_inject : liste de dicts (cf. ClipToAppend Pydantic dans
                          narrative_sequences.py)
        files_by_id : dict {file_id_db -> file_info BDD}
        rushes_root : optionnel. Si None, detecte auto le pattern proxy/original.
                      Si fourni, force ce root (utile pour tests).

    Returns:
        list des xml_clipitem_id IA injectes (pour tagging origin='ai' en BDD)
    """
    # 1) Detection auto du pattern proxy/original a partir des pathurls existants
    if rushes_root is None:
        rushes_root, use_proxy = _detect_path_pattern(xml_root)
    else:
        # Heuristique : si rushes_root contient PROXIES, mode proxy
        use_proxy = '/PROXIES' in rushes_root.upper()

    # 2) Scanner les <file> existants pour reutilisation des IDs
    files_existing, max_file_num = _scan_existing_files(xml_root)
    next_file_num = max_file_num + 1
    next_clipitem_num = _find_max_clipitem_id_num(xml_root) + 1

    # 3) Trouver la sequence + media + V1 track + A1 track
    seq_el = xml_root.find('.//sequence')
    if seq_el is None:
        raise ValueError("XML sans <sequence> : impossible d'injecter")
    media_el = seq_el.find('media')
    if media_el is None:
        raise ValueError("XML <sequence> sans <media>")
    video_el = media_el.find('video')
    if video_el is None:
        raise ValueError("XML <media> sans <video>")

    v_tracks = video_el.findall('track')
    if not v_tracks:
        v1_track = _se(video_el, "track")
        _se(v1_track, "enabled", "TRUE")
        _se(v1_track, "locked", "FALSE")
    else:
        v1_track = v_tracks[0]

    audio_el = media_el.find('audio')
    if audio_el is None:
        audio_el = _se(media_el, "audio")
        afmt = _se(audio_el, "format")
        asample = _se(afmt, "samplecharacteristics")
        _se(asample, "depth", SEQ_AUDIO_DEPTH)
        _se(asample, "samplerate", SEQ_AUDIO_RATE)

    a_tracks = audio_el.findall('track')
    if not a_tracks:
        # Creer A1 mono
        a1_track = _se(audio_el, "track")
        a1_track.set("premiereTrackType", "Mono")
        _se(a1_track, "enabled", "TRUE")
        _se(a1_track, "locked", "FALSE")
        _se(a1_track, "outputchannelindex", "1")
    else:
        a1_track = a_tracks[0]

    # 4) Position max sur TOUTES les tracks (Phase 7.B)
    #    Garantit qu'on n'empiete pas sur une musique externe (A2/A3) qui
    #    s'etend plus loin que V1.
    last_end = _last_end_frame_all_tracks(media_el)

    # 5) Compter les clipitems deja presents sur V1 et A1 pour le calcul
    #    correct des <clipindex> dans les <link> (Phase 7.C)
    n_v1_existing = sum(
        1 for c in v1_track if c.tag in ('clipitem', 'generatoritem')
    )
    n_a1_existing = sum(
        1 for c in a1_track if c.tag in ('clipitem', 'generatoritem')
    )
    # Compteur d'audio reellement ajoutes (incremente seulement quand un rush
    # a un audio sync). Sert pour le clipindex des liens (Phase 7+1.A).
    n_audio_added = 0

    # 6) Boucle d'injection : 1 clipitem video + 1 clipitem audio mono par clip IA
    injected_xml_ids: list[str] = []
    for i, clip in enumerate(clips_to_inject):
        f_info = files_by_id.get(clip['source_file_id'])
        if f_info is None:
            continue  # ignore silencieusement les file_ids inconnus
        filename = f_info.get('filename') or ''

        # File deja declare ? Sinon nouveau file-N
        if filename in files_existing:
            file_xml_id = files_existing[filename]
            file_already_declared = True
        else:
            file_xml_id = f"file-{next_file_num}"
            next_file_num += 1
            files_existing[filename] = file_xml_id
            file_already_declared = False

        # Calcul des frames sequence + source
        clip_dur_s = max(0.001, clip['source_tc_out_s'] - clip['source_tc_in_s'])
        clip_dur_seq = _s_to_frames(clip_dur_s, SEQ_TIMEBASE, SEQ_NTSC)
        start_seq = last_end
        end_seq = last_end + clip_dur_seq

        # src timebase + ntsc + frames source
        src_fps = f_info.get('video_fps') or SEQ_TIMEBASE
        src_ntsc = False
        src_tb = int(round(src_fps))
        if abs(src_fps - 23.976) < 0.05:
            src_tb, src_ntsc = 24, True
        elif abs(src_fps - 29.97) < 0.05:
            src_tb, src_ntsc = 30, True
        elif abs(src_fps - 59.94) < 0.05:
            src_tb, src_ntsc = 60, True

        def _s_to_src_frames(s: float) -> int:
            if src_ntsc:
                return int(round(s * src_tb * 1000.0 / 1001.0))
            return int(round(s * src_tb))

        # Frames au taux SOURCE (utilises uniquement pour le clampage par
        # rapport a la duree reelle du fichier source).
        tc_in_src_frames = _s_to_src_frames(clip['source_tc_in_s'])
        tc_out_src_frames = _s_to_src_frames(clip['source_tc_out_s'])
        dur_s_total = f_info.get('duration_s') or (clip_dur_s + 60)
        dur_total_src_frames = _s_to_src_frames(dur_s_total)

        # Phase 7+1.B : clamper tc_out a la duree reelle du fichier source.
        # Si l'IA a propose un tc_out > duration (cas VID_20260131_105447_00_022.insv :
        # IA proposait out=10100 alors que Premiere clampait a 9648), on ramene
        # le tc_out au max disponible avec une marge de securite (10 frames pour
        # eviter les fins de fichier glitchy). Recalcule clip_dur_seq en consequence.
        SAFETY_MARGIN_FRAMES = 10
        max_tc_out_src_frames = max(tc_in_src_frames + 1, dur_total_src_frames - SAFETY_MARGIN_FRAMES)
        adjusted_tc_out_s = clip['source_tc_out_s']
        if tc_out_src_frames > max_tc_out_src_frames:
            tc_out_src_frames = max_tc_out_src_frames
            # Recalculer la duree sequence + le tc_out_s effectif apres clamp
            actual_dur_src_frames = max(1, tc_out_src_frames - tc_in_src_frames)
            if src_ntsc:
                actual_dur_s = actual_dur_src_frames * 1001.0 / (src_tb * 1000.0)
            else:
                actual_dur_s = actual_dur_src_frames / float(src_tb)
            clip_dur_seq = _s_to_frames(actual_dur_s, SEQ_TIMEBASE, SEQ_NTSC)
            end_seq = start_seq + clip_dur_seq
            adjusted_tc_out_s = clip['source_tc_in_s'] + actual_dur_s

        # Phase 7+2 (2026-04-26) — Fix bug framerate clipitem.
        # FCP7 XMEML : <in>, <out>, <duration> d'un <clipitem> sont exprimes
        # au timebase declare dans le <rate> du clipitem (= sequence rate, 25fps).
        # Les frames au taux SOURCE causaient des TC apparents x2 dans Premiere
        # quand le fichier source etait a 50fps (cas Briefing/Arrivee v0.2).
        # Reference : Nicolas v3.1 reference XML, clipitem-2 :
        #   <rate>25</rate>, <start>216</start><end>451</end> (delta 235)
        #   <in>61</in><out>296</out> (delta 235) -> coherence parfaite.
        tc_in_frames = _s_to_frames(clip['source_tc_in_s'], SEQ_TIMEBASE, SEQ_NTSC)
        tc_out_frames = _s_to_frames(adjusted_tc_out_s, SEQ_TIMEBASE, SEQ_NTSC)
        dur_total_frames = _s_to_frames(dur_s_total, SEQ_TIMEBASE, SEQ_NTSC)

        # IDs uniques (prefixe ai_ pour distinction visuelle dans Premiere)
        em_uuid = uuid.uuid4().hex[:8]
        ci_id = f"ai_{next_clipitem_num}_{em_uuid}"
        a1_id = f"{ci_id}_a1"
        next_clipitem_num += 1

        # masterclipid : reutilise existant si meme file_xml_id, sinon nouveau
        masterclipid = f"masterclip-ai-{em_uuid}"
        for existing_ci in xml_root.iter('clipitem'):
            ef = existing_ci.find('file')
            if ef is not None and ef.get('id') == file_xml_id:
                emc = existing_ci.find('masterclipid')
                if emc is not None and emc.text:
                    masterclipid = emc.text
                    break

        # Detection : ce rush a-t-il un audio sync ? (audio_channels NULL ou 0
        # signifie pas d'audio embarque dans le rush — typique Insta360 X5
        # certains modes silencieux). Si pas d'audio : on ne genere PAS de
        # clipitem audio sur A1 sinon Premiere considere le media offline
        # (cf. bug Phase 7+1 : 5 rushs Federico sans audio relink manuel).
        has_audio = bool((f_info.get('audio_channels') or 0) > 0)

        # clipindex = position temporelle dans la track (Phase 7.C)
        # Pour V1 : compteur cumulatif des clips ajoutes (chaque IA en ajoute 1).
        # Pour A1 : ne s'incremente que si ce clip a de l'audio.
        v_clipindex = n_v1_existing + i + 1
        # a_clipindex_offset : index parmi les clips IA qui ONT de l'audio
        # (calcule progressivement, voir incrementation a la fin de la boucle)

        # Si proxy : adapter le filename (DJI_xxx.MP4 -> DJI_xxx_proxy.mp4)
        # pour que <name> du clipitem corresponde au <name> dans <file>
        ci_name = filename if not use_proxy else _proxy_filename_from_original(filename)

        # ============================================================
        # Construire le clipitem VIDEO sur V1
        # ============================================================
        ci = ET.SubElement(v1_track, "clipitem", id=ci_id)
        _se(ci, "masterclipid", masterclipid)
        _se(ci, "name", ci_name)
        _se(ci, "enabled", "TRUE")
        _se(ci, "duration", dur_total_frames)
        _add_rate(ci, SEQ_TIMEBASE, SEQ_NTSC)
        _se(ci, "start", start_seq)
        _se(ci, "end", end_seq)
        _se(ci, "in", tc_in_frames)
        _se(ci, "out", tc_out_frames)
        _se(ci, "pixelaspectratio", "Square")
        _se(ci, "anamorphic", "FALSE")
        _se(ci, "alphatype", "none")

        # File : complet si premiere occurrence, ref vide sinon
        if file_already_declared:
            _se(ci, "file", id=file_xml_id)
        else:
            _build_file_complete(ci, file_xml_id, f_info,
                                  rushes_root=rushes_root, use_proxy=use_proxy)

        _se(ci, "fielddominance", "none")
        st = _se(ci, "sourcetrack")
        _se(st, "mediatype", "video")

        # Marker narratif (intention + justification + citation_verbatim)
        marker_parts = []
        if clip.get('intention'):
            marker_parts.append(clip['intention'])
        if clip.get('synopsis'):
            marker_parts.append(clip['synopsis'])
        if clip.get('justification'):
            marker_parts.append(f"[JUSTIF] {clip['justification']}")
        if clip.get('citation_verbatim'):
            marker_parts.append(f"[VERBATIM] {clip['citation_verbatim']}")
        if marker_parts:
            mk = _se(ci, "marker")
            _se(mk, "comment", "\n".join(marker_parts))
            _se(mk, "name", clip.get('title') or '')
            _se(mk, "in", "0")
            _se(mk, "out", "0")
            _se(mk, "pproColor", 4280578025)  # vert (D3 : pas de differenciation)

        # <link> sur le clipitem VIDEO : self vers video sur V1.
        # Si has_audio, on ajoute aussi le lien vers le clipitem audio (Phase 7.A).
        # Si pas d'audio (Phase 7+1.A : skip le clipitem audio sinon Premiere
        # rejette en media offline), on ne genere QUE le self-link video.
        if has_audio:
            a_clipindex = n_a1_existing + n_audio_added + 1
        else:
            a_clipindex = None

        # Self-link video
        lk = _se(ci, "link")
        _se(lk, "linkclipref", ci_id)
        _se(lk, "mediatype", "video")
        _se(lk, "trackindex", 1)
        _se(lk, "clipindex", v_clipindex)

        if has_audio:
            # Lien vers l'audio sync
            lk = _se(ci, "link")
            _se(lk, "linkclipref", a1_id)
            _se(lk, "mediatype", "audio")
            _se(lk, "trackindex", 1)
            _se(lk, "clipindex", a_clipindex)

        # ============================================================
        # Construire le clipitem AUDIO mono UNIQUE sur A1 (Phase 7.A)
        # CONDITIONNEL : seulement si le rush a effectivement de l'audio
        # (Phase 7+1.A : si audio_channels = NULL/0, on skip pour eviter
        # l'erreur "media offline" dans Premiere qui ne peut pas relinker
        # un audio inexistant)
        # ============================================================
        if has_audio:
            clean_ch = (f_info.get('extract_best_channel') or 0) + 1  # 0-based -> 1-based

            aci = ET.SubElement(a1_track, "clipitem", id=a1_id)
            aci.set("premiereChannelType", "mono")
            _se(aci, "masterclipid", masterclipid)
            _se(aci, "name", ci_name)
            _se(aci, "enabled", "TRUE")
            _se(aci, "duration", dur_total_frames)
            _add_rate(aci, SEQ_TIMEBASE, SEQ_NTSC)
            _se(aci, "start", start_seq)
            _se(aci, "end", end_seq)
            _se(aci, "in", tc_in_frames)
            _se(aci, "out", tc_out_frames)
            _se(aci, "file", id=file_xml_id)  # ref vide (file complet sur clipitem video)

            ast = _se(aci, "sourcetrack")
            _se(ast, "mediatype", "audio")
            _se(ast, "trackindex", clean_ch)

            # <link> sur le clipitem AUDIO : 2 liens (vers video + self)
            for target_id, mtype, t_idx, c_idx in [
                (ci_id, "video", 1, v_clipindex),
                (a1_id, "audio", 1, a_clipindex),
            ]:
                lk = _se(aci, "link")
                _se(lk, "linkclipref", target_id)
                _se(lk, "mediatype", mtype)
                _se(lk, "trackindex", t_idx)
                _se(lk, "clipindex", c_idx)

            n_audio_added += 1

        injected_xml_ids.append(ci_id)
        last_end = end_seq

    # 7) Mettre a jour <duration> de la sequence si depasse
    seq_dur_el = seq_el.find('duration')
    if seq_dur_el is not None:
        try:
            current_dur = int(seq_dur_el.text or '0')
        except ValueError:
            current_dur = 0
        if last_end > current_dur:
            seq_dur_el.text = str(last_end)

    return injected_xml_ids
