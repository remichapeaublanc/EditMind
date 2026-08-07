-- EditMind Migration 005 : réparation des données d'identification vocale
--
-- Après le lot 2 (porte unique de validation, commit 693f4a0), le code crée de
-- l'avenir des états cohérents, mais les données DÉJÀ en base restent marquées
-- par l'ancien comportement à 4 chemins de validation divergents. Cette migration
-- répare ces données existantes sur une base unique (bac à sable editmind_new).
--
-- Cinématique détaillée (chiffres mesurés avant cette migration) :
--   1. 87 clusters `status='pending'` portent un `person_id` : c'est l'état
--      'validated' qu'ils auraient dû avoir. Leurs 1525 membres n'ont aucun
--      `person_id`/`human_confirmed_at` (person_id NULL, mesuré) : on leur pose
--      l'identité exactement comme `_apply_person_to_cluster` du lot 2
--      (`person_id` + `human_confirmed_at`), puis on promeut le cluster.
--      Aucune identité existante n'est écrasée : 0 membre avait un person_id
--      différent du cluster.
--   2. 67 clusters `status='validated'` SANS aucun membre (fantômes) : on les
--      supprime. Sécurité FK vérifiée : aucune ligne `speaker_cluster_members`,
--      ni `merged_into_id`, ni `claims` ne les référence.
--   3. 48 clusters ont `person_id` (jugement humain, plus fiable) ≠
--      `best_match_person_id` (suggestion machine) : la valeur humaine fait foi,
--      on efface `best_match_person_id` (+ `best_match_score`, écrits toujours
--      en paire par score_clusters.py) — il sera recalculé au prochain passage.
--   4. Les compteurs dénormalisés des `speaker_cluster_groups` affectés par la
--      suppression des fantômes sont recalculés (réplique SQL de
--      `_refresh_cluster_group` du lot 2). Les clusters promus en 'validated'
--      ont `group_id IS NULL`, donc ne touchent à aucun groupe.
--
-- Les invariants cibles après application :
--   - speakers.person_id IS NOT NULL  ≥  valeur mesurée avant (jamais de perte)
--   - nb clusters validated           ≥  valeur mesurée avant (jamais de perte)
--   - 0 cluster pending avec person_id not null
--   - 0 cluster validated sans membre
--   - 0 conflit person_id ≠ best_match_person_id (les deux non NULL)

BEGIN;

-- ============================================================================
-- ÉTAPE 2a — Propager l'identité (person_id + human_confirmed_at) aux membres
--            des clusters 'pending' porteurs d'une personne.
-- Exécutée AVANT la promotion (le prédicat `status='pending'` est la capture
-- nette des 87 clusters visés). Même logique que `_apply_person_to_cluster` :
-- pose `person_id` + `human_confirmed_at`. Filtre `IS DISTINCT FROM` : on ne
-- réécrit que les membres non alignés (mesuré : les 1525 le sont).
-- ============================================================================
UPDATE speakers s
SET person_id        = sc.person_id,
    human_confirmed_at = NOW()
FROM speaker_clusters sc
JOIN speaker_cluster_members scm ON scm.cluster_id = sc.id
WHERE scm.speaker_id = s.id
  AND sc.status   = 'pending'
  AND sc.person_id IS NOT NULL
  AND s.person_id IS DISTINCT FROM sc.person_id;

-- ============================================================================
-- ÉTAPE 2b — Promouvoir les clusters en 'validated' (état qu'ils auraient dû
--            avoir). Ils deviennent des ancrages valides pour la Phase A du
--            clustering du lot 1 — c'est voulu, ça complète la réparation.
-- ============================================================================
UPDATE speaker_clusters
SET status     = 'validated',
    updated_at = NOW()
WHERE status = 'pending' AND person_id IS NOT NULL;

-- ============================================================================
-- ÉTAPE 4 — Résoudre les conflits person_id (humain) vs best_match_person_id
--            (machine). La valeur humaine fait foi. On efface best_match_person_id
--            ET best_match_score (écrits ensemble par score_clusters.py).
-- ============================================================================
UPDATE speaker_clusters
SET best_match_person_id = NULL,
    best_match_score     = NULL,
    updated_at           = NOW()
WHERE person_id IS NOT NULL
  AND best_match_person_id IS NOT NULL
  AND person_id <> best_match_person_id;

-- ============================================================================
-- Capture des groupes affectés par la suppression des fantômes (AVANT delete).
-- ============================================================================
CREATE TEMP TABLE tmp_lot3_ghost_groups AS
    SELECT DISTINCT group_id AS gid
    FROM speaker_clusters
    WHERE status = 'validated'
      AND group_id IS NOT NULL
      AND NOT EXISTS (
          SELECT 1 FROM speaker_cluster_members scm WHERE scm.cluster_id = speaker_clusters.id
      );

-- ============================================================================
-- ÉTAPE 3 — Supprimer les clusters fantômes 'validated' sans aucun membre.
-- Sécurité : aucune FK/`merged_into_id`/claim ne les référence (vérifié avant).
-- ============================================================================
DELETE FROM speaker_clusters sc
WHERE sc.status = 'validated'
  AND NOT EXISTS (
      SELECT 1 FROM speaker_cluster_members scm WHERE scm.cluster_id = sc.id
  );

-- ============================================================================
-- ÉTAPE 4bis — Recalculer les compteurs dénormalisés des groupes affectés.
-- Réplique SQL de `_refresh_cluster_group` (lot 2) : re-compte les clusters du
-- groupe (hors rejected/merged), et redérive person_id/label/conflict depuis les
-- clusters 'validated' porteurs d'une personne (dominant ; conflict si >1).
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
    FOR gid_val IN SELECT gid FROM tmp_lot3_ghost_groups WHERE gid IS NOT NULL LOOP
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

DROP TABLE IF EXISTS tmp_lot3_ghost_groups;

COMMIT;
