-- EditMind Migration 004: colonne runner_up_dist sur speaker_cluster_members
--
-- Refonte de l'affectation vocale : le clustering ancestral (scipy linkage +
-- fcluster seuil 0.25) est remplacé par une affectation en deux phases.
-- La Phase A rattache chaque empreinte non assignée à l'ancrage le plus proche
-- (centroid d'un cluster 'validated' OU voice_centroid d'une personne). Pour
-- tracer la robustesse de ce rattachement (ambiguïté entre deux ancrages), on
-- enregistre la distance COSINUS au DEUXIÈME meilleur ancrage de l'empreinte.
-- Valeur : NULL si non applicable (empreinte rattachée en Phase B, ou un seul
-- ancrage disponible).

BEGIN;

ALTER TABLE public.speaker_cluster_members
    ADD COLUMN runner_up_dist real;

COMMENT ON COLUMN public.speaker_cluster_members.runner_up_dist IS
    'Distance cosinus au 2e meilleur ancrage (Phase A du clustering). NULL si non applicable (Phase B, ou < 2 ancrages).';

COMMIT;
