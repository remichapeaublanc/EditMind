-- EditMind Migration 009 : le statut « ignore » pour les rushes hors périmètre
--
-- Pourquoi :
--   56 rushes du corpus durent moins d'une seconde (le plus court : 0,06 s).
--   Un rush d'une fraction de seconde est inutilisable au montage : il ne doit
--   ni être analysé, ni encombrer la file, ni compter comme un échec.
--
--   Jusqu'ici il n'existait aucun statut pour dire « ce rush est volontairement
--   hors périmètre ». Les deux seuls rencontrés pendant la répétition du
--   11 août sont donc tombés en `echec` après cinq tentatives d'extraction
--   ffmpeg — cinq échecs pour un fichier de 0,44 s qui n'avait rien à donner.
--   Les confondre avec de vrais échecs fausse le suivi : on ne peut plus
--   distinguer « il reste des problèmes à régler » de « ces rushes sont
--   normalement écartés ».
--
--   `en_attente | en_cours | fait | echec` devient donc
--   `en_attente | en_cours | fait | echec | ignore`.
--
-- Réversible : la contrainte est simplement redéfinie, aucune donnée touchée.

ALTER TABLE vision_jobs DROP CONSTRAINT IF EXISTS vision_jobs_statut_check;

ALTER TABLE vision_jobs ADD CONSTRAINT vision_jobs_statut_check
    CHECK (statut IN ('en_attente', 'en_cours', 'fait', 'echec', 'ignore'));
