# 0001 — Abandon d'OTIO, adoption de l'« Option C XMEML chirurgical »

- **Date** : 2026-04-26 (décision réellement prise ; jamais consignée jusqu'ici — voir
  `2_AUDIT.md` §B, qui relève que `STRATEGY_DECISION.md` documentait encore Strategy D,
  remplacée dès le lendemain, sans document successeur).
- **Statut** : actée, en régime réel dans le code depuis le 26/04.

## Contexte

Le module narratif de l'ancien projet a changé de stratégie en deux temps rapprochés, sans que
la documentation suive :

1. **25/04 — Strategy D** : tentative de faire d'OpenTimelineIO (OTIO) le modèle pivot du
   montage narratif.
2. **26/04 — Option C (« XMEML chirurgical »)** : abandon complet d'OTIO le lendemain. Le XML
   d'archive Premiere devient la source de vérité ; `narrative.cached_clip` n'est qu'un cache
   reconstruit au parse ; `narrative_xml_inject.py` injecte les clips générés en append-only.

`sequence_manager.py` n'importe plus `opentimelineio` et ne lit/n'écrit plus de fichier `.otio`
(constats détaillés : `2_AUDIT.md` §B).

## Décision

- **Source de vérité du montage** : le XML d'archive Premiere (`xml_archive/`), pas un format
  pivot intermédiaire.
- **Cache BDD** : `narrative.cached_clip`, reconstruit par parse du XML — jamais la source.
- OTIO n'est plus une dépendance du projet, ni dans le code ni dans les requirements.

## Conséquences pour EditMind (nouveau projet)

- Le module `modules/narrative/` (portage du Jalon 2) reprend cette architecture telle quelle,
  sans réintroduire OTIO.
- Les 15 fichiers `.otio` historiques de l'ancien projet n'ont pas d'équivalent dans le nouveau
  régime — traités comme des archives à part (décision D2 du plan de refonte, non tranchée à ce
  jour).
- Toute session future qui se fierait à `STRATEGY_DECISION.md` (obsolète) repartirait sur une
  architecture morte : ce document consigne la version à jour.
