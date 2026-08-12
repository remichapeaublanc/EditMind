-- EditMind Migration 011 : retirer la déduplication par jumeau (migration 010 annulée)
--
-- Pourquoi ce retour en arrière, le jour même :
--   La migration 010 ajoutait `vision_analyses.copie_de` pour tracer les rushes
--   dont l'analyse était recopiée depuis un fichier jumeau, au lieu d'être
--   recalculée. Elle reposait sur un chiffre annoncé de « 1 907 copies
--   redondantes, 29 % du corpus ».
--
--   **Ce chiffre était faux.** Il mesurait le critère (taille, durée), alors que
--   le code comparait (nom de fichier, taille). Mesuré correctement sur le
--   critère réellement appliqué :
--
--     (nom + taille)   →  13 groupes,   18 copies en trop  →  0,28 % du corpus
--     (taille + durée) → 500 groupes, 1 907 copies en trop →   29 % du corpus
--
--   Les 13 groupes réels sont tous des `IMG_*.MOV` d'iPhone, identiques jusqu'à
--   la durée — de vrais doublons, un vérifié au MD5. Mais l'économie totale est
--   de 18 rushes sur 6 511, soit environ seize minutes sur quatre-vingt-seize
--   heures de traitement.
--
-- Pourquoi retirer plutôt que corriger :
--   Consigne explicite de Rémi : « je préfère en cas de doute passer en analyse
--   deux fois le même rush, plutôt que de risquer de passer un rush sous silence
--   parce qu'il aurait été accidentellement repéré comme doublon ». Le corpus
--   contient bel et bien des fichiers de même nom qui sont des prises
--   différentes — `DJI_0008.MP4` existe en deux exemplaires de tailles proches
--   mais distinctes. Seize minutes ne valent pas le risque qu'un rush disparaisse
--   silencieusement des résultats.
--
--   La mesure et la raison de l'abandon restent écrites dans `TODO_VISION.md` :
--   le sujet reviendra, autant que le chiffre juste soit consigné.

DROP INDEX IF EXISTS idx_vision_analyses_copie;
DROP INDEX IF EXISTS idx_files_nom_taille;

ALTER TABLE vision_analyses DROP COLUMN IF EXISTS copie_de;
