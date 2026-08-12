# ARCHITECTURE — EditMind

> Document technique. Décrit ce qui EST dans le code au **2026-08-11** (Jalons 1 à 4 terminés,
> fondation, backend porté, interface v2 généralisée, déployé et vérifié en production sur le
> serveur unRAID, **refonte du module d'identification vocale en 6 lots — lots 1-5 commités le
> 2026-08-08, lot 6 = nettoyage + resynchronisation doc**). Toute affirmation ci-dessous est
> vérifiable dans le code référencé ; les points non tranchés sont signalés comme tels plutôt
> qu'inventés. Seul le Chantier 4 du plan (moteur de recherche) reste à construire — voir §7.

## 1. Vue d'ensemble

EditMind est un moteur de recherche destiné à retrouver un plan précis dans un très gros
corpus de rushes documentaire (114h de vidéo, projet Documentary Project) à partir d'une
question en langage naturel : qui parle, quand, où, de quoi. Le produit final — la page de
recherche elle-même — **n'existe pas encore** (voir §7) ; ce qui existe est la chaîne de
production des données qu'elle interrogera :

```
RUSHES vidéo (7 To)
  → indexation (métadonnées ffprobe, vignettes)
  → analyse audio (RMS, détection de parole, priorité)
  → extraction du meilleur canal audio → FLAC
  → transcription Gladia (cloud) [+ Whisper local en secours]
  → diarisation PyAnnote (qui parle, en dehors de ce repo — produit des .diar.json)
  → ingestion + clustering des voix → identification des personnes
  → consolidation tri-source (Gladia + Whisper + PyAnnote → texte + métadonnées narratives)
  → embeddings sémantiques
  → [recherche — pas encore construite]
```

En parallèle, un module narratif permet de composer un montage (séquences, actes, arcs) à
partir de ce corpus, avec Premiere Pro comme éditeur externe (échange par XML).

EditMind est la reconstruction propre d'un premier prototype, **EditMind_v0**, dont l'audit
du 2026-08-01 (`audit_archive/2_AUDIT.md`) a montré un cœur de pipeline sain mais
contaminé par deux bugs actifs, un monolithe API de 6285 lignes, et une dérive doc/code. Le
principe de la refonte : reprendre le code sain tel quel, réécrire le contaminé, documenter
en continu. Voir `docs/DECISIONS/0002-2026-08-02-fondation-editmind.md` pour les choix de
fondation et `docs/DECISIONS/0003-2026-08-02-portage-backend.md` pour l'éclatement du
monolithe.

## 2. Infrastructure

- **Un seul container applicatif**, `editmind` (FastAPI, port 9010), construit depuis
  `Dockerfile` (Python 3.11-slim + ffmpeg + pilote VAAPI Intel pour le transcodage matériel).
  Le package `editmind_client` (voir §4) est installé dans l'image avant les dépendances web.
- **PostgreSQL 16 + pgvector séparé**, service `EditMind_DB` (template Unraid Community
  Applications), **non géré par ce `docker-compose.yaml`** — rattaché uniquement par le réseau
  Docker externe `editmind_net`, résolu par DNS interne (`PG_HOST=EditMind_DB`). C'est la base
  de production **`editmind`** (utilisateur `editmind_user`), renommée depuis `editmind_legacy`
  par la décision **D5 du plan de refonte, tranchée et exécutée** — les données ont été
  conservées pendant le renommage (voir `docs/DECISIONS/0002-*.md`).
- **Volumes**, avec une logique lecture-seule / lecture-écriture stricte (`docker-compose.yaml`) :
  - `app/` et `scripts/` : `:ro` — le déploiement se fait par rebuild/pull, pas par édition live
    du code en place. `scripts/` est monté **à la racine du container, `/scripts`** (pas sous
    `/app/scripts`) — trouvé au premier déploiement réel : Docker ne peut pas créer un point de
    montage imbriqué dans un point de montage déjà `:ro`. Requis par les endpoints voix qui
    relancent `score_clusters.py` / `compute_candidates.py` / `group_clusters.py` en
    sous-processus (voir §5 et la note d'infrastructure de `routers/voice.py`).
  - `config/` et `data/` : `:rw` (config applicative, vignettes générées, etc.).
  - `/lrt/RUSHES` et `/lrt/SOUNDS` : **`:ro`** — les rushes sont irremplaçables, le code n'y
    écrit jamais (correction du bug hérité où l'ancien projet montait `/lrt` entièrement en
    écriture, `2_AUDIT.md` §E point P0-4).
  - `/lrt/EXTRACT`, `/lrt/TRANSCRIPT`, `/lrt/TRANSCRIPT_WHISPER`, `/lrt/SELFIES` : `:rw` —
    données dérivées, régénérables si perdues.
- **Réseau** : `editmind_net`, externe, non versionné dans ce repo — doit être rattaché à
  `EditMind_DB` via l'UI Unraid pour que le container la résolve par DNS.
- **Healthcheck** : sonde HTTP sur `GET /healthz` (définie dans `app/main.py`), intervalle 30s,
  3 tentatives, `start_period` 20s.
- **Restart policy** : `on-failure:5` — un service qui échoue en boucle s'arrête après 5
  tentatives, au lieu de tourner indéfiniment en silence comme l'ancien `unless-stopped`
  (`2_AUDIT.md` §E ; décision actée en `0002-*.md`).
- **Ressources** : `mem_limit: 32g`, `mem_reservation: 2g` ; logs JSON rotatifs (10 Mo × 3
  fichiers) ; accès `/dev/dri` monté pour le transcodage VAAPI.
- **Deux environnements Python distincts, documentés explicitement** : l'image web
  (`requirements.txt`, épinglé : FastAPI, psycopg2, numpy/scipy...) ne contient ni les
  bibliothèques ML (`torch`, `pyannote.audio`, `mlx-whisper`) ni le client Gemma
  (`google-genai`) — ces dépendances vivent dans `requirements-ml.txt`, installées à la main
  sur le Mac ou l'hôte NAS pour les scripts batch qui en ont besoin. C'est une séparation
  assumée (décision `0002-*.md`), pas un oubli.

## 3. Données

PostgreSQL est organisé en **trois schémas** (`migrations/001_baseline.sql`, 60 tables créées
à la baseline ; 5 supprimées comme mortes et vides par `migrations/003_cleanup_dead_tables.sql`
après vérification — voir §6 pour le détail de ce nettoyage). Elles se répartissent ainsi :

### `public` — le catalogue (le plus gros schéma)

- **Fichiers/média** : `files` (une ligne par rush — chemin, métadonnées techniques ffprobe,
  et une colonne `status_*` par étape du pipeline : `status_index`, `status_analyze`,
  `status_extract`, `status_transcribe`, plus `vision_status`/`audio_status`/`speaker_status`
  pour les étapes downstream), `jobs`, `video_frames`.
- **Personnes et claims** : `persons` (identité — nom, rôle, dossard, plaque, et les colonnes
  `voice_centroid`/`voice_embedding` (vecteurs 256D) utilisées pour l'identification vocale) ;
  `claims` — le mécanisme central de traçabilité des déductions (voir encadré ci-dessous) ;
  `llm_analyses`, `decisions`.
- **Voix** (identification vocale) : `speakers` (une occurrence de voix détectée par
  PyAnnote), `speaker_clusters` / `speaker_cluster_members` / `speaker_cluster_groups`
  (regroupement et statut `pending`/`validated`/`incertain`/...), `speaker_candidates`
  (suggestions scorées speaker→personne), `speaker_segments`, `voice_references`,
  `speakers_to_embed` (famille legacy, voir `docs/DECISIONS/0003-*.md`).
- **GPS** : `gps_points`, `gps_tracks`, `gps_trackers`, `gps_copresence` (co-présence
  pré-calculée entre trackers), `tracker_switches`, `checkpoint_passages`, `trophy_points`,
  `race_results`, `race_alerts` — spécifiques au contexte course de l'événement filmé.
- Divers : `locations`, `scenes`/`file_scenes`, `themes`/`file_themes`, `sessions`,
  `team_members`/`teams`, `person_selfies` (empreintes vocales de référence uploadées),
  `camera_tc_offsets`/`file_tc_sources`/`file_timing_resolved` (recalage timecode multi-caméra),
  `premiere_clips`/`premiere_sequences` (import legacy, distinct du schéma `narrative`),
  `narrative_threads`/`sequence_threads`, `audio_segments`, `operator_tracker_map`.

### `narrative` — le montage (Option C XMEML)

- **`sequence`** : une séquence de montage (axe narratif, version, statut, et surtout
  `xml_source_path` — le chemin vers le XML d'archive Premiere qui est la **source de vérité**
  du montage, pas la base).
- **`cached_clip`** : cache reconstruit à chaque parse du XML, jamais une source primaire.
- **`act`**, **`narrative_arc`** : structuration narrative (actes, arcs) au-dessus des séquences.
- 4 autres tables créées à la baseline (`clip_link`, `theme`, `narrative_link`,
  `verification_report`) étaient mortes (jamais lues ni écrites, confirmées vides) et ont été
  supprimées par `migrations/003_cleanup_dead_tables.sql`.
- Voir `docs/DECISIONS/0001-2026-04-26-abandon-otio-option-c.md` pour l'historique de ce choix
  d'architecture (abandon d'OpenTimelineIO le 26/04/2026) et §6 ci-dessous pour le mécanisme.

### `transcription` — le socle du futur moteur de recherche

- `gladia_segment` / `gladia_summary` : transcription cloud brute.
- `whisper_segment` : transcription locale (MLX Whisper), utilisée en comparaison/secours.
- `comparison_flag` : écarts détectés entre Gladia et Whisper (hallucination, divergence
  majeure...).
- **`consolidated_segment`** : le texte consolidé final (arbitrage LLM entre les 3 sources),
  avec `narrative_rating` (score 0-5 d'intérêt narratif), tags, mentions de personnes, et
  l'embedding sémantique (1024D, `multilingual-e5-large`). C'est la table que le futur moteur
  de recherche devra interroger — aujourd'hui, ~61 000 segments y sont déjà consolidés
  (`scripts/transcription/README.md`) mais **aucun endpoint ne les lit encore** (voir §7).
  Contrainte `UNIQUE (file_id, start_s, end_s)` ajoutée par `migrations/002_*.sql` pour rendre
  la reprise après crash idempotente (l'ancien projet ne l'avait pas).

### Le principe des `claims`

Table centrale (`public.claims`) : chaque déduction automatique ou humaine sur une entité
(fichier, personne...) — présence, identité vocale, etc. — est une ligne scorée
(`confidence`, `source_type`, `status`), **jamais modifiée en place**, seulement rejetée
(`status = 'rejected'`) ou remplacée par un nouveau claim (`status = 'superseded'`). Ce
principe protège la traçabilité : on sait toujours quelle source a produit quelle affirmation
et avec quelle confiance.

**Deux exceptions assumées et documentées** (identifiées par l'audit, `2_AUDIT.md` §D, et
conservées avec justification écrite au portage) :

1. `PUT /persons/link-claims` (`app/routers/persons.py`) fait un `UPDATE` en place sur
   `claims.value_ref_id` — mais uniquement pour **résoudre** une référence jusque-là `NULL`
   vers une personne identifiée, jamais pour réécrire une valeur métier déjà posée
   (`value_text`/`value_int`/`value_json` ne bougent pas). Traçabilité ajoutée au portage :
   `validated_by`/`validated_at` sont désormais renseignés (l'ancien code ne les écrivait pas).
2. `scripts/claims/aggregate_claims.py` écrase `claims.aggregated_confidence` à chaque
   exécution — mais cette colonne n'est pas la valeur métier du claim, c'est un **champ
   dérivé** recalculable à tout moment à partir des claims frères actifs du même groupe (comme
   une colonne matérialisée). L'écraser sans créer de nouveau claim est donc sans perte
   d'information.

## 4. Backend

FastAPI (`app/main.py`), montage dynamique de **8 routers par domaine** (`app/routers/`), qui
remplacent le monolithe `routes/api.py` de 6285 lignes de l'ancien projet. Nombre d'endpoints
par router (compté par `grep -c '@router\.'`) :

| Router | Endpoints | Domaine |
|---|---|---|
| `voice.py` | 63 | Clusters, cluster-groups, voice-id, selfies, dashboard erreurs d'identification |
| `files.py` | 35 | Stats, indexation, analyse, extraction, transcription (déclenchement), export, corpus, vignettes/proxy vidéo, dashboard, timing |
| `narrative.py` | 25 | Séquences (Option C XMEML), arcs, actes |
| `persons.py` | 11 | CRUD personnes, résolution de claims (`link-claims`), claims génériques |
| `gps.py` | 10 | Traces GPS, trackers, co-présence, points trophy |
| `transcription.py` | 3 | Consultation des transcriptions (résumé, détail, usage) — lecture seule |
| `search.py` | 1 | Recherche plein texte dans `transcript_preview` (filtres portés par `files.py`) |
| `pages.py` | 3 | Sert les pages HTML v2 (`/`, `/styleguide`, et le mappage `/v2/{slug}` générique avec 21 slugs enregistrés dans `PAGES`, 20 pages réellement présentes — le slug `gps` n'a pas de template et rend le placeholder, voir §8) |

**Réconciliation des comptages** (question laissée ouverte lors de la rédaction, tranchée
depuis) : le total de **151 endpoints déclarés sur 8 routers** ne se compare pas directement aux
121 endpoints du monolithe `routes/api.py`, parce que les deux ensembles n'ont pas la même
origine : les endpoints des routers en `/api` proviennent bien d'`api.py` (121 moins les 9
abandons documentés, moins une route qui y était définie deux fois et dont la seconde définition
était inatteignable), tandis que ceux de `narrative.py` proviennent de deux **autres** fichiers de
l'ancien projet (`routes/narrative_sequences.py` et `routes/narrative_api.py`). S'y ajoutent les
endpoints introduits par la refonte voix (qui font passer `voice.py` à 63). Vérification
indépendante à l'assemblage réel de l'application (mesurée dans le container en production le
2026-08-11) : **156 routes portant une méthode HTTP, pour 147 chemins distincts** — l'écart de 9
vient des chemins servant plusieurs méthodes (par exemple `GET` et `POST` sur la même URL), pas de
doublons. Les 5 routes qui s'ajoutent aux 151 déclarations `@router.*` sont techniques :
`/healthz`, `/docs`, `/redoc`, `/openapi.json` et le montage des fichiers statiques.

Le détail complet des décisions de rattachement (quel router porte quel endpoint quand
plusieurs domaines se recoupent) et des endpoints délibérément non portés est dans
`docs/DECISIONS/0003-2026-08-02-portage-backend.md`.

**Modules** (`app/modules/`) :
- `indexer.py`, `analyzer.py`, `extractor.py`, `transcriber.py`, `exporter.py` — le pipeline
  fichiers (voir §5).
- `voice_helpers.py` — implémentation unique du calcul de centroïde vocal de référence
  (medoid + cascade de pureté), partagée par les 3 endpoints de `voice.py` qui touchent
  `persons.voice_centroid` (voir §6, correctif P0-2).
- `consolidation/` — pipeline de consolidation tri-source (`aligner.py`, `prompt_builder.py`,
  `llm_client_gemini.py`), voir §5.
- `narrative/` — `sequence_manager.py` (orchestration BDD ↔ XMEML) et `xml_inject.py`
  (injection de clips IA en append-only), voir §5 et §6.

**`editmind_client`** (`editmind_client/`) : package pip installable, unique point d'accès à
PostgreSQL, installable dans les trois contextes d'exécution (container, Mac, hôte NAS). Il
existe parce que l'ancien projet comptait **25 réimplémentations divergentes** de la connexion
BDD (4 lignées de copier-coller : variables d'environnement `PG_*` vs `DB_*`, dotenv chargé ou
non, `RealDictCursor` ou non, autocommit variable — `2_AUDIT.md` §D), avec un bug silencieux
réel où deux scripts lisaient `DB_HOST` alors que seul `PG_HOST` était injecté et retombaient
sur une IP en dur. `editmind_client.db` :
- expose une interface compatible sqlite3 (`conn.execute("... ? ...", params).fetchone()`),
  conversion automatique des placeholders `?` → `%s` et `datetime('now')` → `NOW()` ;
- **n'a plus de valeur par défaut pour `PG_HOST`** : son absence lève une `ConfigurationError`
  explicite plutôt qu'un fallback silencieux.
- `app/core/db.py` est une simple façade qui ré-exporte `editmind_client` pour l'app et ajoute
  les utilitaires propres à l'app (vérification du schéma au démarrage, `print_stats()`).

## 5. Les pipelines

### Fichiers / indexation

`app/modules/indexer.py` (scan RUSHES, ffprobe, vignettes) → `analyzer.py` (RMS, détection de
parole, priorité de transcription 1-5, par canal audio) → `extractor.py` (extraction du
meilleur canal audio en FLAC, gère les layouts multi-flux/multi-canal et exclut les canaux
LTC) → `transcriber.py` (upload Gladia, polling, sauvegarde JSON + SRT) → `exporter.py`
(exports multi-formats : Markdown LLM/complet/résumé/digest, JSON, CSV, SRT). Pilotage exposé
par `routers/files.py` (`/indexer/*`, `/analyzer/*`, `/extractor/*`, `/transcriber/*`).

### Voix (identification vocale)

Chaîne documentée dans `scripts/voice/README.md`, et **refondue en 6 lots (2026-08-08)** pour
corriger les désynchronisations identité/statut et le clustering trop strict. Elle reste un
pipeline à étapes : démon d'ingestion + scripts CLI + validation humaine dans l'UI.

**Pertinence de chaque script à la suite de la refonte** : `ingest_diar.py` (le `--cluster`
calibré à 0,42, voir lot 1) reste le cœur du chargement des `.diar.json`. `score_clusters.py`
/ `compute_candidates.py` / `group_clusters.py` alimentent les suggestions et le regroupement ;
ils sont relancés en tâche de fond par `/api/persons/consolidate` et
`/api/persons/{id}/consolidate`. `process_selfie_pyannote.py` (Mac, `torch`/`pyannote.audio`)
produit l'empreinte vocale des selfies de référence — son port a été paramétré (`--api-port`)
au lot 1.

1. `ingest_diar.py --watch` (ou `--cluster`/`--blast` en one-shot, tourne sur l'hôte NAS) —
   **affectation ancrée en deux phases** (lot 1, remplace l'ancien clustering hiérarchique
   global au seuil 0,25, trop strict : la distance médiane entre deux extraits d'une même
   personne mesurée à 0,476 laissait 95 % des clusters mono-rush) :
   - **Seuil calibré 0,42** (mesuré sur 2×500 paires réelles).
   - **Phase A** : chaque empreinte non assignée rejoint l'**ancrage le plus proche** (cluster
     `validated` ou `persons.voice_centroid`) si `distance ≤ 0,42`. La distance au deuxième
     meilleur ancrage est tracée (`runner_up_dist`, nouvelle colonne de la migration 004) pour
     signaler les rattachements ambigus en aval.
   - **Phase B** : découverte entre empreintes restantes, limitée aux paires **mutuellement
     plus proches voisines** (empêche l'effet de chaîne).
   - Le garde-fou de non-régression (anti P0-1) est **durci** : exclut aussi les speakers avec
     `person_id` ou `human_confirmed_at` déjà posés, pas seulement le statut du cluster.
   - Les clusters `validated` enrichis en Phase A recalculent leurs métadonnées
     (`n_speakers`, `total_speech_s`, `centroid`, `avg_intra_similarity`) sur l'ensemble de
     leurs membres.
2. `populate_speaker_segments.py` — peuple `speaker_segments`, calcule la pureté par segment.
3. **Validation humaine — porte unique** (lot 2) : avant la refonte, **quatre chemins
   d'écriture** posaient une identité avec des effets divergents (cause racine des 1719
   clusters incohérents mesurés). Une fonction unique `_apply_person_to_cluster()` pose
   désormais `status='validated'` + `person_id` sur le cluster **et** propage `person_id` +
   `human_confirmed_at` à tous ses membres, **atomiquement**. Les 4 chemins originels
   (`assign_cluster`, `voice_id_validate`, `validate_and_refresh`, `assign_speaker`) passent
   tous par elle — valider un speaker valide tout son cluster (fallback conservé pour un
   speaker orphelin sans cluster). Rétrogradation symétrique : `incertain`/`rejected`
   efface aussi `person_id`/`human_confirmed_at` des membres (`_clear_speakers_from_person`).
   Valider sans `person_id` renvoie 400. `merge_clusters` refuse une fusion de clusters à
   personnes différentes (409) ou de statut `rejected`/`merged` (400).
4. **Voix de référence incluant le selfie** (lot 2) : `voice_helpers.
   compute_person_medoid_centroid` intègre le selfie (`persons.voice_embedding`) dans le pool
   de candidats du medoid au même titre qu'un speaker validé (pureté conventionnelle 100,0),
   au lieu de l'écraser dès le premier speaker validé. Un selfie seul (zéro speaker) ne
   déclenche toujours aucun recalcul.
5. `recompute_centroids_adaptive.py` (ou `POST /api/persons/{id}/recompute-centroid`, même
   algorithme) — recalcule les centroïdes medoid après un lot de validations.
6. `score_clusters.py` puis `compute_candidates.py` — rafraîchissent les suggestions
   (`speaker_candidates`, scoring composite à 5 signaux : vocal 0.70, GPS 0.10, co-fichier
   0.10, transcript 0.05, fenêtre horaire opérateur 0.05).
7. `process_selfie_pyannote.py` — empreinte vocale des selfies de référence uploadés
   (indépendant du reste de la chaîne, port API paramétrable).

**Interface du module (2 pages, depuis la fin de journée du 2026-08-08)** : concentration de
l'ancien éparpillement à 6 pages sur **2 pages vivantes** — les pages `voice_identify` et
`voice_review` créées aux lots 4 et 5 ont été **supprimées** (elles se sont révélées plus pauvres
que les pages historiques) ; leurs 4 apports réels ont été transplantés dans les deux pages
ci-dessous avant suppression. Voir `docs/TODO.md` § « AUDIT POST-DÉPLOIEMENT DE LA REFONTE VOIX ».
- **`voice-persons`** (`voice_persons.html`) — « Personnes à compléter », l'écran de travail
  principal du module. Vue orientée personne : colonne gauche = personnes ayant une voix de
  référence, colonne droite = candidats du focus. Deux onglets « Candidats (N) » et
  « À confirmer (N) » (les rattachements automatiques du regroupement en attente de validation
  humaine), un onglet vide étant masqué. Filtres seuil de distance et pureté, tri
  composite/vocal, recherche par nom de fichier, filtre « Ambigus seulement ». Création d'une
  personne à la volée. Toute identification passe par la porte unique
  `_apply_person_to_cluster` (lot 2).
- **`voice-errors`** (`voice_errors.html`) — « Erreurs », filet de sécurité. Repère et corrige
  les erreurs d'identification (réassignation atomique), et surveille la santé des données sur
  les trois invariants de cohérence de la refonte et sur les propositions de la machine.
  Réglage du seuil de distance.

Endpoints utilisés par `voice-persons` : `/voice-id/persons-summary`,
`/voice-id/person/{id}/candidates`, `/voice-id/person/{id}/pending-attachments`,
`/voice-id/attachments/confirm`, `/voice-id/attachments/reject`, `/voice-id/unknown-speakers`,
`/voice-id/speaker/{id}/candidates`, `/voice-id/validate-and-refresh`, `/voice-id/assign-speaker`,
`/voice-id/mark-as-noise`, `/voice-id/reject`, `/voice-id/create-person`, `/clusters/{id}/assign`,
`/voice-id/stats`.
Endpoints utilisés par `voice-errors` : `/voice-id/errors/overview`,
`/voice-id/errors/person/{id}`, `/voice-id/errors/reassign`, `/voice-id/errors/confirm`,
`/voice-id/errors/unconfirm`, `/voice-id/errors/unassign`, `/voice-id/errors/search-files`,
`/voice-id/data-health`, `/voice-id/data-health/repair`, `/voice-id/stats`,
`/voice-id/refresh-all`, `/api/persons/list`.

Ces deux pages passent par la porte unique `_apply_person_to_cluster()` posée au lot 2 — les
conserver ne réintroduit **aucun** des bugs corrigés par la refonte.

### Nouveautés de la session du 2026-08-08 (soir)

Complément et correctifs exécutés après l'audit post-déploiement (voir `docs/TODO.md`) :

- **Affectation en deux phases réellement exécutée** : l'audit avait montré que le nouvel
  algorithme du lot 1 n'avait **jamais** tourné en production (tous les clusters dataient des
  2026-04-01/02). Une première passe réelle du regroupement (`ingest_diar.py --cluster-only`)
  a été exécutée : elle a rattaché des centaines de voix inconnues à des clusters déjà
  `validated` (sans leur poser d'identité, conformément à P0-2 — voir les rattachements
  ci-dessous) et recalculé les compteurs des groupes.
- **Helper `_assign_speaker_identity`** : les 5 endpoints qui agissent au niveau d'une voix
  (`voice_id_validate`, `validate_and_refresh`, `assign_speaker`, `errors/reassign`,
  `create_person`) appelaient tous `_apply_person_to_cluster` sans regarder à qui le cluster
  appartenait — attribuer une voix à Marie réattribuait **tout le cluster validé du Participant A à
  Marie**. Le nouveau helper centralise la règle : une voix déjà rattachée à un cluster tranché
  pour une **autre** personne est **détachée et identifiée seule** (le groupe d'origine reste
  intact), elle est seulement alignée si c'est la même personne. Une voix sans cluster reste
  identifiée seule ; un cluster `pending` continue de se valider en entier (levier d'échelle
  du produit, préservé).
- **Rattachements automatiques en attente de confirmation** : la Phase A rattache des voix
  inconnues à des clusters validés **sans** poser `person_id` (auto-validation par score
  interdite par P0-2). Trois endpoints rendent ce travail confirmaible, aujourd'hui exploité
  dans l'onglet « À confirmer » de `voice_persons` :
  - `GET /voice-id/person/{id}/pending-attachments` — voix en attente pour une personne, même
    forme de réponse que `/candidates` plus `similarity_to_centroid`, `runner_up_dist` et le
    drapeau `ambiguous` ;
  - `POST /voice-id/attachments/confirm` — la voix reçoit l'identité de **son** cluster (le
    `person_id` est lu sur le cluster, jamais reçu de la requête) ;
  - `POST /voice-id/attachments/reject` — la voix est détachée, le groupe garde sa personne et
    ses autres membres.
- **Distinction `machine_suggestions` vs anomalie dans la santé des données** : l'endpoint
  `/voice-id/data-health` distingue désormais les clusters `pending` porteurs d'une personne
  avec **une trace de décision humaine** (`human_confirmed_at`, vraie anomalie, cible 0) des
  **propositions de la machine** (cluster `pending` créé par la Phase A, aucun membre confirmé)
  — comportement normal, pas une anomalie, cible volontairement absente. Le bouton « Réparer »
  ne promeut que la première catégorie, jamais les propositions (les promouvoir serait une
  auto-validation par score).
- **`POST /voice-id/refresh-all`** (+ `GET /voice-id/refresh-all/status`) : déclenché par le
  bouton « Recalculer regroupement et suggestions » de la page **Personnes** (`persons.html`,
  à côté de « Consolider tous »). Enchaîne en arrière-plan, dans cet ordre,
  `ingest_diar.py --cluster-only --threshold 0.42` **puis** `compute_candidates.py --reset`,
  en sous-processus sur `/scripts/voice/`. Non bloquant, une seule exécution à la fois
  (verrou + 409), code retour et fin de stderr de chaque étape journalisés et exposés par
  `/status` — contrairement aux rafraîchissements plus anciens (`consolidate_all`/`_one`) qui
  jettent la sortie de leurs sous-processus. À lancer après un import de selfies, une fois
  l'empreinte extraite depuis le Mac (voir `docs/GUIDE_SIMPLE.md`).

> ⚠️ **Piège des apostrophes dans les commentaires SQL.** `_convert_sql()` d'`editmind_client`
> traduit les placeholders `?` en `%s` en suivant les apostrophes, **sans connaître les
> commentaires `--`**. Une apostrophe française isolée dans un commentaire SQL (« qui n'ont
> pas ») casse la conversion de **tous** les placeholders suivants. Symptôme rencontré :
> `syntax error at or near "OFFSET"` sur un `LIMIT ? OFFSET ?` pourtant valide, à cause d'un
> commentaire situé 20 lignes plus haut. **Jamais d'apostrophe dans un commentaire `--` SQL** —
> vérifier par une recherche `'` dans les requêtes de `routers/voice.py` avant tout envoi.

**Infrastructure** : les rafraîchissements en tâche de fond de `routers/voice.py` lancent
`subprocess.run(["python", "/scripts/voice/<script>.py"])`. `scripts/voice/` est monté dans le
container à `/scripts/voice` via un volume dédié (`scripts:/scripts:ro` dans
`docker-compose.yaml`) — monté à la racine, pas sous `/app`, car `/app` est lui-même en
lecture seule et Docker ne peut pas y imbriquer un montage.

### Calibration des seuils vocaux (2026-08-09 → 11) — **les règles en vigueur**

Trois jours de mesures sur les données réelles, sans échantillonnage. Tout ce qui suit est
reproductible avec les scripts de `scripts/analysis/` (voir son README). Les rapports lisibles
sont publiés en artefacts, liens dans `docs/TODO.md`.

**Vocabulaire imposé : on raisonne en POURCENTAGE DE RESSEMBLANCE**, jamais en distance
cosinus. 75 % de ressemblance = 0,25 de distance. Les deux vocabulaires coexistaient et ont
causé une confusion réelle : un « seuil à 0,42 » et un « seuil à 75 % » ont été comparés comme
s'ils étaient de même nature. Le code interne manipule encore des distances, mais tout ce qui
est écrit, affiché ou discuté est en pourcentage.

**Règle de rattachement automatique : 75 % de ressemblance, contre la voix de référence d'une
personne.** Mesuré sur 251 896 comparaisons : au-dessus de 75 %, moins de 2 % tombent sur
quelqu'un d'autre. En dessous de 50 %, plus de 75 % de risque de se tromper — inutile de
proposer. Entre les deux, zone grise où seule l'oreille tranche.

**Ne jamais ancrer sur un centroïde de cluster.** Défaut découvert le 2026-08-11 : la règle des
75 % comparait à des centroïdes de clusters alors que la calibration avait été faite contre les
voix de référence. Les deux échelles n'ont rien à voir — le centroïde médian d'un cluster validé
ne ressemble qu'à **60,9 %** à la voix de référence de sa propre personne, et **1 784 des 2 026
clusters validés n'ont qu'un seul membre** : leur « centroïde » est une prise de son isolée.
Trois voix rattachées à des clusters de Participant E à plus de 75 % ressemblaient à 5, 6 et
7 % à sa vraie voix de référence. On mesurait la ressemblance de l'enregistrement, pas celle de
la personne. `--anchor-clusters` rétablit l'ancien comportement, à ne pas utiliser sans
calibration séparée.

**Un réglage calibré ne doit exister qu'à UN endroit.** Le bouton « Recalculer » de l'interface
passait `--threshold 0.42` en dur et contournait donc silencieusement la règle — 31 groupes
créés entre 61 % et 68 % de ressemblance le 2026-08-11. Tout appel qui recopie un paramètre
calibré finit par diverger : ne pas repasser le seuil, laisser le défaut du script.

**Ce que la distance seule ne peut pas faire.** La justesse plafonne à ~89 % quel que soit le
seuil, et surtout : à 58 % de ressemblance sans autre contrainte, **63 % des voix appartenant à
quelqu'un qui n'a pas encore de voix de référence sont rattachées à tort** (protocole
« retirer toute la personne », `stats_orphelins.py`). Aucun seuil ne distingue « c'est bien
lui » de « c'est un inconnu qui lui ressemble » : seule une couverture complète des personnes
en voix de référence le résoudrait.

**Poids du score composite** (`compute_candidates.py`), mesurés le 2026-08-11 sur 256 029
comparaisons — taux de base 1,1 % de bonnes réponses :

| Signal | Poids | Ce qu'il vaut quand il est fort |
|---|---|---|
| ressemblance vocale | 0,70 | 69 % entre 0,6 et 0,8 · **100 % au-delà de 0,8** |
| même fichier | 0,10 | 43,5 % |
| GPS | 0,10 | 87 % mais sur 339 couples seulement — trop peu pour conclure |
| fenêtre horaire ±30 min | 0,08 | 17,8 % contre 0,3 % quand nul |
| nom prononcé | 0,02 | 10,8 % au mieux — le plus faible |

Une régression logistique sur ces mêmes données fait **moins bien** que ces poids (85,2 %
contre 89,8 % de bonne personne au rang 1) : la voix domine trop pour qu'il y ait à
redistribuer. **Ne pas recalculer les poids à l'aveugle.**

**Le rescale vocal démarre à 40 %** : tout ce qui est en dessous compte pour zéro dans le
composite. Mesuré : ce point de départ n'écarte que 2 vraies réponses sur 2 753. À garder — il
ne masque rien, il pondère.

**Ce qui a été mesuré et écarté** (pour ne pas y revenir) :

- *Nettoyer les voix de référence* en n'y gardant que les empreintes solides : **dégrade** la
  séparation et prive 15 personnes de plus de toute référence. Le medoid protège déjà.
- *Traiter « déjà identifiée comme un autre locuteur du fichier » comme un indice négatif* :
  c'est au contraire un indice **fortement positif** (43,5 % contre 1,1 %) — la diarisation
  découpe régulièrement une personne en plusieurs étiquettes dans un même fichier.
- *Ajouter la pureté au score composite* : la pureté est une propriété de la voix, pas du
  couple voix-personne ; elle ne peut pas changer quelle personne arrive en tête.
- *Relâcher le seuil sur les longs extraits* : les longs extraits orphelins fuient **davantage**
  (87 % contre 28 %) — plus l'empreinte est riche, plus elle trouve un faux jumeau.

### Transcription / consolidation

Chaîne documentée dans `scripts/transcription/README.md`. Au 2026-08, **la consolidation des
~61 000 segments existants est déjà faite en base** — ces scripts servent à la maintenance
(fichiers ratés, quota API interrompu, nouveaux fichiers), pas à un nouveau batch massif :

1. `ingest_gladia_to_db.py` — charge les JSON Gladia dans `transcription.gladia_segment` +
   `gladia_summary`.
2. `mac/whisper_batch.py` (sur le Mac) — transcrit en local via MLX Whisper les fichiers où
   Gladia est faible/vide.
3. `ingest_whisper_to_db.py` — charge ces JSON dans `whisper_segment`, calcule les
   `comparison_flag` (hallucination, divergence majeure) entre Gladia et Whisper.
4. `consolidate_batch_gemma.py` — pour chaque unité de consolidation (ancrage PyAnnote, ou
   Gladia en fallback si le fichier n'a pas de PyAnnote — **jamais Whisper seul comme ancre**,
   voir §6), appelle Gemma (API Google, palier gratuit) pour arbitrer Gladia vs Whisper et
   écrire le texte consolidé + métadonnées narratives dans `transcription.consolidated_segment`.
   Reprise à l'unité, pas au fichier entier (contrairement à l'ancien pipeline).
5. `embed_consolidated_local.py` — embeddings sémantiques 1024D (`multilingual-e5-large`,
   local Mac) des textes consolidés.
6. `index_transcript_names.py` — indexe les mentions de personnes connues dans les
   transcriptions Gladia, utilisé par le scoring d'identification vocale (`compute_candidates.py`).

Pipeline canonique porté : **Gemma uniquement**. Les anciens chemins Haiku/SDK Anthropic
(`llm_client.py`, `llm_client_sdk.py`, `consolidator.py`) n'ont pas été portés — décision
assumée : un seul client LLM, un seul script batch (voir `2_AUDIT.md` §A sur les défauts de
l'ancien chemin Haiku, qui perdait le `narrative_rating` payé à chaque appel).

### Narratif

`modules/narrative/sequence_manager.py` (orchestration BDD ↔ XMEML) expose l'import/export XML
Premiere (`routers/narrative.py`, `/sequences/import_xml`, `/sequences/{id}/export_xml`), et
`modules/narrative/xml_inject.py` injecte les clips générés par IA directement dans le XML
d'archive, en append-only strict. Voir §6 pour l'invariant de non-régression et
`docs/DECISIONS/0001-*.md` pour l'historique de ce choix d'architecture (« Option C »).

### Vision (depuis le 2026-08-11)

Décrit ce qu'il y a à l'image sur les rushes que la voix ne peut pas atteindre : **4 814 des
6 567 rushes n'ont aucune voix identifiée**, donc aucune recherche textuelle ne les ramène.

**Deux moteurs, tous deux via l'API Google, tous deux gratuits** — Gemma 4 31B pour la passe
large (14 400 appels/jour), Gemini 3.6 Flash en contre-analyse ciblée (**20 appels/jour** : c'est
la ressource rare du dispositif, jamais à gaspiller). Une table `vision_analyses` avec colonne
`moteur` les fait coexister sur un même rush plutôt que s'écraser.

**Sept tables** (migration 007, plus `resume` en 008 et le statut `ignore` en 009) :
`vision_prompts`, `vision_analyses`, `vision_segments`, `vision_observations`, `vision_jobs`,
`vision_quota`, `vision_controle`.

**Un container à part**, `editmind_vision`, issu de la même image que l'application : un
redémarrage du web n'interrompt pas une passe de plusieurs jours (éprouvé sur quatre
redémarrages). Boucle dans `scripts/vision/worker.py`, une file et des fils **par moteur** —
les traiter en séquence repoussait toute la contre-analyse après plusieurs jours de passe.

**Réglage de la contre-analyse Gemini — établi le 2026-08-12, à ne pas défaire.**
C'est la meilleure description obtenue tous modèles et tous réglages confondus depuis le début du
projet. Trois paramètres, et les trois comptent :

1. **`mediaResolution: MEDIA_RESOLUTION_HIGH`** — 264 jetons par image au lieu de 66. Le réglage
   `LOW` avait été retenu pour Gemma, dont le plafond de 16 000 jetons/minute l'impose ; l'avoir
   laissé s'appliquer à Gemini (125 000 jetons/minute) bridait sa seule force. Mesuré sur un même
   rush : 3 498 jetons vidéo en `LOW` contre 13 992 en `HIGH`, et le passage de « une plaque
   illisible » à la lecture exacte `EB 481 ZZ`, plus une rangée de huit dossards en arrière-plan
   (77, 46, 23, 63, 02, 52, puis 26 et 19 signalés incertains) qu'aucun réglage n'avait vue.
2. **Un prompt OUVERT, sans contexte de course** (`prompt_gemini_ouvert.txt`). Le prompt dirigé
   qui demandait de « relever tout ce qui est écrit » produisait des marques plausibles mais
   absentes de l'image (O'NEAL, EXAN, TRIUMPH) : armer le modèle d'un vocabulaire de moto revient
   à lui fournir de quoi halluciner dans le domaine. Un test antérieur sans aucun contexte avait
   d'ailleurs reconnu une Ducati Desert-X, que la version dirigée ne voyait plus.
3. **La vidéo native**, pas les images extraites — c'est ce qui donne à Gemini une matière
   différente de celle de Gemma, sans quoi sa contre-analyse ne peut que répéter.

**Trois règles de débit, apprises à nos dépens le 2026-08-12 :**
- **Jamais plus d'une requête par minute** vers Gemini.
- **`video_metadata.fps` calculé pour tenir sous 125 000 jetons par requête.** À 264 jetons par
  image et une image par seconde, un rush de 5 min consomme 81 000 jetons — les deux tiers du
  budget d'une minute — et un rush de 35 min en demanderait 556 000, structurellement impossible.
  Les 47 rushes du corpus dépassant le quart d'heure ne peuvent passer qu'à cadence réduite.
- **Tout appel Gemini, d'où qu'il vienne, doit passer par le compteur partagé `vision_quota`.**
  Le dépassement du 2026-08-12 (22 appels pour 20 autorisés) vient de scripts d'expérience qui
  appelaient l'API sans s'y déclarer : le compteur affichait 12 pendant que le vrai total montait
  à 22. Le RPD se remet à zéro **à minuit heure du Pacifique** (réinitialisation fixe, vérifiée
  dans la documentation Google), et les requêtes refusées en 429 ne semblent PAS y être comptées.

**Trois règles issues de la campagne de mesures** (119 appels, détail dans `docs/TODO_VISION.md`) :
1. **Horodater chaque image** `[MM:SS]` dans la requête. Sans cela, l'erreur de timecode va de
   39 à 100 % sur les rushes longs ; avec, elle tombe à 1 %. L'instant envoyé doit être celui
   **réellement extrait**, jamais un recalcul.
2. **Images tirées des originaux**, réduites à 720 px au filtre Lanczos, JPEG qualité maximale.
   La compression dégrade la lecture des petits détails ; la résolution au-delà n'apporte rien.
   `mediaResolution: LOW` est obligatoire pour Gemma (66 tokens par image au lieu de ~260).
3. **La liste blanche des dossards 01-78 s'applique EN SORTIE, jamais dans le prompt** : la
   donner au modèle l'inviterait à caler une lecture hésitante sur une valeur plausible.
   Une lecture n'est résolue vers une personne que si elle est **à la fois affirmée et
   plausible** ; les autres alimentent la file de contre-analyse.

Les images 720p sont **conservées** (`/data/vision/<file_id>/images/`, instant gravé dans le nom) :
elles servent de vignettes dans l'interface — le monteur voit exactement ce que le modèle a vu —
et évitent de tout ré-extraire lors d'une ré-analyse. Les réponses brutes sont archivées en JSON
à côté : `vision_analyses.description` porte le texte intégral, ce qui rend **toute correction de
l'analyseur rejouable sans un seul appel API** (`scripts/vision/reparse.py`).

Deux pages : `/v2/vision-suivi` (avancement, quotas, battement de cœur) et `/v2/vision-resultats`
(descriptions, vignettes, file de contre-analyse). Router `app/routers/vision.py`.

## 6. Points de vigilance hérités

Trois éléments à ne jamais réintroduire par erreur lors d'un futur refactoring — chacun a
causé un dégât réel ou un risque réel dans l'ancien projet. **Deux d'entre eux (P0-1 et P0-2)
ont été traités en profondeur par la refonte du module voix en 6 lots (2026-08-08)**, pas
simplement corrigé ponctuellement : ce sont désormais des invariants du code et non plus des
« correctifs à préserver ». Le troisième (Gladia ≠ PyAnnote) reste une règle d'architecture.

> **Résumé de la refonte (lots 1-5, liés par `git log`)** : l'audit des données réelles a
> montré que le fonctionnement hérité posait des identités incohérentes (quatre chemins
> d'écriture divergents → 1719 clusters désynchronisés ; clustering global trop strict →
> clusters mono-rush). Les lots 1-5 ont calmé ça : affectation ancrée en deux phases au seuil
> 0,42 avec garde-fou durci (lot 1, `8c3451f`), validation sur porte unique (lot 2, `693f4a0`),
> réparation des données existantes corrompues par l'ancien comportement à 4 portes (lot 3,
> `473f81a`), page Identification (lot 4, `4730bf9`), page Vérification + réassignation
> atomique + santé des données (lot 5, `03bc32a`). Le lot 6 (nettoyage) retire les 3 pages
> factices. Voir le §5 « Voix ».

### Le reclustering qui écrasait les validations humaines (P0-1) — **résolu par la refonte**

**Mécanisme du bug** (ancien `app/ingest_diar.py:263-270`) : à chaque cycle de reclustering
(toutes les 30 minutes en mode `--watch`), la requête qui sélectionne les speakers à
reclusteriser ne filtrait PAS ceux déjà membres d'un cluster `validated` ou `incertain`. Le
clustering hiérarchique (scipy `linkage`/`fcluster`) recalculait donc de nouveaux clusters
pour TOUS les speakers, y compris ceux qu'un humain venait de valider — et l'upsert qui suit
réaffectait ces speakers validés à de nouveaux clusters `pending`, effaçant silencieusement le
travail de validation. C'était la cause racine des « ghost clusters » (clusters validés qui se
retrouvaient vides).

**Correctif porté** (`scripts/voice/ingest_diar.py::run_clustering()`, ligne ~265) : la requête
de sélection exclut désormais explicitement, via `NOT EXISTS`, tout speaker déjà membre d'un
cluster dont le statut n'est pas `pending`. Un garde-fou complémentaire (`--allow-orphans`)
vérifie après le reclustering qu'aucun cluster `validated` ne s'est retrouvé sans membre — si
c'est le cas, l'exécution lève une exception au lieu de continuer silencieusement (sauf si le
flag est passé explicitement, pour la période de transition).

**Règle pour l'avenir** : toute modification de `run_clustering()` doit préserver ce `NOT
EXISTS` — un cluster validé ne doit jamais pouvoir perdre ses membres lors d'une passe de
clustering suivante.

> **Durcissement par la refonte (lot 1, `8c3451f`)** : dans `ingest_diar.py`, la sélection des
> speakers à réaffecter exclut désormais aussi ceux porteurs d'un `person_id` ou d'un
> `human_confirmed_at` déjà posés — pas seulement les membres d'un cluster non-`pending`.
> Vérifié sur le bac à sable : zéro speaker protégé déplacé (0/985) pendant la retraite du
> clustering global. La règle précédente reste au minimum : préserver le `NOT EXISTS` si ce
> durcissement est modifié.

### La contamination des centroïdes (P0-2) — **résolu par la refonte**

**Mécanisme du bug** (ancien `app/routes/api.py:2360-2513`) : deux méthodes incompatibles
écrivaient `persons.voice_centroid` — un medoid filtré (excluant le bruit) sur l'endpoint
`recompute-centroid`, et une **moyenne pondérée non filtrée par temps de parole** sur les
endpoints `consolidate`. La seconde écrasait la première sans jamais mettre à jour les
métadonnées `centroid_*`, et sa pondération par durée amplifiait l'effet d'un seul faux
positif de longue durée. Ces mêmes endpoints `consolidate` **auto-validaient** aussi les
clusters `pending` dès que leur similarité au centroïde dépassait 0.90 — sans validation
humaine.

**Correctif porté** : `app/modules/voice_helpers.py::compute_person_medoid_centroid()` est
désormais l'**implémentation unique** du calcul de centroïde (medoid + cascade de pureté
70→50→0), utilisée par les trois endpoints de `routers/voice.py` qui touchent
`voice_centroid` (`/persons/consolidate`, `/persons/{id}/consolidate`,
`/persons/{id}/recompute-centroid`). Aucun de ces endpoints ne valide plus automatiquement de
cluster — ils ne font que calculer et écrire le centroïde ; la validation d'un cluster reste un
acte humain via `/clusters/{id}/assign`.

**Exception documentée** : `scripts/voice/recompute_centroids_adaptive.py`, qui tourne hors du
container (Mac/NAS, environnement Python séparé), garde sa propre implémentation autonome du
même algorithme — elle n'importe pas `app/modules/voice_helpers.py` par construction (pas
d'accès à `app/modules` hors du container). Les deux implémentations doivent rester
algorithmiquement alignées si l'une évolue.

**Deuxième exception, non documentée jusqu'ici (trouvée en audit le 2026-08-04)** :
`scripts/voice/process_selfie_pyannote.py` (méthode `selfie_fallback`, ligne ~222) écrit lui
aussi `persons.voice_centroid` directement depuis l'embedding du selfie — mais uniquement si la
personne n'a **encore aucun speaker validé** (garde-fou `NOT EXISTS` sur les speakers
non-bruit). Il ne peut donc jamais écraser un centroïde déjà calculé par medoid ; c'est un
repli initial, remplacé dès la première identification humaine.

**Portée de la règle — à ne pas confondre avec `speaker_clusters.centroid`** : la règle
ci-dessous porte exclusivement sur `persons.voice_centroid` (l'empreinte de référence d'une
**personne**). Elle ne s'applique pas à `speaker_clusters.centroid` (le centroïde d'un
**cluster**, une colonne différente, sur une autre table, à un autre usage — suggestions et
regroupement, pas identité de référence). Cette dernière colonne est calculée par moyenne
pondérée par temps de parole dans `scripts/voice/ingest_diar.py:344` (le clustering
lui-même) et par moyenne simple dans `merge_clusters()` de `app/routers/voice.py` (fusion
manuelle) — c'est voulu et sans risque : audité le 2026-08-04, aucun code ne fait remonter
`speaker_clusters.centroid` vers `persons.voice_centroid`. Une confusion entre les deux
colonnes a généré une fausse alerte d'audit (agent local Qwen) le 2026-08-03 — voir
`docs/TODO.md` décision D8 pour la question de fond que ça soulève sur la méthode elle-même.

**Règle pour l'avenir** : plus jamais de moyenne pondérée non filtrée sur `persons.voice_centroid`,
et plus jamais d'auto-validation de cluster à un seuil de similarité — un score est une
suggestion, une validation est un acte humain.

> **Traitement par la refonte (lot 2, `693f4a0`)** : `compute_person_medoid_centroid` donne
> désormais au selfie (`persons.voice_embedding`) la même place qu'un speaker validé dans le
> pool du medoid (pureté conventionnelle 100,0), corrigeant le défaut de la 2e exception
> documentée ci-dessus (`process_selfie_pyannote.py` écrivait le centroïde depuis le selfie
> seul, puis ce centroïde pouvait être écrasé dès le premier speaker validé). L'exception
> `recompute_centroids_adaptive.py` (hors container) reste autonome. Et **la désynchronisation
> speakers/clusters** — identité posée sans statut cohérent (4 portes divergentes, 1719
> clusters incohérents) — est traitée par la porte unique `_apply_person_to_cluster()` (lot 2)
> et la migration de réparation des données existantes (lot 3, `473f81a`, sur le bac à sable,
> jamais en production).

### Gladia ≠ PyAnnote — Gladia ne sert jamais à l'identification vocale

Règle respectée dans tout le code vivant porté : Gladia fournit la transcription (texte), pas
l'identification de qui parle. L'ancrage de la consolidation tri-source utilise PyAnnote
(diarisation), avec repli sur Gladia si le fichier n'a pas de données PyAnnote — **jamais
Whisper seul comme ancre**, car il hallucine sur le silence (`app/modules/consolidation/
aligner.py`). Un writer legacy dormant de l'ancien projet
(`scripts/ingest_llm_analysis.py`, qui pouvait réécrire `speaker_identity` par un chemin
différent) n'a pas été porté, précisément pour éviter qu'il soit un jour rebranché par erreur.

## 8. Interface (front-end)

Design system v2 unique (`app/static/css/v2/tokens.css` + `primitives.css`, `app/static/js/v2/
shell.js`), généralisé à **21 slugs enregistrés dans `PAGES`, 20 pages réellement présentes**
(`app/templates/v2/*.html`) — le slug `gps` n'a pas de template et rend le placeholder — plus une
page `/styleguide` qui sert de contrat vivant (toutes les primitives visibles et démontrables).
**Au lot 6, trois pages voix factices ont été supprimées** — `voice_candidates.html`,
`voice_discovery.html` (maquettes jamais branchées) et `voice_clusters.html` — ainsi que leurs
CSS dédiés ; puis, fin de journée du 2026-08-08, `voice_identify.html` et `voice_review.html`
(pages plus pauvres que les pages historiques) ont été supprimées à leur tour. Le module voix
se résume désormais à **2 pages** : `voice_persons` et `voice_errors`.
Règles imposées à chaque page portée : zéro `<style>` embarqué (le style va dans
`static/css/v2/pages/<page>.css`), zéro `alert()`/`confirm()` natif (`window.v2.toast()` /
`window.v2.confirm()`), état de chargement/vide/erreur systématique sur chaque appel réseau,
label sur chaque champ de filtre, pagination via l'unique `window.v2.pagination()` (l'ancien
projet en dupliquait 6 implémentations). Carte auto-hébergée (Leaflet 1.9.4 vendoré dans
`static/vendor/leaflet/`, plus de dépendance CDN pour la carte GPS).

L'ancienne interface v1 (27 pages Jinja2 sans système de design commun, deux implémentations
CSS/JS parallèles) n'a pas été portée : elle n'a simplement jamais été copiée dans ce projet.
Une page legacy n'a volontairement pas d'équivalent v2 — `voice_validation` (ancien workflow de
validation vocale « fichier par fichier ») — voir `docs/DECISIONS/0003-*.md`, décision D6 :
table de travail vide en base, fonction intégralement couverte par le workflow actuel par
clusters.

## 7. Ce qui n'existe pas encore

- **Le moteur de recherche montage** — le produit final du projet, le seul chantier produit qui
  reste entièrement à faire. `transcription.consolidated_segment` contient déjà ~61 000
  segments consolidés avec embeddings 1024D, mais **aucun endpoint, template ou script ne les
  lit** (vérifié par grep exhaustif au portage, cf. `routers/transcription.py`, docstring).
  `routers/search.py` n'expose aujourd'hui qu'une recherche plein texte simple sur
  `files.transcript_preview` (page `transcribe_search`) — pas de recherche sémantique, pas de
  filtres croisés personne/date/lieu/note narrative. C'est le Chantier 4 du plan de refonte
  (`audit_archive/3_PLAN_REFONTE_EDITMIND.md`), voir `docs/TODO.md` pour le détail.
- **La reconnaissance faciale** — dernière des trois fonctions vision voulues, et la seule qui
  n'existe pas. Elle ne devra jamais rattacher automatiquement : c'est un indice de plus pour
  l'opérateur, pas une identification. La **description visuelle** et la **lecture des numéros**,
  elles, existent depuis le 2026-08-11 (voir §5.4 ci-dessous).

### Dette connue, sciemment reportée (pas un oubli)

- **Clusters vocaux « fantômes »** (statut `validated`, zéro membre) : **67 supprimés par la
  migration 005 (lot 3 de la refonte, `473f81a`)**. Les migrations de réparation **004, 005 et
  006 sont appliquées en production** (elles nettoient aussi les 87 `pending` porteurs d'une
  identité, les 48 conflits humain/machine et les clusters résiduels hors périmètre de la 005).
  La requête historique de requalification originale est
  écrite (`EditMind_v0_2026-08-01/docs/audits/corrections_proposees_20260711.md`).
- **Couverture de tests quasi nulle** : 2 fichiers de test dans tout le projet
  (`app/modules/narrative/tests/`). Pas de CI configurée.
- **Décisions D2, D4, D7 du plan de refonte encore ouvertes** — voir `docs/TODO.md` et
  `docs/DECISIONS/0002-*.md` pour le détail de chacune (respectivement : que faire des 15
  fichiers `.otio` historiques orphelins, le périmètre exact d'Étienne dans le nouveau produit,
  l'avenir de la console Claude intégrée). La décision **D5** (nom de la base) a été **tranchée
  et exécutée** : la base a été renommée `editmind_legacy` → `editmind`.
