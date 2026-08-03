"""pathurls — normalisation/reecriture des <pathurl> XMEML (originaux <-> proxies).

Portage Jalon 2 depuis EditMind_v0 app/routes/narrative_export.py (1 924
lignes). Ce fichier n'extrait QUE les deux fonctions encore utilisees par le
regime Option C XMEML chirurgical (cf. audit_archive/2_AUDIT.md
§B) et leurs dependances privees :

  - normalize_pathurls : standardise TOUS les pathurls d'un XMEML vers une
    cible coherente (SMB rushs <-> proxies locaux), utilisee par
    sequence_manager.export_to_xmeml.
  - rewrite_pathurls : ancienne version, asymetrique (deprecated par
    normalize_pathurls) mais toujours importee par sequence_manager pour
    compat — conservee ici a l'identique.

Le reste du fichier source (construction XMEML from scratch, bins Premiere,
masterclips, etc.) n'est plus utilise et n'est pas porte.
"""
from xml.etree import ElementTree as ET

from core import db


DEFAULT_ROOT = "/Volumes/TEMP/DEMO-SHOOT"


def rewrite_pathurls(
    xml: str,
    *,
    rushes_root: str | None = None,
    proxy_root: str | None = None,
    use_proxy: bool = False,
) -> str:
    """Reecrit les <pathurl> du XMEML produit selon les parametres.

    - rushes_root : si fourni et != DEFAULT_ROOT, remplace le prefixe
      "file://localhost{DEFAULT_ROOT}" par "file://localhost{rushes_root}" dans
      les pathurl. Permet de pointer vers un disque externe.

    - use_proxy + proxy_root : si True, transforme les pathurl des rushs
      (ceux sous /RUSHES/) en pointant vers proxy_root + suffixe _proxy.mp4.
      Les autres fichiers (musique sous /ELEMENTS/Artlist/) ne sont pas
      proxifies.

      Ex transformation rush :
        in  : file://localhost/Volumes/TEMP/LRT2026/RUSHES/.../FX6_TIGRE4424.MXF
        out : file://localhost{proxy_root}/.../FX6_TIGRE4424_proxy.mp4

    Args:
        xml : chaine XMEML a reecrire.
        rushes_root : nouveau chemin racine pour les rushs (defaut : DEFAULT_ROOT).
        proxy_root : chemin racine des proxies (utilise uniquement si use_proxy).
        use_proxy : si True, transforme les rushs en proxies.

    Returns:
        XMEML reecrit (string).
    """
    from urllib.parse import quote, unquote

    DEFAULT_RUSHES_PREFIX_URI = f"file://localhost{DEFAULT_ROOT}/RUSHES"

    root = ET.fromstring(xml)

    for f in root.iter("file"):
        pathurl_el = f.find("pathurl")
        if pathurl_el is None or not pathurl_el.text:
            continue
        url = pathurl_el.text
        is_rush = url.startswith(DEFAULT_RUSHES_PREFIX_URI)

        if use_proxy and is_rush and proxy_root:
            # Transformation rush -> proxy : 3 changements (racine, suffix, extension)
            decoded = unquote(url)
            # Extraire le rel_path apres /RUSHES/
            rel_path = decoded.replace(f"file://localhost{DEFAULT_ROOT}/RUSHES/", "", 1)
            # Modifier le filename : {stem}{ext} -> {stem}_proxy.mp4
            from pathlib import PurePosixPath
            p = PurePosixPath(rel_path)
            new_name = p.stem + "_proxy.mp4"
            new_rel = str(p.parent / new_name) if str(p.parent) != "." else new_name
            new_full = proxy_root.rstrip("/") + "/" + new_rel
            new_url = "file://localhost" + quote(new_full, safe="/:")
            pathurl_el.text = new_url
            # MAJ <name> du file
            name_el = f.find("name")
            if name_el is not None:
                name_el.text = new_name
        elif rushes_root and rushes_root != DEFAULT_ROOT:
            # Changement de racine simple (sans proxy)
            new_url = url.replace(
                f"file://localhost{DEFAULT_ROOT}",
                f"file://localhost{rushes_root.rstrip('/')}"
            )
            pathurl_el.text = new_url

    return ET.tostring(root, encoding="unicode")




# ============================================================================
# normalize_pathurls — refonte 2026-04-26 (probleme paths mixes proxy/SMB)
#
# Probleme : rewrite_pathurls() ne reconnait que le prefixe SMB original.
# Apres un round-trip Premiere en mode proxy, les pathurls sont en /PROXIES/
# et rewrite_pathurls n'arrive plus a les retransformer en SMB (asymetrie).
#
# Solution : canonicaliser chaque pathurl vers un rel_path neutre (sans
# prefixe machine, sans suffixe _proxy), puis reconstruire selon la cible.
#
# Patterns reconnus :
#   - SMB rush     : contient /RUSHES/ (ex /Volumes/TEMP/LRT2026/RUSHES/...)
#   - Proxy rush   : contient /PROXIES/ + suffixe _proxy.mp4
#   - External     : musique /ELEMENTS/, .prproj, autres -> ne PAS toucher
# ============================================================================

def _extract_canonical_rel_path(pathurl: str) -> tuple[str | None, str]:
    """Extrait le rel_path canonique (sans prefixe machine, sans _proxy) d'un
    pathurl XMEML, et identifie le type de fichier.

    Patterns :
      - "/.../RUSHES/PARTICIPANTS/X.MP4"           -> ("PARTICIPANTS/X.MP4", "rush")
      - "/.../PROXIES/PARTICIPANTS/X_proxy.mp4"    -> ("PARTICIPANTS/X", "proxy")
      - "/.../ELEMENTS/Artlist.../music.mp3"       -> (None, "external_music")
      - "/.../Desktop/foo.prproj"                  -> (None, "external_project")
      - autre                                       -> (None, "external_unknown")

    Returns:
        (rel_path_canonique, file_type)
        rel_path est sans extension pour les proxies (l ext originale doit etre
        recuperee via lookup BDD).
    """
    from urllib.parse import unquote
    from pathlib import PurePosixPath

    decoded = unquote(pathurl)
    if decoded.startswith("file://localhost"):
        decoded = decoded[len("file://localhost"):]

    # 1) Detection rush SMB
    if "/RUSHES/" in decoded:
        rel = decoded.split("/RUSHES/", 1)[1]
        return (rel, "rush")

    # 2) Detection proxy
    if "/PROXIES/" in decoded:
        rel_with_proxy = decoded.split("/PROXIES/", 1)[1]
        p = PurePosixPath(rel_with_proxy)
        # Cas typique : suffixe _proxy.mp4
        if p.stem.endswith("_proxy") and p.suffix.lower() == ".mp4":
            stem_canonical = p.stem[: -len("_proxy")]
            parent_str = str(p.parent)
            rel = f"{parent_str}/{stem_canonical}" if parent_str != "." else stem_canonical
            return (rel, "proxy")
        # Cas atypique (proxy sans suffixe _proxy) : on garde tel quel
        return (rel_with_proxy, "proxy")

    # 3) Externes connus -> ne pas toucher
    if "/ELEMENTS/" in decoded:
        return (None, "external_music")
    if decoded.endswith(".prproj"):
        return (None, "external_project")

    return (None, "external_unknown")


def _lookup_original_filename(rel_path_canonical: str) -> str | None:
    """Pour un rel_path canonique extrait d un pathurl proxy (sans extension),
    retrouve le filename complet (avec extension originale .MP4 / .MXF / .insv
    / etc.) via lookup BDD `public.files`.

    Args:
        rel_path_canonical : ex "PARTICIPANTS/FEDERICO-69/.../VID_xxx_012"
                             (sans extension)

    Returns:
        Filename complet (ex "VID_xxx_012.insv") ou None si introuvable.
    """
    from pathlib import PurePosixPath

    p = PurePosixPath(rel_path_canonical)
    expected_bdd_prefix = f"RUSHES/{rel_path_canonical}."  # rel_path BDD commence par RUSHES/

    with db.get_db() as conn:
        # Match exact via rel_path LIKE (avec point pour eviter les faux match)
        row = conn.execute(
            "SELECT filename FROM files WHERE rel_path LIKE ? LIMIT 1",
            (f"{expected_bdd_prefix}%",)
        ).fetchone()
    if row:
        return row["filename"]

    # Fallback : recherche par stem seul (moins precis mais plus tolerant)
    stem = p.name
    with db.get_db() as conn:
        row = conn.execute(
            "SELECT filename FROM files WHERE filename LIKE ? LIMIT 1",
            (f"{stem}.%",)
        ).fetchone()
    return row["filename"] if row else None


def _build_new_pathurl(
    rel_path_canonical: str,
    file_type: str,
    mode: str,
    rushes_root: str,
    proxy_root: str | None,
) -> str | None:
    """Construit le nouveau pathurl selon le mode demande.

    Args:
        rel_path_canonical : sans prefixe machine, sans _proxy.mp4 si proxy
        file_type : "rush" ou "proxy" (canonicalise)
        mode : "originals" ou "proxies"
        rushes_root : prefixe pour les originaux (ex "/Volumes/TEMP/LRT2026/RUSHES")
        proxy_root : prefixe pour les proxies (ex "/Users/.../PROXIES")

    Returns:
        Nouveau pathurl encode URI, ou None si reconstruction impossible
        (ex : proxy sans match BDD pour retrouver l extension originale).
    """
    from urllib.parse import quote
    from pathlib import PurePosixPath

    if mode == "originals":
        # Pour reconstruire l original :
        #   - si on vient d un rush (rel_path a deja l extension), on garde tel quel
        #   - si on vient d un proxy (rel_path sans extension), on lookup BDD
        if file_type == "proxy":
            # rel_path_canonical = "PARTICIPANTS/.../VID_xxx" (sans ext)
            original_filename = _lookup_original_filename(rel_path_canonical)
            if not original_filename:
                return None  # ne peut pas reconstruire
            p = PurePosixPath(rel_path_canonical)
            parent = str(p.parent)
            rel = f"{parent}/{original_filename}" if parent != "." else original_filename
        else:
            # rush -> rel_path_canonical contient deja l extension
            rel = rel_path_canonical
        full = f"{rushes_root.rstrip('/')}/{rel.lstrip('/')}"
        return f"file://localhost{quote(full, safe='/:')}"

    elif mode == "proxies":
        if not proxy_root:
            return None
        # Construire le proxy :
        #   - si on vient d un rush (rel_path a une extension), on remplace par _proxy.mp4
        #   - si on vient d un proxy (rel_path sans ext), on rajoute simplement _proxy.mp4
        p = PurePosixPath(rel_path_canonical)
        if file_type == "rush":
            new_stem = p.stem + "_proxy"
        else:  # proxy : rel_path a deja le stem sans _proxy
            new_stem = p.name + "_proxy"
        parent = str(p.parent)
        new_name = new_stem + ".mp4"
        new_rel = f"{parent}/{new_name}" if parent != "." else new_name
        full = f"{proxy_root.rstrip('/')}/{new_rel.lstrip('/')}"
        return f"file://localhost{quote(full, safe='/:')}"

    else:
        raise ValueError(f"Invalid mode: {mode}")


def normalize_pathurls(
    xml: str,
    *,
    mode: str = "originals",
    rushes_root: str = "/Volumes/TEMP/DEMO-SHOOT/RUSHES",
    proxy_root: str | None = None,
) -> tuple[str, dict]:
    """Standardise TOUS les pathurls du XMEML vers une cible coherente.

    Contrairement a rewrite_pathurls() (deprecated, asymetrique), cette
    fonction canonicalise d abord chaque pathurl puis le reconstruit selon
    le mode, ce qui permet :
      - Proxy -> SMB (impossible avec rewrite_pathurls)
      - Proxy -> Proxy (autre proxy_root)
      - SMB -> Proxy
      - SMB -> SMB (autre rushes_root)

    Les fichiers externes (musique, projets Premiere, fichiers atypiques)
    sont preserves tels quels.

    Args:
        xml : XMEML string
        mode : "originals" (rushs SMB) ou "proxies" (proxies locaux)
        rushes_root : prefixe rushs (default = mount SMB Mac classique)
                      DOIT inclure "/RUSHES" a la fin
        proxy_root : prefixe proxies (requis si mode=proxies)

    Returns:
        (xml_modifie, stats) ou stats = {
            "normalized": int,    # nb pathurls reecrits
            "external": int,      # nb pathurls externes preserves
            "warnings": [...],    # paths non reconnus ou non reconstructibles
        }
    """
    if mode not in ("originals", "proxies"):
        raise ValueError(f"mode must be 'originals' or 'proxies', got {mode!r}")
    if mode == "proxies" and not proxy_root:
        raise ValueError("proxy_root required when mode='proxies'")

    root = ET.fromstring(xml)
    stats = {"normalized": 0, "external": 0, "warnings": []}

    for f in root.iter("file"):
        pathurl_el = f.find("pathurl")
        if pathurl_el is None or not pathurl_el.text:
            continue

        original_url = pathurl_el.text
        rel_path, file_type = _extract_canonical_rel_path(original_url)

        if rel_path is None:
            # Externe ou non reconnu -> on laisse tel quel
            stats["external"] += 1
            if file_type == "external_unknown":
                stats["warnings"].append(
                    f"Unrecognized pathurl pattern, kept as-is: {original_url}"
                )
            continue

        new_url = _build_new_pathurl(
            rel_path, file_type, mode, rushes_root, proxy_root
        )
        if new_url is None:
            stats["warnings"].append(
                f"Cannot rebuild pathurl for {file_type} (BDD lookup failed?): {original_url}"
            )
            continue

        if new_url != original_url:
            pathurl_el.text = new_url

            # MAJ du <name> du fichier pour coherence visuelle Premiere
            name_el = f.find("name")
            if name_el is not None:
                from urllib.parse import unquote
                from pathlib import PurePosixPath
                new_filename = PurePosixPath(unquote(new_url)).name
                name_el.text = new_filename

            stats["normalized"] += 1

    return ET.tostring(root, encoding="unicode"), stats
