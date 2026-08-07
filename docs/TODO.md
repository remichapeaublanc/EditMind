# TODO — EditMind Refonte

**Dernière mise à jour** : 2026-08-02 (Jalon 2 terminé, état réel porté et vérifié en code)

**Comment utiliser ce fichier** : Ce suivi traduit le plan de refonte en tâches atomiques. À la fin de chaque session de travail, les cases cochées (✅) et les notes ajoutées ici doivent être commit. Les décisions en attente sont signalées et bloquent les jalons suivants — les valider avec Rémi avant de continuer. Consulter aussi les fichiers source (`3_PLAN_REFONTE_EDITMIND.md`, `2_AUDIT.md`, `REPRISE_JALON2_20260802.md`) pour le contexte détaillé.

---

## ✅ FAIT — Jalon 2 (état vérifié au 2026-08-02)

### Sécurisation de l'existant (Chantier 0)
- [x] **0.1 Sauvegarde des données critiques** — dump BDD complet + copie de `data/narrative/` (montage XML actuel + 15 fichiers .otio historiques + `config.yaml`) vers dossier horodaté du NAS. Effectué au démarrage du projet.
- [x] **0.2 Production mise sous Git** — `.gitignore` nettoyé, `ingest_diar.py` suivi, ~40 fichiers de consolidation commités, version canonique repo.py tractée. État réel du 2 août enregistré.
- [x] **0.3 Correctif P0-1 : reclustering** — `run_clustering()` filtrée pour exclure les clusters `validated` (N'appliquer les changements qu'aux `pending`). Intégré à la migration voix (J2-B).
- [x] **0.4 Correctif P0-2 : contamination des centroïdes** — Logique consolidate remplacée par appels au helper medoid partagé, auto-validation 0.90 supprimée. Endpoints `/consolidate` repris pour `narrative_rating` réécrit. Intégré à J2-B.
- [x] **0.5 Bug DB_HOST** — `DB_HOST` purgé du code, unifié sur `PG_HOST`. Scope J2-D (transcription).
- [x] **0.6 Contrainte idempotence** — `consolidated_segment` et `populate_speaker_segments` dotées de contrainte UNIQUE. Pre-filtre par unité + ON CONFLICT. Intégré à J2-D.
- [ ] **0.7 Rushes en lecture seule** — `/lrt:ro`, `EXTRACT/`+`TRANSCRIPT/` en `:rw` séparé. À appliquer au docker-compose du nouveau projet (composition.yaml reste à éditer après Jalon 2).

### Fondation du nouveau projet (Chantier 1)
- [x] **1.1 Repo GitHub « EditMind »** — structure cible complète (app/, editmind_client/, scripts/, migrations/, docs/).
- [x] **1.2 Connexion BDD unique** — `editmind_client.db.PgConnectionWrapper` importable depuis les 3 contextes (container, Mac, NAS). Élimine les 25 copier-coller psycopg2.
- [x] **1.3 Page d'accueil v2** — `/dashboard` portée en dernier par le lot de couture (endpoint croisant tous les domaines).

### Portage du noyau backend (Chantier 2) — 5 lots Sonnet complétés
Tous les 136 endpoints du monolithe `api.py` (6 285 lignes) ont été répartis, tracés et portés dans 8 routers (files, persons, voice, transcription, gps, narrative, claims, search).

#### J2-A : Média et fichiers (38 endpoints)
- [x] Indexer, analyzer, extractor, transcriber, exporter repris tel quel
- [x] Endpoints transcribe (déclencheurs Gladia) : `GET /progress`, `POST /start`, `DELETE /cancel`, `GET /params`
- [x] Correctif vocabulaire Gladia : `custom_vocabulary: true` + imbrication `custom_vocabulary_config` avec `default_intensity 0.3`. Éprouvé en exécution réelle.
- [x] Routes testées dans une app FastAPI réelle (38/38 ✅)

#### J2-C : Narratif (8 fichiers, endpoints portés/abandonnés documentés)
- [x] `sequence_manager` + `narrative_xml_inject` renommés et migrés dans `modules/narrative/`
- [x] 3 endpoints cassés signalés (`/arcs`, `/cuts/tree`, `/cuts/{id}/activate`) — statut documenté
- [x] Source de vérité : `xml_archive/` (montage actuel) + fichiers `.otio` (montage historique)
- [x] Passages Premiere (import/export) conservés (`normalize_pathurls`/`rewrite_pathurls`)

#### J2-E : Persons, claims, GPS (21 routes)
- [x] `link-claims` tracé avec champ `validated_by` (conform à la règle claims)
- [x] GPS : dédoublonner `GET /validate/count` s'il apparaît en double
- [x] 2 bugs latents identifiés et documentés (route GPS morte ; `conn.connection.commit()` AttributeError)

#### J2-D : Transcription (consolidation canonique)
- [x] Pipeline canonique arrêté sur **Gemma via l'API Google** (palier gratuit du compte de Rémi) — décision D1 tranchée le 2026-08-02. Les chemins Haiku, SDK et prototypes ne sont pas portés. Aucun appel API payant dans le produit.
- [x] `aligner.py` (ancrage PyAnnote, fallback Gladia, refus Whisper seul) repris
- [x] `narrative_rating` écrit par medoid + consolidate ; doublons impossible (UNIQUE)
- [x] `DB_HOST` purgé
- [x] **À ajouter à requirements-ml.txt** : `sentence-transformers` (manquant pour embed_consolidated_local)
- [x] Endpoints timeline Premiere : vérifier propriétaire avec J2-A (potentiellement manquants)

#### J2-B : Voix (49 endpoints)
- [x] `voice.py` complet (2 783 lignes, 49 endpoints)
- [x] P0-1 prouvé en code : NOT EXISTS sur clusters non-pending, transaction, garde-fou `--allow-orphans`
- [x] P0-2 prouvé : 3 endpoints consolidate → helper medoid, auto-validation 0.90 supprimée
- [x] Collision `/proxy/*` auto-résolue
- [x] **Famille `/voice/*` legacy pré-clustering** (6 endpoints) — abandon confirmé. Enquête du 2026-08-02 : une seule page l'utilisait (`voice_validation`), et sa table de travail `speakers_to_embed` est vide. Sa fonction est intégralement couverte par le workflow actuel par clusters. Conséquence : la page `voice_validation` n'est pas migrée au Jalon 3 (voir décision D6).

### Travail de couture (Jalon 2 — suite) — TERMINÉ le 2026-08-02
- [x] **Lot de couture** : `GET /dashboard` + les 2 endpoints timeline Premiere portés dans `routers/files.py` ; `GET /persons/detail` et `GET /validate/queue` portés dans `routers/voice.py` (ils manquaient réellement) ; `GET /validate/count` déplacé dans `routers/persons.py` avec tout le domaine claims.
- [x] **Passe croisée (arithmétique des endpoints)** : les 121 endpoints du monolithe sont tous tracés, zéro perdu. 9 abandons documentés (`/voice/*`, `/claude/*`, 3 endpoints morts).
- [x] **6 doublons de route résolus** : deux agents avaient porté les mêmes endpoints en parallèle (le second enregistrement était du code mort silencieux). Arbitrage par domaine, vérifié par test d'assemblage.
- [x] **Test d'assemblage local** : l'application s'importe et s'assemble — **140 routes, zéro doublon**.
- [x] **Checkpoint 2 remis à Rémi** le 2026-08-02.

---

## ✅ FAIT — Jalon 3 (interface v2 complète, 2026-08-02/03)

Socle complété (modale de confirmation, toasts, états chargement/vide/erreur, formulaires accessibles, échelles z-index/line-height, règle « zéro `<style>` par page »), page `/styleguide` vivante, et **22 pages portées/refondues** en v2 : les 8 pages simples (stats, indexer, validate, preparation, analyze, corpus, export, transcribe_search) + les pages lourdes (transcribe, voice_clusters, famille voice_id/errors/discovery/candidates, gps_map avec Leaflet auto-hébergé, gps_proximity, gps_trackers, timeline, persons, extract, narratif, dashboard). Widget « Pipeline Selfies » intégré à la page Personnes sur demande de Rémi. Bug connu « J0 Bivouac invisible » porté tel quel et documenté (correction = décision future, pas un effet de bord de la migration). Extinction de la v1 : les templates v1 ne sont simplement pas repris dans le nouveau projet (pas de suppression à faire, ils n'ont jamais été copiés).

## ✅ FAIT — Jalon 4 (déploiement GitHub + unRAID, 2026-08-03)

- [x] Documentation finale (ARCHITECTURE.md, GUIDE_SIMPLE.md, HISTORIQUE.md, DECISIONS/, ce fichier)
- [x] Dépôt GitHub `remichapeaublanc/EditMind` réutilisé : ancien historique archivé sous le tag `pre-refonte-2026-08-02` (et les 4 anciennes branches, inchangées), nouveau `main` propre poussé
- [x] Transfert vers `/mnt/system/appdata/EditMind/`, `.env`/`config.yaml` réels générés côté serveur (clé Gladia et mot de passe jamais transmis en clair dans une commande)
- [x] Migrations appliquées sur la base réelle (`editmind_legacy`, conservée telle quelle) : baseline enregistrée sans exécution, contraintes d'unicité posées, tables mortes supprimées après vérification qu'elles étaient vides
- [x] Image construite, container `editmind` démarré et en bonne santé sur le port 9010, réseau `editmind_net` déjà correctement attaché à la base
- [x] **Bug de déploiement trouvé et corrigé** : le montage `scripts/` ne peut pas être imbriqué sous `/app` (lui-même en lecture seule) — déplacé à la racine du container (`/scripts`), 8 références corrigées dans `routers/voice.py`, correctif commité et poussé sur GitHub
- [x] **Données applicatives migrées** (oubli initial rattrapé grâce au test de round-trip) : `data/narrative/` (archives XML du montage réel, 32 Mo) et `data/thumbnails/` (42 Mo) copiés depuis l'ancien projet — sans ça, l'export XMEML et les vignettes étaient cassés. Les fichiers de debug/scratch de l'ancien `data/` (backups, scripts ponctuels, logs) n'ont volontairement pas été repris.
- [x] Recette complète en conditions réelles : 22 pages en 200, API stats avec vraies données (6 568 fichiers), recherche transcriptions fonctionnelle, round-trip export XMEML réussi sur une vraie séquence (« Sequence Example 01 »), ancien container `editmind_legacy` confirmé arrêté
- [x] Accès SSH/Docker temporaires re-verrouillés dans `.claude/settings.local.json` en fin de mission

## 🎯 PROCHAINE ÉTAPE — Jalon 5 : MOTEUR DE RECHERCHE MONTAGE ⭐ **PRIORITÉ PRODUIT N°1**

**Contexte** : C'est LA raison d'être du projet (« qui, quand, où, quoi ») et n'existe pas encore. Les données sont prêtes (~61 400 segments consolidés avec embeddings 1024D sémantiques) mais aucune page dédiée ne les exploite pleinement — la recherche texte simple existe (`/api/transcriptions/search`), pas la recherche sémantique ni les filtres croisés personne/date/lieu.

- [x] ~~Décision D1~~ : pipeline canonique = Gemma via API Google (tranché, cf. plus haut)
- [ ] **Recherche texte + sémantique** : endpoint `POST /search` avec requête libre
- [ ] **Filtres** :
  - [ ] Personne (par voice_id)
  - [ ] Date/heure (timecodes)
  - [ ] Lieu (GPS clusters)
  - [ ] Note narrative (rating 0-5)
  - [ ] Combinaisons (« qui parle de ce sujet à ce moment »)
- [ ] **Page unique « Recherche »** — l'écran qu'Étienne utilisera le plus
- [ ] **Intégration résultats** : afficher segments + timecode + contexte montage

**Livrable final** : EditMind passe d'une BDD de données brutes à un outil utilisable. C'est le jalon qui détermine le succès produit.

---

## 📋 DETTE TECHNIQUE ET VIGILANCE

Problèmes identifiés en audit, **non traités** lors du portage backend (Chantier 2). À traiter comme détails de mise en place, pas jalons critiques.

### À ranger avant déploiement

- **15 fichiers `.otio` orphelins** — traces du montage historique (ère abandonnée Strategy D), 7 séquences réelles sans équivalent BDD. **Décision D2 en attente** : simple archivage (recommandé) ou 1 session pour extraire clips/TC en markdown ?
  - [ ] Archiver dans dossier `_archived_otio/` du NAS
  - [ ] Ou : extraire contenu lisible avant archivage (coût : 1 session)

- **~100 clusters vocaux « fantômes »** — séquelle du bug P0-1 (corrigé, ne s'aggrave plus depuis le 2026-08-02, mais l'historique n'a jamais été nettoyé). **Compté en base le 2026-08-03 : 100 clusters `status='validated'` sans aucun membre.**
  - [ ] Requalifier en base avec les requêtes SQL du 09/07 (`EditMind_v0_2026-08-01/docs/audits/corrections_proposees_20260711.md`)
  - [ ] Faire un backup avant (règle absolue du projet), puis exécuter

- **`merge_clusters()` peut invalider un cluster déjà `validated` sans garde-fou** (`app/routers/voice.py:593-701`, trouvé et vérifié le 2026-08-05 par l'agent local OpenCode/Qwen, confirmé dans le code). La requête qui récupère les membres à fusionner (lignes ~613-619) filtre uniquement sur l'existence des `cluster_ids`, jamais sur leur `status` — rien n'empêche de passer l'ID d'un cluster déjà validé dans une fusion manuelle. Ses speakers seraient migrés vers le nouveau cluster fusionné et l'ancien marqué `merged`, **perdant silencieusement sa validation humaine**. Distinct de la question D8 (portée du calcul de centroïde) — ici c'est un vrai trou de garde-fou, pas une ambiguïté de règle.
  - [ ] Décider : bloquer la fusion si un `cluster_id` fourni a `status='validated'` (erreur explicite), ou l'autoriser avec confirmation UI explicite ?
  - [ ] Vérifier côté front (page voix) si l'UI empêche déjà ce cas de figure ou l'expose tel quel

### Couverture de tests

- [ ] Tests de fumée présents pour chaque domaine porté (Jalon 2 validé)
- [ ] **Couverture unitaire quasi nulle** — ajouter petit à petit pendant les jalons 3-4 (pas critique pour 3a, devient critique pour production)
- [ ] Vérifier intégration CI/GitHub Actions (`.github/workflows/`)

### Endpoints orphelins signalés

- [ ] `/stats` de la page narrative (non porté en J2-C) — à ajouter si la page migrée en dépend
- [ ] Les pages `voice-candidates` ET `voice-discovery` tournent sur des **données factices embarquées** (héritées telles quelles de l'ancien projet — découvert aux portages du 2026-08-02) : c'étaient des prototypes visuels jamais branchés sur de vraies données. À connecter aux vrais endpoints (`/api/voice-id/*`, `/api/cluster-groups/*`), ou à retirer si la fonctionnalité est couverte ailleurs.
- [ ] Le tableau de bord affiche deux zones volontairement vides (« Activité récente », « Prochaines étapes ») : l'ancienne version y montrait des données inventées codées en dur ; les alimenter pour de vrai demandera un petit endpoint d'historique.
- [ ] `/claude/*` (console Claude legacy, 3 endpoints) — **décision en attente** : abandonner ou conserver ?

### Configuration et secrets

- [ ] `.env.example` complet et à jour (toutes les variables : `PG_*`, `ANTHROPIC_API_KEY`, `GOOGLE_API_KEY`)
- [ ] `requirements.txt` complet : ajout de `sentence-transformers` (fait par Fable)
- [ ] `requirements-ml.txt` séparé, non inclus dans l'image Docker web

---

## ❓ DÉCISIONS EN ATTENTE (bloquent les jalons suivants)

| Décision | Périmètre | Recommandation | Statut |
|----------|-----------|---|---|
| **D1 : Pipeline consolidation** | Chantier 2 | **Tranché 2026-08-02 : Gemma via l'API Google** (palier gratuit du compte de Rémi, pas de version locale) — Haiku et les prototypes non portés | ✅ Tranché |
| **D2 : Fichiers .otio historiques** | Archivage | Simple archivage (recommandé) vs extraction clips/TC ($1 session) | ⏳ Rémi |
| **D3 : Restart policy** | Infrastructure | **Tranché de fait 2026-08-03** : `on-failure:5` en production (`docker-compose.yaml`) | ✅ Tranché |
| **D4 : Périmètre Étienne** | Produit | Cloisonnement « tout sauf code » toujours d'actualité ? Impact UI/rôles. | ⏳ Rémi |
| **D5 : Nom BDD** | Cosmétique | Garder `editmind_legacy` (zéro risque, actuellement en place) vs renommer `editmind` ($1 session) | ⏳ Rémi |
| **D6 : Famille `/voice/*` legacy** | Endpoints | Abandon **validé par Rémi le 2026-08-02** — page `voice_validation` non migrée, trace de débogage complète dans `DECISIONS/0003` | ✅ Tranché |
| **D7 : Console Claude intégrée** | Feature | Abandonner legacy `/claude/*` (3 endpoints, jamais fonctionnel) ou réimplémenter proprement plus tard ? Rémi veut la garder en tête pour une réimplémentation future mieux pensée — **ne pas la ressusciter telle quelle**. | ⏳ Rémi (mais orientation déjà donnée, voir ci-dessus) |
| **D8 : Méthode de calcul du centroïde vocal (medoid seul vs pondéré)** | Voix / qualité d'identification (impacte le Chantier 4 — la recherche dépendra de la fiabilité des identifications) | La méthode actuelle (`voice_helpers.compute_person_medoid_centroid` — medoid + cascade de pureté 70→50→0, sans pondération) a été choisie pour corriger le bug P0-2 (contamination par une moyenne pondérée non filtrée + auto-validation à 0.90), mais elle n'a jamais été validée contre l'objectif produit réel : **trouver un maximum d'empreintes vocales appartenant au même interlocuteur, tout en limitant à la fois les faux positifs et les faux négatifs**. Le medoid protège bien contre les faux positifs (robuste aux outliers, par construction) mais pourrait être trop conservateur et laisser passer des faux négatifs (des empreintes qui appartiennent bien à la personne mais que le seuil de pureté écarte). Une repondération réfléchie (pas le retour à l'ancienne moyenne non filtrée — plutôt une pondération qui reste filtrée/robuste, ex. par pureté ou par confiance) mériterait d'être étudiée et comparée empiriquement à la méthode actuelle avant de la considérer comme définitivement acquise. Découvert le 2026-08-04 en clarifiant une fausse alerte d'audit sur `merge_clusters` (voir `ARCHITECTURE.md` §6). | ⏳ Rémi — à traiter comme une vraie session d'investigation, pas une simple case à cocher |

---

## 📊 Récapitulatif par phase

| Phase | État | Réalité au 2026-08-03 |
|---|---|---|
| **Chantier 0 — Sécurisation** | ✅ 7/7 | Sauvegarde BDD (pg_dump), data/narrative sauvegardé, rushes en `:ro`, bugs P0-1/P0-2 corrigés |
| **Chantier 1 — Fondation** | ✅ 3/3 | Repo, `editmind_client`, structure du projet |
| **Chantier 2 — Backend** | ✅ | 135 endpoints réels sur 8 routers, correctifs P0-1/P0-2 prouvés dans le code déployé |
| **Chantier 3 — Interface** | ✅ 22 pages | Design system v2 unique, styleguide, zéro `<style>` embarqué, Leaflet auto-hébergé |
| **Chantier 4 — Recherche** | ❌ **non commencé** | Seul chantier produit qui reste — voir Jalon 5 ci-dessous, priorité n°1 |
| **Chantier 5 — Docs & extinction** | ✅ | ARCHITECTURE/GUIDE_SIMPLE/HISTORIQUE/DECISIONS/TODO à jour, `editmind_legacy` éteint (pas supprimé) |
| **Hors enveloppe — Vision** | ❌ non commencé | Normal, explicitement hors budget de cette mission |
| **Déploiement unRAID** | ✅ | Container `editmind` en production, port 9010, healthy, recette vérifiée (22 pages 200, round-trip XMEML réel, API avec vraies données) |

---

## 🔗 Fichiers source et références

- **Plan global** : `3_PLAN_REFONTE_EDITMIND.md`
- **Audit détaillé** : `2_AUDIT.md` (§A-F = domaines, problèmes P0-1 à P0-5)
- **État Jalon 2** : `REPRISE_JALON2_20260802.md` (5 lots, travail restant, décisions)
- **Corrections appliquées** : `corrections_proposees_20260711.md` (reclustering + ghost clusters)
- **Données sauvegardées** : NAS `editmind_backup_2026-08-02/` (dump BDD + narrative/ + config)

