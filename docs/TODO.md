# TODO — EditMind Refonte

**Dernière mise à jour** : 2026-08-08 après-midi (refonte voix déployée en production + migrations
004/005 appliquées ; audit post-déploiement mené — voir la section « AUDIT POST-DÉPLOIEMENT » :
le nouveau regroupement n'a jamais tourné, et les pages des lots 4/5 sont abandonnées sur
décision de Rémi au profit des pages historiques)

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

Socle complété (modale de confirmation, toasts, états chargement/vide/erreur, formulaires accessibles, échelles z-index/line-height, règle « zéro `<style>` par page »), page `/styleguide` vivante, et **22 pages portées/refondues** en v2 (les 3 pages voix factices — `voice_candidates`, `voice_discovery`, `voice_clusters` — depuis supprimées au lot 6 de la refonte voix, voir ci-dessous) : les 8 pages simples (stats, indexer, validate, preparation, analyze, corpus, export, transcribe_search) + les pages lourdes (transcribe, voice_clusters→`voice_identify`, famille voice_id/errors/discovery/candidates, gps_map avec Leaflet auto-hébergé, gps_proximity, gps_trackers, timeline, persons, extract, narratif, dashboard). Widget « Pipeline Selfies » intégré à la page Personnes sur demande de Rémi. Bug connu « J0 Bivouac invisible » porté tel quel et documenté (correction = décision future, pas un effet de bord de la migration). Extinction de la v1 : les templates v1 ne sont simplement pas repris dans le nouveau projet (pas de suppression à faire, ils n'ont jamais été copiés).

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

## ✅ FAIT — Refonte du module d'identification vocale (6 lots, 2026-08-08)

Refonte complète du module voix, décidée après que l'audit des données réelles a révélé des
identités incohérentes. Six lots, tous commités et vérifiés en bac à sable (jamais en prod par
cette mission) :

- **Lot 1 (`8c3451f`)** — affectation ancrée en deux phases : remplace le clustering global
  (seuil 0,25, trop strict → 95 % de clusters mono-rush) par une affectation ancrée au seuil
  calibré **0,42** (Phase A vers l'ancrage le plus proche, Phase B paires mutuellement plus
  proches). Garde-fou anti-P0-1 durci (exclut aussi les speakers avec `person_id`/
  `human_confirmed_at`). Trace `runner_up_dist` (migration 004) pour les rattachements ambigus.
- **Lot 2 (`693f4a0`)** — validation sur **porte unique** `_apply_person_to_cluster()` : les 4
  chemins d'écriture (`assign_cluster`, `voice_id_validate`, `validate_and_refresh`,
  `assign_speaker`) posent désormais statut+personne+membres atomiquement. Rétrogradation
  symétrique. Voix de référence incluant le selfie (medoid). Gardes de `merge_clusters`.
- **Lot 3 (`473f81a`)** — migration 005 de réparation des données existantes corrompues par le
  comportement à 4 portes (87 `pending`→`validated`, 67 fantômes supprimés, 48 conflits
  humain/machine résolus) — appliquée sur le bac à sable **uniquement**.
- **Lot 4 (`4730bf9`)** — page **`voice_identify.html`** (Identification, vue orientée
  personne) + garde anti-doublon `assign_cluster`.
- **Lot 5 (`03bc32a`)** — page **`voice_review.html`** (Vérification/filet de sécurité +
  réassignation atomique `POST /voice-id/errors/reassign` + santé des données
  `GET/POST /voice-id/data-health`).
- **Lot 6 (nettoyage, non commité)** — suppression des 3 pages factices
  (`voice_candidates.html`, `voice_discovery.html`, `voice_clusters.html`), de leurs CSS, des
  entrées PAGES/nav, resynchronisation de cette doc.

**Interface du module : 4 pages** (`voice_identify`, `voice_review`, `voice_persons` (transitoire),
`voice_errors`) remplaçant l'ancien éparpillement à 6 pages. Voir `ARCHITECTURE.md` §5 et §6.

---

## ⚠️ AUDIT POST-DÉPLOIEMENT DE LA REFONTE VOIX (2026-08-08, après-midi)

Déploiement en production effectué (code synchronisé, container reconstruit, migrations 004 et 005
appliquées sur `editmind`). **Toutes les incohérences de données sont réglées** : 0 cluster pending
avec personne (1718 avant), 0 fantôme validé (100 avant), 0 conflit humain/machine (225 avant),
2670 voix identifiées (aucune perte), 2028 clusters validés.

Audit de contrôle ensuite mené (Opus + agent `editmind-dev`, vérifications SQL/HTTP/navigateur
réelles). Conclusions **vérifiées**, à traiter :

### Le nouvel algorithme de regroupement n'a JAMAIS tourné
Trois preuves concordantes : `runner_up_dist` NULL sur les 7925 membres ; tous les clusters créés
les 2026-04-01/02 ; `pending_with_person = 0` (le nouvel algo en produirait). Les 5088 clusters
`pending` sont donc les résidus de l'ancien seuil 0,25 → **96,5 % restent mono-rush, le problème
central de la refonte est intact**. Le seuil 0,42 attend une passe `--cluster-only`.

### Le regroupement est 100 % manuel — et c'est correct
Aucun cron, aucun démon `--watch`, `ingest_diar.py` n'est appelé depuis aucun endpoint. Le tournage
étant terminé (aucun nouveau rush), **aucune automatisation n'est nécessaire**. Seul cas justifiant
une relance : l'import d'un **premier** selfie pour une personne sans `voice_centroid` (crée un
nouvel ancrage Phase A). Un selfie supplémentaire ne fait qu'affiner un centroïde existant → gain
marginal.

### Trou fonctionnel à corriger AVANT toute relance du regroupement
En Phase A, une empreinte rattachée à un cluster **déjà `validated`** entre dans
`speaker_cluster_members` **sans** que `speakers.person_id` soit posé. C'est **délibéré** (poser
l'identité sur la seule similarité serait une auto-validation par score, interdite par P0-2) — mais
deux manques en découlent :
1. **Aucun écran ne permet de confirmer ces rattachements** : ils restent en suspens, ignorés des
   compteurs (`/voice-id/stats`), de la recherche par personne et du medoid.
2. **Vecteur de corruption réel** : le speaker reste listé dans `/voice-id/unknown-speakers`
   (`person_id IS NULL`) ; l'attribuer à une personne Q via `assign-speaker` appelle
   `_apply_person_to_cluster(cluster_id, Q)` et **réattribue tout le cluster validé de P à Q**.

### Données à nettoyer
- **12 clusters `pending` totalement vides** (0 membre) mais avec un centroïde : ils sont proposés
  comme candidats. Le n°230650 arrive **en tête pour Remi Chapeaublanc** (« 0 voix, 0.0s »).
  La migration 005 nettoyait les fantômes `validated`, pas les `pending`.
- **Cluster 225300** : `validated` sans `person_id`, 1 membre — servirait d'ancrage sans identité.
- **`speaker_candidates` très incomplète** : 220 lignes / 166 speakers distincts pour **5246
  speakers inconnus avec empreinte**, dernier calcul 2026-05-04. C'est la vraie cause du « la page
  Personnes à compléter est vide », pas un défaut de la page. `compute_candidates.py --reset`
  suffit à la reconstruire (aucune dépendance au clustering).

### ❌ DÉCISION RÉVISÉE PAR RÉMI — les nouvelles pages sont abandonnées
Les lots 4 et 5 sont un **échec fonctionnel constaté à l'usage** : `voice_identify` et
`voice_review` sont des versions appauvries de `voice_persons` et `voice_errors`. Manquent
notamment : recherche par nom de fichier, filtre de pureté, tri composite/vocal, prévisualisation
vidéo, contexte co-fichier, mentions transcript, candidats alternatifs (côté Identification) ;
navigation par fichier, masquage des confirmés, vidéo (côté Révision).

**Nouvelle direction : conserver `voice_persons` et `voice_errors`**, y transplanter les 4 apports
réels des nouvelles pages (santé des données, filtre rattachements ambigus, raccourcis clavier,
création de personne à la volée), puis supprimer `voice_identify` et `voice_review`.
**`ARCHITECTURE.md` §5/§8 documente la direction inverse et doit être corrigé au moment de
l'exécution.**

Point vérifié rassurant : les 4 pages sont correctement câblées (aucun endpoint manquant), et
`voice_persons`/`voice_errors` passent bien par la porte unique `_apply_person_to_cluster` — les
conserver ne réintroduit **aucun** des bugs corrigés par le lot 2.

Défaut mineur relevé dans `voice_persons` : en mode recherche fichier, les gestionnaires des
curseurs Seuil/Pureté et du tri rappellent `renderPersonsList()` sans tester le mode, ce qui
remplace la liste de résultats fichier par la liste des personnes (le champ de recherche par nom
est, lui, correctement protégé).

---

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

- **`merge_clusters()` peut invalider un cluster déjà `validated` sans garde-fou** — **largement traité par la refonte (lot 2, `693f4a0`)** : `app/routers/voice.py::merge_clusters` refuse désormais les fusions entre clusters de personnes différentes (409), celles impliquant un cluster `rejected`/`merged` (400), et propage `person_id`/`human_confirmed_at` sur les speakers migrés quand la fusion est validée. **Reste ouvert** : la fusion d'un cluster `validated` reste techniquement possible (seuls `rejected`/`merged` sont bloqués) — sans garde de confirmation UI explicite. À trancher si on veut fermer le cas de figure (décision unique, pas un blocage).
  - [ ] Décider si on bloque aussi la fusion d'un cluster `status='validated'` (erreur explicite) en plus de `rejected`/`merged`, ou si l'on s'appuie sur une confirmation UI explicite

### Couverture de tests

- [ ] Tests de fumée présents pour chaque domaine porté (Jalon 2 validé)
- [ ] **Couverture unitaire quasi nulle** — ajouter petit à petit pendant les jalons 3-4 (pas critique pour 3a, devient critique pour production)
- [ ] Vérifier intégration CI/GitHub Actions (`.github/workflows/`)

### Endpoints orphelins signalés

- [ ] `/stats` de la page narrative (non porté en J2-C) — à ajouter si la page migrée en dépend
- [x] **Pages factices `voice-candidates` / `voice-discovery` supprimées** (lot 6) : c'étaient des prototypes visuels jamais branchés sur de vraies données, **retirées** (avec `voice_clusters.html`, dont la logique est absorbée par `voice_identify.html`). Résolu par suppression, pas par connexion — la fonctionnalité est couverte par la page Identification.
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
| **D8 : Méthode de calcul du centroïde vocal (medoid seul vs pondéré)** | Voix / qualité d'identification (impacte le Chantier 4 — la recherche dépendra de la fiabilité des identifications) | **Largement traitée par la refonte (lot 2, `693f4a0`)** : `voice_helpers.compute_person_medoid_centroid` reste l'implémentation unique (medoid + cascade de pureté 70→50→0) et inclut désormais le selfie dans le pool du medoid. La refonte a aussi recalibré le **seuil de clustering** (0,25 → 0,42, lot 1 `8c3451f`) qui était la source principale de faux négatifs (clusters mono-rush). Ce qui reste ouvert : la **comparaison empirique** medoid vs une pondération réfléchie (filtrée/robuste, ex. par pureté ou confiance — pas le retour à l'ancienne moyenne non filtrée) contre l'objectif produit réel (maximiser les empreintes du même interlocuteur en limitant faux positifs/négatifs). À traiter comme une session d'investigation, pas une simple case à cocher. | ⏳ Rémi — investigation empirique, cadre précisé par la refonte |

---

## 📊 Récapitulatif par phase

| Phase | État | Réalité au 2026-08-03 |
|---|---|---|
| **Chantier 0 — Sécurisation** | ✅ 7/7 | Sauvegarde BDD (pg_dump), data/narrative sauvegardé, rushes en `:ro`, bugs P0-1/P0-2 corrigés |
| **Chantier 1 — Fondation** | ✅ 3/3 | Repo, `editmind_client`, structure du projet |
| **Chantier 2 — Backend** | ✅ | 135 endpoints réels sur 8 routers, correctifs P0-1/P0-2 prouvés dans le code déployé |
| **Chantier 3 — Interface** | ✅ 21 pages vivantes | Design system v2 unique, styleguide, zéro `<style>` embarqué, Leaflet auto-hébergé (3 pages voix factices retirées au lot 6) |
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

