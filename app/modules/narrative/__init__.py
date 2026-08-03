"""narrative — module de montage narratif (round-trip XMEML Premiere).

Portage Jalon 2 depuis EditMind_v0 (app/modules/otio_bridge/ +
app/modules/narrative_xml_inject.py). Regime reel : Option C XMEML
chirurgical (valide 2026-04-25 sur l'ancien projet) — le XML d'archive est
la source de verite, `narrative.cached_clip` un cache reconstruit au parse.
OpenTimelineIO n'est plus une dependance.

Sous-modules :
  - sequence_manager : ops principales (create_idea, import_xml_as_new_version,
    export_to_xmeml, rename_axis, preview_xml_import).
  - xml_inject : manipulation XMEML chirurgicale pour l'injection de clips IA
    (append_clips) — porte depuis narrative_xml_inject.py.
  - pathurls : normalisation/reecriture des pathurls XMEML (originaux <-> proxies)
    — extrait des seules fonctions encore utilisees de l'ancien
    routes/narrative_export.py (normalize_pathurls, rewrite_pathurls).
"""
