-- EditMind Migration 008 : le résumé global d'une analyse vision
--
-- Pourquoi cette colonne :
--   Les modèles ouvrent souvent leur réponse par une phrase de synthèse
--   (« La vidéo est filmée depuis l'intérieur d'un véhicule tout-terrain… »)
--   AVANT de dérouler leurs repères horodatés. Or `decouper_segments` ne garde
--   que ce qui suit le premier timecode : cette synthèse était donc jetée à
--   l'affichage, alors que c'est le texte le plus utile au monteur qui parcourt
--   une liste, et le meilleur candidat à l'indexation pour la recherche.
--
--   Mesuré sur les 198 descriptions non vides de la répétition du 11 août :
--     - 102 (52 %) portent une VRAIE phrase de synthèse, aujourd'hui perdue ;
--     -  96 (48 %) n'ouvrent que par une ligne d'annonce sans contenu
--        (« Voici la description des rushes de tournage : »), qui ne doit
--        justement PAS être stockée comme un résumé.
--   `parse_description.extraire_resume()` fait cette distinction (seuil de
--   40 caractères + rejet des lignes d'annonce se terminant par « : »).
--
-- Pourquoi une colonne et pas un segment à t=0 :
--   Un résumé n'est pas un moment de la vidéo. Le ranger dans `vision_segments`
--   lui donnerait un timecode qu'il n'a pas et le ferait remonter dans les
--   recherches « où se passe X » comme s'il désignait le début du rush.
--
-- Rejouable sans appel API : `vision_analyses.description` contient le texte
-- intégral du modèle. `scripts/vision/reparse.py` remplit cette colonne sur les
-- analyses déjà produites, pour zéro token.

ALTER TABLE vision_analyses ADD COLUMN IF NOT EXISTS resume TEXT;

COMMENT ON COLUMN vision_analyses.resume IS
    'Phrase de synthèse produite par le modèle avant son premier repère '
    'horodaté. NULL si la réponse n''ouvre que par une ligne d''annonce.';
