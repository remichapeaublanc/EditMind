-- EditMind Migration 003: suppression des tables mortes
--
-- Tables confirmées vides par l'analyse du dump du 2026-08-02 (0 ligne dans
-- leur bloc COPY) et documentées comme mortes par l'audit
-- (audit_archive/2_AUDIT.md) :
--
--   §B — "Tables narrative réelles : 8 (pas 17) — 4 vivantes (sequence,
--        cached_clip, act, narrative_arc), 4 mortes (clip_link, theme,
--        narrative_link, verification_report)."
--   §A/§D — public.utterances : ancienne table de transcriptions (colonne
--        text_embedding vector(768)), jamais utilisée par le pipeline
--        Gladia/consolidation réel, remplacée par transcription.consolidated_segment.
--
-- Garde-fou : chacune de ces 5 tables est vérifiée vide juste avant le DROP,
-- pour ne jamais supprimer silencieusement des données si l'état de la base
-- cible diverge du dump analysé.

BEGIN;

DO $$
DECLARE
    n bigint;
BEGIN
    SELECT count(*) INTO n FROM narrative.clip_link;
    IF n > 0 THEN
        RAISE EXCEPTION 'narrative.clip_link contient % ligne(s) — DROP annulé, table non vide contrairement à l''audit', n;
    END IF;
END $$;
DROP TABLE narrative.clip_link;

DO $$
DECLARE
    n bigint;
BEGIN
    SELECT count(*) INTO n FROM narrative.theme;
    IF n > 0 THEN
        RAISE EXCEPTION 'narrative.theme contient % ligne(s) — DROP annulé, table non vide contrairement à l''audit', n;
    END IF;
END $$;
DROP TABLE narrative.theme;

DO $$
DECLARE
    n bigint;
BEGIN
    SELECT count(*) INTO n FROM narrative.narrative_link;
    IF n > 0 THEN
        RAISE EXCEPTION 'narrative.narrative_link contient % ligne(s) — DROP annulé, table non vide contrairement à l''audit', n;
    END IF;
END $$;
DROP TABLE narrative.narrative_link;

DO $$
DECLARE
    n bigint;
BEGIN
    SELECT count(*) INTO n FROM narrative.verification_report;
    IF n > 0 THEN
        RAISE EXCEPTION 'narrative.verification_report contient % ligne(s) — DROP annulé, table non vide contrairement à l''audit', n;
    END IF;
END $$;
DROP TABLE narrative.verification_report;

DO $$
DECLARE
    n bigint;
BEGIN
    SELECT count(*) INTO n FROM public.utterances;
    IF n > 0 THEN
        RAISE EXCEPTION 'public.utterances contient % ligne(s) — DROP annulé, table non vide contrairement à l''audit', n;
    END IF;
END $$;
DROP TABLE public.utterances;

-- Vieille table de backup interne (snapshot manuel du 2026-04-07, capturé
-- avant une opération de reclustering). Contient des lignes (c'est un
-- backup), donc pas de garde-fou "table vide" ici : elle est droppée
-- volontairement, indépendamment de son contenu.
DROP TABLE public.speaker_clusters_backup_20260407;

COMMIT;
