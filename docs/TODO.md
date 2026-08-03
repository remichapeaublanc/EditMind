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

## 🔄 EN COURS — Jalon 3 (Socle interface v2 et pages)

### Jalon 3a — Primitives et pages simples (5-8 sessions estimées)
- [ ] **3a.1 Socle interface complété**
  - [ ] Ajouter modale de confirmation (primitives manquantes)
  - [ ] Généraliser toasts (aujourd'hui alert() natif 7 pages vs 1 toast)
  - [ ] États chargement/vide/erreur systématiques
  - [ ] Formulaires avec labels + validations
  - [ ] Échelles z-index + line-height documentées
  - [ ] Polices auto-hébergées (retirer CDN Google)
  - [ ] Règle « zéro `<style>` par page »
- [ ] **3a.2 Page /styleguide** — toutes les primitives vivantes, contrat pour futures pages
- [ ] **3a.3 Porter 8 pages simples** (valide le système) : stats, indexer, validate, preparation, analyze, corpus, export, transcribe_search
  - [ ] stats
  - [ ] indexer
  - [ ] validate
  - [ ] preparation
  - [ ] analyze
  - [ ] corpus
  - [ ] export
  - [ ] transcribe_search

### Jalon 3b — Pages lourdes (refonte, pas portage)
- [ ] **3b.1 transcribe** — refonte de l'interface de transcription
- [ ] **3b.2 voice_clusters** — refonte de la gestion des clusters vocaux
- [ ] **3b.3 Famille voice_id/validation** — pages de validation
- [ ] **3b.4 gps_map** — intégration Leaflet pour géolocalisation
- [ ] **3b.5 timeline** — canvas pour la timeline montage

### J3 — Extinction de la v1
- [ ] Vérification page par page (Rémi + Étienne)
- [ ] Suppression des ~24 500 lignes v1

---

## 🎯 APRÈS DÉPLOIEMENT — Jalons 4 & 5

### Jalon 4 — Déploiement (GitHub + unRAID)
- [ ] Documentation finale (ARCHITECTURE.md, DECISIONS/)
- [ ] Migration vers GitHub (publique ou privée)
- [ ] Conteneurisation unRAID
- [ ] Extinction du container `editmind_legacy`

### Jalon 5 — MOTEUR DE RECHERCHE MONTAGE ⭐ **PRIORITÉ PRODUIT N°1**

**Contexte** : C'est LA raison d'être du projet (« qui, quand, où, quoi ») et n'existe pas encore. Les données sont prêtes (~61 400 segments consolidés avec embeddings 1024D sémantiques) mais aucune page, aucun endpoint ne les consomme. La table `transcription.consolidated_segment` n'a zéro lecteur.

- [ ] **Décision D1 finale** : pipeline canonique Gemma vs Haiku ? → détermine les requirements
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

- **Ghost clusters** — clusters historiques de l'ancien workflow qu'on n'utilise plus
  - [ ] Requalifier en base avec les requêtes SQL du 09/07 (`corrections_proposees_20260711.md`)
  - [ ] Cette opération rend `ingest_diar.py` inutile après (démon arrêtable)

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
| **D1 : Pipeline consolidation** | Chantier 2 | Gemma 27B local (coût nul, qualité suffisante 2026-04) vs Haiku API ($75/60k segments) | ⏳ Rémi |
| **D2 : Fichiers .otio historiques** | Archivage | Simple archivage (recommandé) vs extraction clips/TC ($1 session) | ⏳ Rémi |
| **D3 : Restart policy** | Infrastructure | `on-failure:5` (recommandé, évite boucles) vs `unless-stopped` (boucle infinie) | ⏳ Rémi |
| **D4 : Périmètre Étienne** | Produit | Cloisonnement « tout sauf code » toujours d'actualité ? Impact UI/rôles. | ⏳ Rémi |
| **D5 : Nom BDD** | Cosmétique | Garder `editmind_legacy` (zéro risque) vs renommer `editmind` ($1 session) | ⏳ Rémi |
| **D6 : Famille `/voice/*` legacy** | Endpoints | Abandon **validé par Rémi le 2026-08-02** — page `voice_validation` non migrée, trace de débogage complète dans `DECISIONS/0003` | ✅ Tranché |
| **D7 : Console Claude intégrée** | Feature | Abandonner legacy `/claude/*` (3 endpoints) ou réimplémenter proprement après déploiement ? | ⏳ Rémi |

---

## 📊 Récapitulatif par phase

| Phase | Tâches | État | Coût estimé |
|---|---|---|---|
| **Chantier 0 — Sécurisation** | 7 | 6/7 ✅ (0.7 attend appli) | 8-15 € |
| **Chantier 1 — Fondation** | 3 | 3/3 ✅ | 10-18 € |
| **Chantier 2 — Backend** | 136 endpoints | 5 lots ✅ + couture en cours | 25-40 € |
| **Chantier 3 — Interface** | 13 pages | 0/13 (J3a 8, J3b 5) | 30-45 € |
| **Chantier 4 — Recherche** | Moteur complet | Après J2 ✅ | 15-25 € |
| **Chantier 5 — Docs & extinction** | 5 docs | Après J4 | 5-10 € |
| **Hors enveloppe — Vision** | Module complet | À chiffrer pour M5 Max | TBD |

---

## 🔗 Fichiers source et références

- **Plan global** : `3_PLAN_REFONTE_EDITMIND.md`
- **Audit détaillé** : `2_AUDIT.md` (§A-F = domaines, problèmes P0-1 à P0-5)
- **État Jalon 2** : `REPRISE_JALON2_20260802.md` (5 lots, travail restant, décisions)
- **Corrections appliquées** : `corrections_proposees_20260711.md` (reclustering + ghost clusters)
- **Données sauvegardées** : NAS `editmind_backup_2026-08-02/` (dump BDD + narrative/ + config)

