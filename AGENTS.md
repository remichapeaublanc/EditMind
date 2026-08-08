# AGENTS.md — Règles pour tout agent travaillant sur EditMind

EditMind : outil d'assistance au montage vidéo (FastAPI + PostgreSQL/pgvector, déployé en
Docker sur un NAS unRAID). Identifie les personnes dans les rushs (voix, GPS, transcription)
pour retrouver tous les passages où une personne apparaît.

**Avant toute tâche** : `docs/ARCHITECTURE.md` (état réel du code, fait foi) et
`docs/TODO.md` (état des chantiers) sont les références. En cas de doute entre un
commentaire de code et le code lui-même, vérifier le code — des commentaires obsolètes
existent.

## Règles absolues

1. **Accès base de données** : toujours `editmind_client.get_db()` — jamais de
   `psycopg2.connect()` direct. C'est la règle n°1 du projet.
2. **Claims immuables** : un claim n'est jamais modifié en place — seulement rejeté
   (`status='rejected'`) ou remplacé (`status='superseded'`). Les deux seules exceptions
   actées sont documentées dans `docs/ARCHITECTURE.md` §3 — n'en crée pas d'autre.
3. **Anti-régression voix (P0-1)** : le reclustering (`scripts/voice/ingest_diar.py`) doit
   toujours exclure les speakers des clusters non-pending. Ne jamais affaiblir ce filtre.
4. **Anti-régression voix (P0-2)** : `persons.voice_centroid` ne se calcule que via
   `app/modules/voice_helpers.compute_person_medoid_centroid()` (medoid + cascade de
   pureté). Jamais de moyenne pondérée pour cette colonne, jamais d'auto-validation de
   cluster par score. (`speaker_clusters.centroid` est une autre colonne, avec ses propres
   conventions — ne pas confondre.)
5. **RUSHES intouchables** : rien ne doit jamais écrire, déplacer ou supprimer sous les
   dossiers RUSHES/SOUNDS (rushes de tournage irremplaçables, montés `:ro` dans les
   containers).
6. **Migrations** : tout changement de schéma passe par un fichier dans `migrations/`
   appliqué via `migrate.py`, jamais de SQL à la main sur une base réelle. Backup
   (`pg_dump`) avant toute migration.
7. **Production** : ne pas redémarrer/reconstruire les containers de production du NAS
   (`editmind`, `EditMind_v0_DB`) sans instruction explicite de la mission.
8. **Périmètre du NAS** : ton espace de travail sur le NAS se limite à
   `/mnt/system/appdata/EditMind/` et aux containers Docker EditMind. **N'écris jamais dans
   `/root/`** — c'est le dossier personnel du compte administrateur système d'unRAID, pas un
   espace de travail, et il n'est visible par personne via les partages réseau. Toute
   sauvegarde va dans `/mnt/user/DATA/BACKUPS/`. Ne touche à rien d'autre du système unRAID
   (autres containers, plugins, configuration système) sans instruction explicite.

## Tests

`pytest` est installé ; les tests existants vivent sous `app/modules/narrative/tests/`.
Toute modification de logique doit être validée par exécution (tests existants, ou script
de vérification ponctuel si la zone n'a pas de tests).
