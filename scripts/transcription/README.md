# scripts/transcription/

Outils batch du domaine transcription/consolidation, portés depuis
EditMind_v0 (Jalon 2). Tournent hors container (Mac ou hôte NAS), via
`editmind_client` (`from editmind_client import get_db`, option `--host` sur
chaque script pour surcharger `PG_HOST`).

**État au 2026-08 : la consolidation des ~61 000 segments existants est déjà
faite en base** (cf. `audit_archive/2_AUDIT.md` §A). Ces scripts
servent à la **maintenance/reprise** (fichiers ratés, quota API interrompu,
nouveaux fichiers ingérés depuis) — pas à relancer un batch massif sur tout
le corpus.

## Ordre du pipeline

1. **`ingest_gladia_to_db.py`** — charge les JSON Gladia (`/lrt/TRANSCRIPT`)
   dans `transcription.gladia_segment` + `transcription.gladia_summary`.
2. **`mac/whisper_batch.py`** (sur le Mac, hors container) — transcrit en
   local via MLX Whisper les fichiers où Gladia est faible/vide, écrit les
   JSON dans `TRANSCRIPT_WHISPER_ROOT`.
3. **`ingest_whisper_to_db.py`** — charge ces JSON Whisper dans
   `transcription.whisper_segment`, calcule les flags de comparaison
   Gladia↔Whisper (`transcription.comparison_flag` : hallucination,
   divergence majeure, etc.).
4. **`consolidate_batch_gemma.py`** — pour chaque unité (ancrage Pyannote, ou
   Gladia en fallback si le fichier n'a pas de Pyannote), appelle Gemma
   (API Google, palier gratuit) pour arbitrer Gladia vs Whisper et produire
   le texte consolidé + métadonnées narratives (`narrative_rating`,`tags`,
   `person_mentions`) dans `transcription.consolidated_segment`. Reprise à
   l'unité (voir docstring du script) : un fichier interrompu à mi-chemin
   n'est pas exclu de la reprise, seules ses unités manquantes sont rejouées.
5. **`embed_consolidated_local.py`** — calcule les embeddings sémantiques
   (1024D, `multilingual-e5-large`, local/Mac) des textes consolidés.
6. **`index_transcript_names.py`** — indexe les mentions de personnes
   connues dans les transcriptions Gladia (`transcript_name_mentions`),
   utilisé par le scoring d'identification vocale.

`index_transcript_names.py` et `embed_consolidated_local.py` n'ont pas de
dépendance d'ordre stricte avec les autres — ils peuvent tourner dès que
leurs entrées (`files.transcript_path` / `transcription.consolidated_segment`)
existent.

## Dépendances

- Web (image container) : `requirements.txt`.
- Ces scripts : `requirements-ml.txt` (google-genai) + `editmind_client`
  installé localement (`pip install -e editmind_client/`).
- `embed_consolidated_local.py` requiert en plus `sentence-transformers`
  (non listé dans `requirements-ml.txt` — à installer à la main : le script
  échoue proprement avec un message clair s'il est absent).
