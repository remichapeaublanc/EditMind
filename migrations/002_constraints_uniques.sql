-- EditMind Migration 002: contraintes UNIQUE manquantes (idempotence)
--
-- L'audit (audit_archive/2_AUDIT.md) documente deux tables où une
-- réexécution du même traitement peut insérer des doublons, faute de
-- contrainte UNIQUE :
--
--   §A — transcription.consolidated_segment (migration 031 d'origine) :
--        "Pas de contrainte UNIQUE ... doublons possibles ; la reprise après
--        crash exclut définitivement les fichiers à moitié consolidés."
--
--   §C — public.speaker_segments (populate_speaker_segments.py) :
--        "avec ajout d'une contrainte UNIQUE promise par son docstring mais
--        absente."
--
-- Avant d'ajouter la contrainte, on déduplique les lignes existantes en ne
-- gardant que le plus petit id par groupe (première ligne insérée = la plus
-- fiable, les suivantes sont des doublons de réexécution).

BEGIN;

-- --------------------------------------------------------------------------
-- (a) transcription.consolidated_segment : UNIQUE (file_id, start_s, end_s)
-- --------------------------------------------------------------------------

DELETE FROM transcription.consolidated_segment cs
USING transcription.consolidated_segment dup
WHERE cs.file_id = dup.file_id
  AND cs.start_s = dup.start_s
  AND cs.end_s = dup.end_s
  AND cs.id > dup.id;

ALTER TABLE transcription.consolidated_segment
    ADD CONSTRAINT uq_consolidated_segment UNIQUE (file_id, start_s, end_s);

-- --------------------------------------------------------------------------
-- (b) public.speaker_segments : UNIQUE (file_id, speaker_label, start_s, end_s)
-- --------------------------------------------------------------------------

DELETE FROM public.speaker_segments ss
USING public.speaker_segments dup
WHERE ss.file_id = dup.file_id
  AND ss.speaker_label = dup.speaker_label
  AND ss.start_s = dup.start_s
  AND ss.end_s = dup.end_s
  AND ss.id > dup.id;

ALTER TABLE public.speaker_segments
    ADD CONSTRAINT uq_speaker_segments UNIQUE (file_id, speaker_label, start_s, end_s);

COMMIT;
