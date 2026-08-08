-- EditMind Migration 006 : nettoyage des clusters résiduels non couverts par la 005
--
-- La migration 005 a réparé les incohérences issues de l'ancien comportement à 4
-- portes de validation, mais son DELETE des fantômes filtre explicitement
-- `WHERE sc.status = 'validated'` (005_repair_cluster_consistency.sql:94-98). Deux
-- catégories d'objets sont donc restées hors de son périmètre, constatées en
-- production le 2026-08-08 :
--
--   1. 12 clusters `status='pending'` SANS aucun membre, mais porteurs d'un
--      centroïde. L'endpoint `/voice-id/person/{id}/candidate-clusters`
--      (voice.py:1485) note TOUS les clusters pending ayant un centroïde par
--      similarité cosinus au voice_centroid de la personne — un cluster vide est
--      donc proposé comme candidat, avec « 0 voix, 0.0s de voix » et un bouton
--      « Écouter » qui ne peut rien jouer. Constaté à l'écran : le cluster 230650
--      arrivait en TÊTE des propositions pour Remi Chapeaublanc (similarité 0.687).
--
--   2. 1 cluster `status='validated'` avec `person_id` NULL (le 225300, 1 membre,
--      créé le 2026-04-03). Ce n'est pas un fantôme au sens de la 005 (il a un
--      membre), mais il est incohérent : un cluster validé désigne par définition
--      une personne. Surtout, la Phase A du clustering (ingest_diar.py:370-374)
--      prend le centroïde de TOUT cluster 'validated' comme ancrage — celui-ci
--      servirait donc d'ancrage sans identité, agrégeant des voix autour de rien.
--      Il n'a jamais reçu de décision humaine (aucun `human_confirmed_at` sur son
--      membre) : on le remet en 'pending', son état légitime.
--
-- Invariants cibles après application (en plus de ceux de la 005) :
--   - 0 cluster 'pending' sans aucun membre
--   - 0 cluster 'validated' sans person_id
--   - speakers.person_id IS NOT NULL inchangé (aucun membre n'est touché)
--   - nb clusters validated = valeur avant - 1 (le 225300 rétrogradé)

BEGIN;

-- ============================================================================
-- ÉTAPE 1 — Rétrograder les clusters 'validated' sans personne.
-- Fait AVANT la suppression des vides : un cluster validé sans personne ET sans
-- membre doit être supprimé par l'étape 2, pas simplement rétrogradé.
-- Garde : on ne rétrograde que si aucun membre n'a été confirmé humainement,
-- pour ne jamais défaire un travail de validation réel.
-- ============================================================================
UPDATE speaker_clusters sc
SET status     = 'pending',
    updated_at = NOW()
WHERE sc.status = 'validated'
  AND sc.person_id IS NULL
  AND NOT EXISTS (
      SELECT 1
      FROM speaker_cluster_members scm
      JOIN speakers s ON s.id = scm.speaker_id
      WHERE scm.cluster_id = sc.id
        AND (s.person_id IS NOT NULL OR s.human_confirmed_at IS NOT NULL)
  );

-- ============================================================================
-- ÉTAPE 2 — Supprimer les clusters 'pending' sans aucun membre.
-- Mêmes gardes de sécurité référentielle que la migration 005 : on n'efface que
-- les clusters qu'aucune autre ligne ne référence.
--   - speaker_cluster_members : c'est le prédicat lui-même (aucun membre) ;
--   - merged_into_id : un cluster fusionné pointe vers sa cible, ne pas casser ;
--   - speaker_cluster_groups.person_id ne référence pas de cluster (pas de FK) ;
--     les compteurs des groupes concernés sont recalculés à l'étape 3.
-- ============================================================================
CREATE TEMP TABLE tmp_006_ghost_groups AS
    SELECT DISTINCT group_id AS gid
    FROM speaker_clusters sc
    WHERE sc.status = 'pending'
      AND sc.group_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM speaker_cluster_members scm WHERE scm.cluster_id = sc.id
      )
      AND NOT EXISTS (
          SELECT 1 FROM speaker_clusters o WHERE o.merged_into_id = sc.id
      );

DELETE FROM speaker_clusters sc
WHERE sc.status = 'pending'
  AND NOT EXISTS (
      SELECT 1 FROM speaker_cluster_members scm WHERE scm.cluster_id = sc.id
  )
  AND NOT EXISTS (
      SELECT 1 FROM speaker_clusters o WHERE o.merged_into_id = sc.id
  );

-- ============================================================================
-- ÉTAPE 3 — Recalculer les compteurs dénormalisés des groupes affectés.
-- Réplique SQL de `_refresh_cluster_group` (lot 2), identique à l'étape 4bis de
-- la migration 005.
-- ============================================================================
DO $$
DECLARE
    gid_val      integer;
    v_n_clusters integer;
    v_n_pending  integer;
    v_n_val      integer;
    v_n_incert   integer;
    v_person_id  integer := NULL;
    v_conflict   boolean := FALSE;
    v_label      text    := NULL;
    vp           RECORD;
BEGIN
    FOR gid_val IN SELECT gid FROM tmp_006_ghost_groups WHERE gid IS NOT NULL LOOP
        SELECT COUNT(*) FILTER (WHERE status = 'pending'),
               COUNT(*) FILTER (WHERE status = 'validated'),
               COUNT(*) FILTER (WHERE status = 'incertain'),
               COUNT(*)
        INTO v_n_pending, v_n_val, v_n_incert, v_n_clusters
        FROM speaker_clusters
        WHERE group_id = gid_val AND status NOT IN ('rejected', 'merged');

        v_person_id := NULL;
        v_label     := NULL;
        v_conflict  := FALSE;
        FOR vp IN
            SELECT sc.person_id AS person_id, p.name AS person_name, COUNT(*) AS cnt
            FROM speaker_clusters sc
            LEFT JOIN persons p ON p.id = sc.person_id
            WHERE sc.group_id = gid_val AND sc.status = 'validated' AND sc.person_id IS NOT NULL
            GROUP BY sc.person_id, p.name
            ORDER BY cnt DESC
        LOOP
            IF v_person_id IS NULL THEN
                v_person_id := vp.person_id;
                v_label     := vp.person_name;
            ELSE
                v_conflict := TRUE;
            END IF;
        END LOOP;

        UPDATE speaker_cluster_groups
        SET n_clusters  = v_n_clusters,
            n_pending   = v_n_pending,
            n_validated = v_n_val,
            n_incertain = v_n_incert,
            person_id   = v_person_id,
            conflict    = v_conflict,
            label       = v_label,
            updated_at  = NOW()
        WHERE id = gid_val;
    END LOOP;
END $$;

DROP TABLE IF EXISTS tmp_006_ghost_groups;

COMMIT;
