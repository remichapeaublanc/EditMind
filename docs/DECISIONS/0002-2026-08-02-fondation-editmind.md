# 0002 — Choix de fondation du nouveau projet EditMind

- **Date** : 2026-08-02
- **Statut** : actée (Chantier 1 — Fondation, `3_PLAN_REFONTE_EDITMIND.md`).

## Contexte

L'audit de l'ancien projet (`2_AUDIT.md` §D, §E) a identifié des problèmes structurels à ne pas
reproduire : 25 réimplémentations divergentes de la connexion PostgreSQL selon le contexte
d'exécution, deux environnements Python de fait non documentés (l'image web ne contient ni les
dépendances ML ni les outils de consolidation), `/lrt` monté entièrement en écriture alors que
les rushes sont irremplaçables, et un `restart: unless-stopped` qui masquait des boucles
infinies silencieuses.

## Décisions

1. **Client BDD unique installable** (`editmind_client`) : seul point d'accès à PostgreSQL,
   installable dans les trois contextes (container, Mac, hôte NAS). `PG_HOST` n'a plus de valeur
   par défaut — absence = erreur explicite, plutôt qu'un fallback silencieux sur une IP en dur.
2. **Deux fichiers requirements séparés** : `requirements.txt` (web, épinglé, embarqué dans
   l'image) et `requirements-ml.txt` (outillage batch — consolidation Gemma, pyannote/torch,
   mlx-whisper — jamais installé dans l'image web, documenté comme tel).
3. **`/lrt` éclaté en lecture/écriture** : `RUSHES/` et `SOUNDS/` en `:ro` (irremplaçables,
   jamais modifiables par le container) ; `EXTRACT/`, `TRANSCRIPT/`, `TRANSCRIPT_WHISPER/`,
   `SELFIES/` en `:rw` (données dérivées, régénérables).
4. **`restart: on-failure:5`** plutôt que `unless-stopped` : un service qui échoue en boucle
   s'arrête après 5 tentatives au lieu de tourner indéfiniment en silence.
5. **Même base de données `editmind_legacy` conservée** (décision D5 du plan, non tranchée pour le
   renommage) : les données ne bougent pas, seul le code est reconstruit — le nouveau container
   `editmind` pointe sur la même base et les mêmes volumes de données que l'ancien, le temps de
   la bascule.

## Conséquences

- Toute écriture BDD hors `editmind_client` est désormais un écart à signaler, pas une pratique
  tolérée.
- Les scripts ML/batch doivent explicitement installer `requirements-ml.txt` dans leur propre
  environnement (Mac ou NAS) — jamais supposés présents dans le container web.
