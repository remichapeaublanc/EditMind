# HISTORIQUE — trajectoire du projet

> Document factuel, sans complaisance. Objectif : éviter qu'une future session (humaine ou IA)
> ne ressuscite une piste déjà explorée et abandonnée. Les affirmations datées s'appuient sur
> `audit_archive/1_INVENTAIRE.md` et `2_AUDIT.md` (audit du 2026-08-01), eux-mêmes
> tracés `fichier:ligne` dans le code de l'ancien projet.

## Le prototype EditMind_v0 (début 2026)

Le projet naît comme outil interne pour le tournage documentaire « Documentary Project » :
cataloguer, transcrire et identifier les personnes dans les rushes vidéo d'un événement sportif
filmé par plusieurs opérateurs sur plusieurs jours (114h de rushes, données GPS de course,
plusieurs caméras). Développement en sessions courtes, sans intégration continue ni revue
systématique — le code de production a fini par vivre largement hors de tout contrôle de
version (branche `otio-integration-v2`, 28 commits d'avance sur `main`, dernier commit le
25/04/2026 ; le pivot d'architecture du lendemain n'existe dans aucun commit).

## Le pivot narratif : OTIO en deux temps (25-26 avril 2026)

Deux décisions d'architecture prises à un jour d'intervalle, documentées nulle part jusqu'à
l'audit d'août :

- **25/04 — Strategy D** : tentative de faire d'OpenTimelineIO (OTIO), un format pivot
  standard du montage vidéo, le modèle central du module narratif.
- **26/04 — abandon total, « Option C XMEML chirurgical »** : dès le lendemain, OTIO est
  abandonné. Le XML d'archive Premiere devient la source de vérité du montage ; la base de
  données ne fait que mettre en cache ce que le XML contient, reconstruit à chaque lecture.

**Ce que ce pivot laisse derrière lui** : `STRATEGY_DECISION.md` (qui documentait encore
Strategy D) n'a jamais été mis à jour — une session qui s'y fierait repartirait sur une
architecture morte depuis un jour. Quinze fichiers `.otio` (7 séquences réelles de l'époque
Strategy D) restent comme seule trace de ce montage-là, sans aucun équivalent en base de
données — traités comme des archives à part, pas comme des données actives. **Ne pas
réintroduire OTIO comme dépendance** : voir `docs/DECISIONS/0001-2026-04-26-abandon-otio-
option-c.md` pour le détail et les conséquences pour EditMind.

## La migration PyAnnote v2 avortée (20 avril 2026)

Un schéma de base de données v2 pour l'identification vocale a été créé (migration 015, 4
tables : `speakers_v2`, `diarization_runs`, `speaker_segments_v2`,
`speaker_mappings_v1_to_v2`) dans l'intention de migrer vers une nouvelle version de PyAnnote
(« community-1 »). La migration a été abandonnée le jour même
(`VOICE_ID_V2_MIGRATION_PLAN.md`), laissant un schéma orphelin sans aucune référence dans le
code vivant. Ces tables n'ont pas été reprises dans la baseline SQL d'EditMind — elles
n'existent donc plus dans le nouveau projet. **Ne pas repartir de ce schéma v2** si un besoin
similaire se présente : repartir du schéma v1 vivant (`speakers`, `speaker_clusters`, etc.).

## La console Claude, jamais fonctionnelle

Une famille d'endpoints `/claude/*` (lecture de `RESULTS.md`, `LOCK.md`) devait servir
d'assistant de développement piloté depuis l'interface, connecté à une session Claude Code
tournant sur le NAS via tmux. Documentée comme obsolète dans le CLAUDE.md de l'ancien projet
dès la « session 18 », cette fonctionnalité n'a jamais eu d'usage produit réel — c'est un outil
méta-projet (aide au développement), pas une fonctionnalité pour l'utilisateur final du
catalogue de rushes. **Non portée dans EditMind** (voir `docs/DECISIONS/0003-2026-08-02-
portage-backend.md`, abandon assumé, 3 endpoints).

## Le plan `merged_utterance`, remplacé sans arbitrage par `consolidated_segment`

Le plan de consolidation des transcriptions d'avril 2026 prévoyait une architecture hybride :
une table `merged_utterance`, avec une cascade règles-métier puis appel LLM seulement sur les
cas ambigus (~15 % des segments). Cette table **n'a jamais existé** — dans les faits, le projet
est passé à une logique 100 % LLM (chaque segment arbitré par un modèle, sans étage de règles),
matérialisée dans `transcription.consolidated_segment`. Ce remplacement n'a jamais été
documenté ni formellement arbitré : un message d'audit du 09/07/2026 signalant l'écart
(`NOTES_OPERATEUR.md:3427-3436` de l'ancien projet) est resté sans réponse jusqu'à l'audit d'août.
**Le régime réel et repris dans EditMind est le 100 % LLM** (Gemma, voir `docs/ARCHITECTURE.md`
§5) — `merged_utterance` n'est pas un chantier à raviver, c'est un plan qui n'a jamais existé
en dehors d'un document.

## Deux bugs actifs découverts en juillet, jamais corrigés avant l'audit

L'audit de juillet 2026 (`docs/audits/corrections_proposees_20260711.md` de l'ancien projet)
avait déjà identifié et rédigé le correctif pour deux bugs qui continuaient à dégrader les
données en production jusqu'à l'audit d'août :

- le reclustering automatique qui effaçait les validations humaines des clusters vocaux
  toutes les 30 minutes (« ghost clusters ») ;
- la boucle de contamination des centroïdes vocaux par une moyenne pondérée non filtrée
  combinée à une auto-validation à seuil de similarité.

Les deux correctifs, rédigés en juillet, n'avaient jamais été appliqués en août. Ils l'ont été
au portage vers EditMind (voir `docs/ARCHITECTURE.md` §6 pour le mécanisme complet, et
`docs/DECISIONS/0003-*.md` pour leur intégration au Jalon 2).

## L'audit du 2026-08-01 et la décision de refonte

Un audit en trois volets (inventaire complet, audit de fond ciblé sur 6 zones à enjeu,
vérifications croisées) a établi que le prototype fonctionnait mais reposait sur trois
fragilités structurelles : code de production hors de tout contrôle de version, deux bugs
actifs détruisant ou gaspillant du travail en continu, documentation qui contredisait le code
sur plusieurs points structurants (stack front-end, politique de redémarrage, nombre de
tables narratives, stratégie OTIO). Le produit lui-même était jugé plus proche du but qu'il
n'y paraissait — le pipeline de données et le design system v2 ont été jugés sains — mais le
moteur de recherche, raison d'être du projet, n'avait toujours aucun consommateur des données
consolidées.

Décision : ne pas continuer à patcher le prototype. Reconstruire un nouveau projet, **EditMind**
(ce dépôt), sur la même base de données PostgreSQL, en portant le code sain identifié par
l'audit et en réécrivant ce qui était contaminé — plutôt que de repartir de zéro ou de
continuer à accumuler des correctifs sur l'existant. Le plan de refonte complet est dans
`audit_archive/3_PLAN_REFONTE_EDITMIND.md` ; son exécution (chantiers 0 à 5) est
suivie chantier par chantier, avec une doc synchronisée en fin de session — la discipline
que l'audit avait justement trouvée absente dans l'ancien projet.
