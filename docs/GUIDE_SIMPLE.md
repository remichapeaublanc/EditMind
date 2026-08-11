# Le guide simple d'EditMind

Ce document est fait pour que tu puisses te repérer seul dans le projet, sans avoir à redemander à chaque fois « c'est où que je dois aller pour... ». Il ne remplace pas `docs/ARCHITECTURE.md` (qui décrit l'architecture technique) ni `docs/DECISIONS/` (qui explique pourquoi certains choix ont été faits) — il sert de porte d'entrée qui pointe vers le bon endroit.

---

## 1. C'est quoi EditMind ?

EditMind est un outil qui t'aide à retrouver le bon plan dans une masse de rushes trop grande pour être visionnée à la main — dans le cas du projet Documentary Project, 114 heures de vidéo. Il regarde et écoute chaque fichier une fois pour de bon (transcription, reconnaissance des voix, position GPS), range tout ça dans une base de données, puis te permet de poser une question en langage naturel — « tous les plans où untel parle de la panne moteur, au Maroc, le troisième jour » — et de récupérer directement les plans concernés plutôt que de rechercher à l'œil dans le dossier de rushes. C'est un moteur de recherche construit spécifiquement pour le montage documentaire, pas un logiciel de montage en lui-même.

---

## 2. Comment c'est rangé

Le projet vit dans deux dossiers de premier niveau : `EditMind/` (le code) et à côté, séparément, les rushes eux-mêmes (jamais dans ce dépôt). Voici ce que contient `EditMind/`, dossier par dossier.

### `app/` — l'application qui tourne en continu (le serveur)

C'est le programme qui reste allumé en permanence sur le NAS (le boîtier de stockage/serveur à la maison ou au bureau qui héberge les fichiers et fait tourner les services), écoute les demandes du navigateur, et parle à la base de données. Concrètement :

- `app/main.py` — le point de démarrage. C'est ce fichier qui est lancé au démarrage du container (l'environnement isolé et reproductible dans lequel l'application s'exécute, voir plus bas). Il assemble tous les morceaux (routers, dossiers statiques, connexion à la base). Tu n'y touches quasiment jamais sauf pour ajouter un nouveau domaine de fonctionnalités.
- `app/core/` — les fondations partagées par tout le reste de l'app : `config.py` charge le fichier de réglages (`config.yaml`), `db.py` est la façade qui donne accès à la base de données. On y touche seulement si la façon de charger la configuration ou de se connecter à la base doit changer globalement.
- `app/routers/` — un fichier par grand domaine de fonctionnalités, chacun définissant les adresses (endpoints, c'est-à-dire les URL que le navigateur ou un script peut appeler, par exemple `/api/persons`) que l'app sait servir : `files.py` (fichiers et médias), `persons.py` (personnes et claims — voir glossaire), `voice.py` (identification vocale), `gps.py` (traces GPS), `transcription.py` et `search.py` (transcriptions et recherche), `narrative.py` (montage narratif), `pages.py` (pages HTML). Tu viens ici quand tu veux ajouter ou modifier une fonctionnalité côté serveur — par exemple un nouveau filtre de recherche.
- `app/modules/` — la logique métier utilisée par les routers : `indexer.py` (scan des rushes), `analyzer.py` (détection de la parole), `extractor.py` (extraction de l'audio), `transcriber.py` (envoi à Gladia, le service de transcription automatique), `exporter.py` (génération d'exports), `voice_helpers.py` (calcul de la référence vocale d'une personne), `consolidation/` (fusion des trois sources de transcription) et `narrative/` (montage narratif, échanges avec Premiere via des fichiers XML). C'est le cœur du traitement : si un calcul donne un résultat bizarre, la cause est probablement ici.
- `app/templates/` et `app/static/` — l'interface visuelle, déjà en place : `app/templates/v2/` contient les **20 pages** de l'interface (les fichiers HTML que le navigateur affiche, organisées en version 2), et `app/static/` contient le **design system** (les feuilles de style CSS et les scripts JavaScript qui rendent les pages cohérentes entre elles) ainsi que la bibliothèque de cartes **Leaflet** hébergée localement (aucun recours à un service en ligne pour afficher les cartes GPS).

### `editmind_client/` — le seul chemin d'accès à la base de données

Un petit paquet Python installable séparément, qui est **l'unique porte d'entrée** vers la base PostgreSQL (PostgreSQL est le logiciel de base de données utilisé par le projet — un gros classeur structuré qui stocke toutes les informations : fichiers, personnes, transcriptions, positions GPS). Tout le reste — l'app, les scripts batch (voir plus bas), les migrations — passe par ce paquet pour se connecter, que ce soit depuis le container, ton Mac, ou le NAS directement. La règle du projet est stricte : aucun autre bout de code ne doit ouvrir sa propre connexion à la base. Tu y touches seulement si la façon de se connecter à la base de données doit changer (nouveau mot de passe géré différemment, nouvelle option de connexion).

### `migrations/` — les modifications de la structure de la base de données

Les fichiers numérotés dans l'ordre (`001_baseline.sql`, `002_...`, etc.) décrivent chacun une transformation de la structure de la base — ajouter une colonne, supprimer une table inutile, ajouter une contrainte. `migrate.py` est le script qui les applique dans l'ordre et retient lesquelles ont déjà été jouées. On ne touche à ce dossier que pour faire évoluer la structure des données (par exemple ajouter un nouveau type d'information à stocker), jamais pour modifier le contenu lui-même (les fichiers, les personnes, etc. — ça, ça passe par l'app ou les scripts).

### `scripts/` — les traitements qu'on lance à la main, une fois ou par lots

Contrairement à `app/`, qui tourne en continu, ces scripts sont lancés manuellement (ou par une tâche planifiée) pour traiter un lot de données, souvent depuis ton Mac plutôt que depuis le NAS, parce qu'ils ont besoin de calcul plus lourd (identification vocale, IA). Organisés par domaine :

- `scripts/voice/` — toute la chaîne d'identification vocale : `ingest_diar.py` (importer les résultats de diarisation, voir glossaire), `populate_speaker_segments.py`, `compute_candidates.py` (calculer à qui appartient probablement chaque voix), `group_clusters.py`, `score_clusters.py`, `recompute_centroids_adaptive.py` (recalculer l'empreinte vocale de référence d'une personne), `process_selfie_pyannote.py` (traiter les selfies vidéo pour extraire l'empreinte vocale). C'est là que tu vas si tu veux comprendre ou corriger pourquoi une voix a été attribuée à telle personne.
- `scripts/transcription/` — l'ingestion et la consolidation des transcriptions : `ingest_gladia_to_db.py` et `ingest_whisper_to_db.py` (importer les résultats bruts en base), `consolidate_batch_gemma.py` (fusionner les trois sources — Pyannote, Gladia, Whisper — en un texte de référence via l'IA Gemma), `embed_consolidated_local.py` (calculer les empreintes numériques de sens des textes, pour la recherche), `index_transcript_names.py` (repérer les mentions de noms de personnes dans le texte).
- `scripts/gps/` — `compute_copresence.py`, qui précalcule qui était proche de qui à quel moment à partir des traces GPS.
- `scripts/claims/` — `aggregate_claims.py`, qui recalcule le niveau de confiance agrégé d'un claim (voir glossaire) à partir de ses différentes sources.
- `scripts/seeds/` — scripts d'initialisation, jouées une fois pour peupler la base avec les listes de personnes connues (participants et équipe). On n'y touche que si la liste des personnes de référence change fondamentalement.

### `config/` — les réglages de l'application

`config.yaml.example` est le modèle à copier pour créer le vrai fichier de réglages (chemins des dossiers, clé d'API Gladia, etc.) : voir la section 5. `gladia_vocabulary.yaml` est le vocabulaire métier (les ~200 mots spécifiques au projet — noms de lieux, jargon moto) transmis à Gladia pour améliorer la reconnaissance vocale sur ce vocabulaire précis.

### `docs/` — la documentation du projet

`ARCHITECTURE.md` décrit l'architecture technique (infrastructure, schémas de base de données, pipelines). `DECISIONS/` est un journal daté des choix structurants du projet et de leurs raisons — utile quand tu te demandes « pourquoi ça a été fait comme ça et pas autrement ». Ce fichier que tu es en train de lire (`GUIDE_SIMPLE.md`) vit aussi ici.

### Fichiers à la racine

- `README.md` — la présentation rapide du projet et les commandes de démarrage.
- `Dockerfile` — la recette qui construit l'image du container (l'environnement isolé et reproductible qui contient l'app et ses dépendances, prêt à être lancé n'importe où sans installation manuelle).
- `docker-compose.yaml` — la configuration qui décrit comment lancer ce container sur le NAS : quels dossiers il voit, en lecture seule ou en écriture, quel port il expose.
- `.env.example` — le modèle du fichier de secrets (mot de passe de la base, clé d'API) à copier en `.env` (jamais versionné, jamais partagé).
- `requirements.txt` — les dépendances Python de l'application web (celles installées dans le container).
- `requirements-ml.txt` — les dépendances des scripts d'intelligence artificielle qui tournent hors container, sur ton Mac (identification vocale, consolidation, transcription locale).
- `requirements-dev.txt` — les outils utilisés uniquement pendant le développement (tests, etc.).

---

## 3. Où trouver quoi

| Ce que tu veux faire | Où aller |
|---|---|
| Changer le mot de passe ou l'adresse de la base de données | `.env` (jamais `.env.example`, qui n'est qu'un modèle) |
| Changer la clé d'API Gladia (le service de transcription automatique) ou les chemins des dossiers de rushes | `config/config.yaml` (créé à partir de `config/config.yaml.example`) |
| Ajouter ou corriger un mot du vocabulaire métier (noms de lieux, jargon moto) pour améliorer la transcription | `config/gladia_vocabulary.yaml` |
| Comprendre pourquoi telle voix a été attribuée à telle personne | `scripts/voice/compute_candidates.py` (le calcul du score) et `scripts/voice/score_clusters.py` |
| Recalculer l'empreinte vocale de référence d'une personne après avoir corrigé des erreurs | `scripts/voice/recompute_centroids_adaptive.py` |
| Comprendre comment le texte final d'une transcription est obtenu à partir des trois sources (Pyannote, Gladia, Whisper) | `app/modules/consolidation/aligner.py` (l'alignement) et `app/modules/consolidation/prompt_builder.py` (la consigne donnée à l'IA) |
| Ajouter une nouvelle route ou un nouveau filtre de recherche côté serveur | `app/routers/search.py` (recherche dans les transcriptions) ou le fichier du domaine concerné dans `app/routers/` |
| Modifier la façon dont les fichiers vidéo sont scannés et indexés au départ | `app/modules/indexer.py` |
| Comprendre ou modifier l'export XML vers Premiere (montage narratif) | `app/modules/narrative/sequence_manager.py` (orchestration) et `app/modules/narrative/xml_inject.py` (écriture chirurgicale du XML) |
| Ajouter une colonne ou une table à la base de données | créer un nouveau fichier `migrations/NNN_description.sql` numéroté après le dernier existant, puis l'appliquer avec `migrations/migrate.py` |
| Comprendre pourquoi une décision technique a été prise (par exemple l'abandon d'OTIO) | `docs/DECISIONS/` |
| Comprendre l'architecture globale (schémas de base, pipelines, infrastructure) | `docs/ARCHITECTURE.md` |
| Savoir où on en est et ce qu'il reste à faire | `docs/TODO.md` |
| Comprendre l'histoire du projet et les pistes déjà abandonnées | `docs/HISTORIQUE.md` |
| Vérifier que l'application tourne | `curl http://localhost:9010/healthz` (voir section 5) |
| Se connecter à la base pour vérifier une donnée | passer par `editmind_client` (voir section 5) — jamais un accès direct par un autre outil |
| Relancer manuellement le calcul de la co-présence GPS (qui était proche de qui) | `scripts/gps/compute_copresence.py` |
| Recalculer le niveau de confiance global d'une information (claim) après une correction | `scripts/claims/aggregate_claims.py` |
| Traiter les nouveaux selfies enregistrés pour l'identification vocale | `scripts/voice/process_selfie_pyannote.py` (à lancer depuis le Mac, pas le NAS) |

---

## 3 bis. Après un import de selfies vocaux : la procédure en 3 temps

Un selfie vocal sert à donner à une personne une « empreinte » de sa voix, pour ensuite
retrouver tous ses passages. Après avoir importé un selfie, tout se passe en 3 temps.

1. **Import dans l'interface** — tu ajoutes la vidéo selfie dans la fiche de la personne.
   La transcription automatique (Gladia) démarre toute seule, tu n'as rien à lancer.
2. **Extraction de l'empreinte vocale** — c'est le point qui se lance **depuis ton Mac**,
   pas depuis le navigateur (cette étape a besoin d'un calcul lourd qui ne tourne pas dans
   le container). Dans un terminal sur ton Mac, tape :
   ```bash
   python3 scripts/voice/process_selfie_pyannote.py --nas 192.168.1.100
   ```
   Ce script extrait la voix de référence de la personne et met à jour son empreinte.
3. **Regroupement et suggestions** — une fois l'empreinte à jour, clique dans l'interface
   sur le bouton **« Recalculer regroupement et suggestions »** (page Personnes). Tu auras
   une confirmation puis un suivi de l'avancement en arrière-plan ; cela prend quelques
   minutes. Le premier selfie d'une personne qui n'avait aucune référence crée un nouvel
   ancrage de regroupement, d'où l'intérêt de relancer à ce moment-là.

**Aucune tâche planifiée n'existe ni n'est nécessaire.** Le tournage est terminé : aucun
nouveau rush n'arrive, rien ne bouge tout seul. Seul un import de selfies réclame ces
3 gestes, et c'est toi qui déclenches les étapes 2 et 3.

---

## 4. Le vocabulaire du projet

**Claim** — une information affirmée sur quelque chose, avec une source et un niveau de confiance : par exemple « le fichier X a été filmé par tel opérateur » ou « telle personne parle dans ce segment ». Un claim n'est jamais modifié une fois créé — on le rejette ou on en crée un nouveau à la place, pour garder une trace de qui a affirmé quoi et quand.

**Cluster (de voix)** — un groupe de segments audio que l'algorithme pense provenir de la même personne, avant identification formelle. Un cluster n'a pas encore de nom associé ; c'est l'étape intermédiaire entre « une voix a été entendue » et « on sait qui parle ».

**Centroïde** — le point de référence numérique d'une personne pour sa voix, calculé à partir de plusieurs de ses empreintes vocales (embeddings, voir plus bas) déjà validées. C'est la « voix moyenne » à laquelle on compare les nouveaux segments non identifiés pour voir s'ils correspondent.

**Embedding** — l'empreinte numérique d'une voix ou d'un texte, sous forme d'une longue liste de nombres. Deux empreintes proches numériquement correspondent probablement à la même personne (pour la voix) ou au même sens (pour le texte, ce qui permet la recherche par sens plutôt que par mot-clé exact).

**Diarisation** — l'opération qui découpe un enregistrement audio en segments et détermine, pour chaque segment, qui parle (même sans savoir encore son nom — juste « locuteur A », « locuteur B »). C'est fait par l'outil Pyannote dans ce projet.

**Segment consolidé** — le texte final retenu pour un passage de la transcription, après avoir comparé et fusionné les trois sources disponibles (Pyannote pour savoir qui parle, Gladia et Whisper pour le texte), avec l'aide d'une IA (Gemma) qui tranche en cas de désaccord.

**Router** — dans le code de l'application (`app/routers/`), un fichier qui regroupe toutes les adresses web (endpoints) liées à un même domaine, par exemple tout ce qui concerne les personnes dans `persons.py`.

**Endpoint** — une adresse précise que l'application sait servir, par exemple `/api/persons` pour récupérer la liste des personnes. C'est ce que le navigateur ou un script appelle pour obtenir ou envoyer une information.

**Migration** — un fichier qui décrit une modification de la structure de la base de données (ajouter une colonne, une table, une contrainte). Les migrations sont numérotées et appliquées dans l'ordre, une seule fois chacune, pour que la structure de la base évolue de façon traçable et reproductible.

**Container** — un environnement isolé et autonome qui fait tourner l'application avec exactement les mêmes dépendances partout, qu'il soit lancé sur le NAS, ton Mac, ou ailleurs. C'est ce que produit le `Dockerfile`, et ce que `docker-compose.yaml` configure pour le lancer avec les bons dossiers accessibles.

---

## 5. Les gestes courants

**Démarrer ou redémarrer l'application** (par exemple après avoir modifié le code) — cette commande reconstruit l'image du container avec le code à jour et relance le service :
```bash
docker compose up -d --build
```

**Vérifier que l'application répond correctement** — cette commande interroge l'endpoint de santé de l'app (celui que Docker utilise aussi automatiquement pour surveiller que le service est vivant) :
```bash
curl http://localhost:9010/healthz
```

**Voir les journaux d'erreur (logs)** — cette commande affiche en continu ce que l'application écrit dans ses journaux (utile pour comprendre pourquoi quelque chose a planté) :
```bash
docker compose logs -f editmind
```

**Se connecter à la base de données pour une vérification ponctuelle** — passe toujours par le paquet `editmind_client` plutôt que par un outil de base de données classique en accès direct, pour respecter la règle du point d'accès unique :
```bash
python3 -c "
from editmind_client import get_db
with get_db() as conn:
    print(conn.execute('SELECT COUNT(*) AS c FROM public.persons').fetchone())
"
```

**Appliquer les migrations en attente** (après avoir ajouté un nouveau fichier `migrations/NNN_*.sql`, ou sur une base neuve) — cette commande compare les fichiers du dossier `migrations/` avec ce qui a déjà été appliqué, et joue les manquants dans l'ordre :
```bash
python3 migrations/migrate.py
```

---

## 6. Ce qu'il ne faut jamais faire

- **Ne jamais écrire dans les dossiers de rushes** (`/lrt/RUSHES`, `/lrt/SOUNDS`, montés en lecture seule dans le container). Ce sont les fichiers sources irremplaçables — une écriture accidentelle ou une suppression là-dedans, c'est une perte définitive, contrairement aux données dérivées (transcriptions, index) qui peuvent toujours être régénérées.
- **Ne jamais sauter la sauvegarde de la base avant une migration.** Une migration modifie la structure de la base de façon souvent irréversible (suppression de colonne ou de table) ; sans sauvegarde préalable, une erreur dans le fichier SQL peut faire perdre des données qu'aucun script ne peut recréer.
- **Ne jamais mettre un mot de passe, une clé d'API ou un secret directement dans le code.** Tout ça vit dans `.env` (qui n'est jamais versionné dans Git). Un secret écrit en dur dans un fichier de code finit tôt ou tard dans un dépôt partagé ou une sauvegarde, hors de ton contrôle.
- **Ne jamais modifier un claim existant en base autrement qu'en le rejetant et en créant un nouveau.** C'est une règle du projet, pas une contrainte technique : elle garantit qu'on garde une trace de chaque affirmation faite sur les données, y compris celles qui se sont révélées fausses — utile pour comprendre a posteriori pourquoi une identification a été correcte ou non.
- **Ne jamais se connecter à la base de données autrement que via `editmind_client`.** L'ancien projet avait fini avec 25 façons différentes de se connecter à la base, dont certaines avec des bugs jamais corrigés parce que personne ne les maintenait toutes en même temps. Un seul point d'accès veut dire qu'un correctif ou un changement de mot de passe s'applique partout d'un coup.
