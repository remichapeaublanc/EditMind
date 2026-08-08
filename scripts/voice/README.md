# scripts/voice — pipeline d'identification vocale

Portage Jalon 2 depuis EditMind_v0 (`app/ingest_diar.py` + `app/scripts/*.py`).
Tous ces scripts se connectent via `editmind_client` (`get_db`/`get_connection`,
jamais de connexion psycopg2 réimplémentée) et acceptent `--host` pour surcharger
`PG_HOST` quand ils tournent hors du container (Mac ou hôte NAS).

## Rôle de chaque script

| Script | Rôle | Tourne sur |
|---|---|---|
| `ingest_diar.py` | Ingère les `.diar.json` PyAnnote en base (`speakers`) puis reclusterise (`speaker_clusters`). Contient le correctif P0-1 : exclut du reclustering les speakers déjà membres d'un cluster `validated`/`incertain` — seul l'espace `pending`/nouveau est reclusterisé. Mode `--watch` = démon temps réel. | Hôte NAS (ou Mac) |
| `populate_speaker_segments.py` | Peuple `speaker_segments` depuis les `.diar.json` : détecte les chevauchements de voix, calcule `purity_pct`/`is_solo` par segment et les agrégats sur `speakers`. | Container ou hôte |
| `group_clusters.py` | Regroupe les clusters proches (union-find sur les `validated`, puis rattachement des `pending`/`incertain`) dans `speaker_cluster_groups`. | Container |
| `score_clusters.py` | Calcule la similarité cosinus entre chaque cluster `pending` et les centroïdes des personnes validées. N'assigne rien automatiquement — écrit `best_match_person_id`/`best_match_score` pour l'UI. | Container |
| `recompute_centroids_adaptive.py` | Recalcule `persons.voice_centroid` en batch pour toutes les personnes (medoid + cascade de pureté 70→50→0, filtre `is_noise`). Outil de vérification indépendant du router (rapport avant/après). | Container |
| `compute_candidates.py` | Scoring composite speaker→personne à 5 signaux (vocal 0.70, gps 0.10, cofile 0.10, transcript 0.05, opwin 0.05) pour peupler `speaker_candidates`, consommé par l'UI `/voice-id`. | Container |
| `process_selfie_pyannote.py` | Extrait l'empreinte vocale des selfies uploadés (PyAnnote wespeaker) et déclenche le recalcul de centroïde adaptatif via l'API. | Mac uniquement (PyAnnote/torch) |

## Ordre d'exécution (pipeline typique)

1. **`ingest_diar.py --watch`** (ou `--cluster` en one-shot) — dès que des `.diar.json`
   sont produits par la diarisation. Alimente `speakers` + `speaker_clusters`.
2. **`populate_speaker_segments.py`** — après ingestion, pour peupler `speaker_segments`
   et la pureté par speaker (nécessaire aux étapes suivantes).
3. Validation humaine des clusters via l'UI (`/clusters`, endpoints `app/routers/voice.py`)
   → `speaker_clusters.status = 'validated'` + `persons.id` assigné.
4. **`recompute_centroids_adaptive.py`** — après un lot de validations, pour recalculer
   les centroïdes medoid des personnes concernées (ou via l'endpoint
   `POST /api/persons/{id}/recompute-centroid`, même algorithme).
5. **`group_clusters.py`** — pour regrouper les clusters proches et faciliter la
   validation en lot.
6. **`score_clusters.py`** puis **`compute_candidates.py`** — pour rafraîchir les
   suggestions (`best_match_*` et `speaker_candidates`) après tout changement de
   centroïde. Ces deux scripts sont aussi relancés automatiquement (en tâche de
   fond) par les endpoints `/api/persons/consolidate` et
   `/api/persons/{id}/consolidate`.
7. **`process_selfie_pyannote.py --nas <ip>`** — indépendant du reste, tourne sur le
   Mac quand des selfies sont en attente (`person_selfies.pyannote_status`).

## Note d'infrastructure

Les rafraîchissements automatiques déclenchés par `app/routers/voice.py`
(`subprocess.run(["python", "/scripts/voice/..."])`) supposent que ce dossier
est monté dans le container à `/scripts/voice`. C'est le cas dans
`docker-compose.yaml` (volume dédié `scripts:/scripts:ro`) — monté à la racine,
pas sous `/app`, car `/app` est lui-même en lecture seule et Docker ne peut pas
y imbriquer un montage. Voir le docstring de `app/routers/voice.py`.
