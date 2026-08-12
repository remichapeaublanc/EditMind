-- EditMind Migration 010 : tracer les analyses recopiées d'un fichier jumeau
--
-- Pourquoi :
--   Le corpus contient des fichiers strictement identiques catalogués plusieurs
--   fois — mesuré : **500 groupes, 1 907 copies redondantes**, soit environ 29 %
--   des rushes. Vérifié par empreinte MD5 sur un groupe : `IMG_9958.MOV` existe
--   en trois exemplaires identiques au bit près, dans trois dossiers différents.
--
--   Ces doublons ne peuvent pas être supprimés du corpus : d'autres modules
--   d'EditMind (voix, transcription, narratif) référencent ces `files.id`, et les
--   effacer casserait leurs données. Mais les analyser trois fois gaspillerait
--   près d'une journée de traitement sur quatre, et remplirait les résultats de
--   triplicatas.
--
--   La parade retenue : avant de traiter un rush, chercher un jumeau
--   (**même nom de fichier ET même taille en octets**) déjà analysé par le même
--   moteur avec la même version de prompt. S'il existe, on recopie son analyse
--   au lieu de rappeler le modèle. Zéro appel, zéro extraction.
--
-- Pourquoi une colonne plutôt qu'une recopie muette :
--   Sans elle, rien ne distinguerait une analyse réellement produite d'une
--   analyse recopiée. On ne pourrait ni auditer, ni refaire tourner les seuls
--   originaux, ni expliquer pourquoi deux rushes portent un texte identique au
--   mot près. `copie_de` porte le `files.id` du jumeau analysé ; NULL veut dire
--   « analyse réellement produite par le modèle ».
--
--   Le couple (nom, taille) est un indice fort mais pas une preuve — deux
--   fichiers distincts pourraient théoriquement coïncider. La colonne permet de
--   revenir en arrière si un tel cas se présentait : il suffit de rejouer les
--   lignes où `copie_de IS NOT NULL`.

ALTER TABLE vision_analyses
    ADD COLUMN IF NOT EXISTS copie_de INTEGER REFERENCES files(id);

CREATE INDEX IF NOT EXISTS idx_vision_analyses_copie
    ON vision_analyses (copie_de) WHERE copie_de IS NOT NULL;

COMMENT ON COLUMN vision_analyses.copie_de IS
    'files.id du rush jumeau (même nom + même taille) dont cette analyse a été '
    'recopiée sans appel au modèle. NULL = analyse réellement produite.';

-- L'index qui rend la recherche de jumeau instantanée. Sans lui, chaque rush
-- déclencherait un balayage complet de `files` (6 567 lignes) avant traitement.
CREATE INDEX IF NOT EXISTS idx_files_nom_taille
    ON files (filename, file_size_bytes);
