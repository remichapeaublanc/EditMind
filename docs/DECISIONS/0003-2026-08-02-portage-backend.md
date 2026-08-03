# 0003 — Portage du backend : éclatement du monolithe en 8 routers par domaine

- **Date** : 2026-08-02
- **Statut** : actée (Jalon 2 — Portage du noyau backend, `3_PLAN_REFONTE_EDITMIND.md`
  Chantier 2). Portage terminé, couture (recollage post-portage par domaines) intégrée.

## Contexte

L'ancien projet exposait toute son API HTTP depuis un unique fichier, `app/routes/api.py`
(6285 lignes), plus `narrative_api.py`, `narrative_sequences.py`, `narrative_export.py`.
L'inventaire (`1_INVENTAIRE.md`) et l'audit (`2_AUDIT.md` §D) documentent les conséquences :
aucune frontière de domaine, 25 réimplémentations divergentes de la connexion BDD dans les
scripts satellites, et une dérive doc/code que ce portage devait ne pas reproduire.

Le portage a été exécuté par 5 lots parallèles (un par domaine), chaque lot devant : reprendre
les endpoints tels quels côté comportement (mêmes chemins, mêmes réponses), migrer les imports
vers `core.db`/`core.config`, documenter dans le docstring du fichier ses choix de rattachement
et ses exclusions. Une passe de couture a ensuite recollé les endpoints tombés entre deux lots.

## Décision : 8 routers par domaine

`app/main.py` monte, dans cet ordre, 8 modules de `app/routers/` : `files`, `pages`,
`persons`, `voice`, `gps`, `transcription`, `narrative`, `search`. Répartition (comptage
`grep -c '@router\.'`) :

| Router | Endpoints | Domaine |
|---|---|---|
| `voice.py` | 51 | Clusters, cluster-groups, voice-id, selfies |
| `files.py` | 35 | Fichiers, pipeline (index/analyse/extraction/transcription), export, corpus, proxy |
| `narrative.py` | 24 | Séquences XMEML, arcs, actes |
| `persons.py` | 11 | CRUD personnes, claims |
| `gps.py` | 10 | Traces GPS, trackers, co-présence |
| `transcription.py` | 3 | Consultation transcriptions (lecture seule) |
| `search.py` | 1 | Recherche plein texte |
| `pages.py` | 0 | Stub, pages HTML à venir (Chantier 3) |

Total : 135 endpoints actifs, contre 121 dénombrés dans le monolithe source par le lot fichiers
(comptage exhaustif — l'écart s'explique par les endpoints de couture ajoutés après coup, voir
plus bas, et par le fait que ce chiffre ne couvre pas les domaines narratif/GPS/persons
dénombrés séparément par leurs lots respectifs).

## Arbitrages de propriété en cas de doublon apparent

Le découpage par domaine crée des cas où un endpoint touche plusieurs tables ou porte un
préfixe trompeur. Chaque arbitrage est documenté dans le docstring du router qui a hérité de
l'endpoit ; résumé des cas non triviaux :

- **`GET /validate/count`** : préfixe partagé avec les endpoints claims, mais opère en
  pratique sur `speaker_clusters`. Porté deux fois par erreur pendant le portage parallèle
  (`files.py` et `persons.py`) ; dédoublonné à la couture — retiré de `persons.py`, seule la
  version de `persons.py` fait référence désormais (`files.py:656` documente le renvoi).
- **`GET /files/{file_id}/claims`** : lit la table `claims`, mais rattaché à `files.py` (pas
  `persons.py`) car l'URL et l'usage (onglet Claims du panneau de détail fichier) en font un
  endpoint fichiers. `persons.py` documente explicitement cette exclusion.
- **`GET /persons/detail`** et **`GET /validate/queue`** : préfixe `/persons` ou `/validate`,
  mais opèrent sur `speaker_clusters`/`persons.voice_centroid` — rattachés à `voice.py`
  (« couture », ajoutés en fin de fichier), pas à `persons.py`, qui documente l'exclusion.
- **`GET /proxy/segment`** et **`GET /proxy/file/{id}`** : `/proxy/segment` prend un paramètre
  `speaker_label` qui pourrait suggérer le domaine voix, mais les deux endpoints sont
  construits sur `proxy_utils.py` (transcodage ffmpeg/VAAPI) — rattachés à `files.py`,
  propriétaire de cette infrastructure. `voice.py` documente l'exclusion.
- **`GET /gps/trackers`** : la source le définissait **deux fois** (`api.py:2865` et
  `api.py:3126`, même nom de fonction Python `gps_trackers_list`). FastAPI/Starlette route sur
  la première définition enregistrée qui matche — la version de la ligne 3126 était donc du
  code mort inatteignable en pratique dans l'ancien projet. Seule la version 2865 (avec stats
  agrégées) a été portée dans `gps.py` ; l'autre n'a pas d'équivalent, ce n'est pas un oubli.
- **`GET /dashboard`** et **`GET /timing/days`, `GET /timing/day/{day_label}`** (timeline
  Premiere multi-caméra) : restés sans propriétaire évident après le portage initial des 5
  lots (agrégat cross-domaine pour le premier, dépendance à `premiere_sequences` /
  `file_timing_resolved` pour les seconds) — rattachés à `files.py` à la couture.

## Abandons assumés

Neuf endpoints de l'ancien monolithe n'ont pas d'équivalent dans EditMind, répartis en deux
familles :

1. **Famille `/voice/*` legacy (6 endpoints)** — workflow pré-clustering
   (`speakers_to_embed`/`voice_references`, orchestré historiquement par un
   `poll_and_embed.py` externe à ce repo). Non repris car aucun audit ni aucune section « sain
   à reprendre » de `2_AUDIT.md` §C ne le mentionne — le pipeline vivant réel passe par
   `ingest_diar.py` + les tables `speakers`/`speaker_clusters`, pas par cette famille.
   **Enquête terminée le 2026-08-02, abandon confirmé** : une seule page appelait ces
   endpoints (`voice_validation.html`, encore routée sur `/voice-validation`), et la table de
   travail du workflow, `speakers_to_embed`, est **vide** dans la sauvegarde du 2026-08-02.
   La fonction couverte par ce workflow (attribuer un locuteur à une personne) est intégralement
   assurée par le workflow actuel par clusters. Conséquence pour le Jalon 3 : la page
   `voice_validation` n'est **pas** migrée — il n'y a pas de page de remplacement à écrire,
   les pages `voice_id*` et `voice_clusters` couvrent déjà le besoin.
   **✅ Abandon validé par Rémi le 2026-08-02.**

   *Trace de débogage — si un jour quelque chose « ne marche plus » autour de la validation
   vocale, vérifier d'abord ceci.* Ce qui n'existe volontairement plus dans le nouveau
   EditMind : la page `/voice-validation` (template `voice_validation.html`, jamais porté)
   et les 6 endpoints `GET /api/voice/files`, `GET /api/voice/files/{id}/diarization`,
   `GET /api/voice/audio/{id}`, `POST /api/voice/validate`, `GET /api/voice/persons`,
   `GET /api/voice/queue` (anciennement `api.py:1368-1620`). Toute requête vers ces adresses
   renverra 404 : c'est normal, pas une régression. La table `speakers_to_embed` reste en
   base (vide) — candidate à un DROP lors d'un futur nettoyage de schéma. Le remplaçant
   fonctionnel est le workflow par clusters : pages `voice-persons`/`voice-candidates`/
   `voice-clusters`, endpoints `/api/voice-id/*` et `/api/clusters/*`.
2. **Famille `/claude/*` (3 endpoints, `GET`/`POST`/`GET`)** — assistant Claude Code
   NAS/tmux (lecture de `RESULTS.md`, `LOCK.md`). Fonctionnalité méta-projet (assistance au
   développement, pas au produit), documentée comme obsolète dans le CLAUDE.md de l'ancien
   projet (session 18) et sans rapport avec le domaine média. Abandon considéré définitif.

**Distinct des abandons** : 3 endpoints (`GET /validate/claims`, `GET /validate/summary`,
`POST /claims`) que `2_AUDIT.md`/le lot fichiers avaient identifiés comme morts (zéro appel
`fetch()` dans les templates/JS source) ont malgré tout été **portés par précaution** dans
`persons.py`, plutôt qu'abandonnés — au cas où un usage non détecté par le grep exhaustif
existerait. Ce ne sont donc pas des abandons : le code existe, seulement sans consommateur
connu.

## Correctifs de bugs intégrés au portage

Trois correctifs identifiés par l'audit (`2_AUDIT.md`, priorité 0) ont été appliqués pendant
le portage plutôt que reportés à une session ultérieure — le détail technique complet est dans
`docs/ARCHITECTURE.md` §6 :

- **P0-1 (reclustering écrasant les validations)** : `scripts/voice/ingest_diar.py::
  run_clustering()` exclut désormais explicitement les speakers déjà membres d'un cluster non
  `pending`, avec garde-fou d'invariant (`--allow-orphans`).
- **P0-2 (contamination des centroïdes)** : `app/modules/voice_helpers.py` centralise le calcul
  du centroïde (medoid + cascade de pureté) pour les 3 endpoints de `voice.py` qui touchaient
  `voice_centroid` ; l'auto-validation à similarité > 0.90 a été supprimée.
- **Payload Gladia mal reconstruit** (bug de portage introduit puis corrigé au Jalon 1, avant
  ce lot backend) : `app/core/config.py::_inject_vocabulary()` reconstruit l'imbrication
  `custom_vocabulary`/`custom_vocabulary_config` exacte attendue par l'API Gladia — une version
  antérieure injectait le vocabulaire à plat, produisant un payload structurellement différent
  de l'ancien projet.
- **Bug `DB_HOST`/`PG_HOST`** (`2_AUDIT.md` §D) : purgé — tous les scripts portés utilisent
  exclusivement `editmind_client`, qui ne lit que `PG_HOST` et n'a plus de fallback silencieux
  sur une IP en dur (voir `docs/DECISIONS/0002-*.md`).

## Conséquences

- Toute nouvelle route doit être ajoutée au router de son domaine, jamais à un fichier
  transverse — le risque de retomber sur un monolithe est structurellement écarté par cette
  organisation, pas seulement par convention.
- La famille `/voice/*` legacy est abandonnée sur preuves (enquête du 2026-08-02 : une seule
  page consommatrice, table de travail vide, fonction couverte ailleurs). Si un besoin
  ressurgissait, ce serait à reconstruire dans le workflow par clusters, pas à ressusciter tel quel.
- Les 3 endpoints morts conservés par précaution dans `persons.py` sont candidats à suppression
  si une future session confirme qu'ils n'ont réellement aucun consommateur, côté nouveau
  front-end v2 cette fois (le grep du portage n'a vérifié que l'ancien front-end).
