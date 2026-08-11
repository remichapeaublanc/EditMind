-- EditMind Migration 007 : module Vision (description visuelle des rushes)
--
-- Pourquoi ce module :
--   Sur les 6 567 rushes du corpus, 4 814 n'ont AUCUNE voix identifiée par le
--   pipeline vocal (transcription/diarisation). Ces rushes sont, de fait,
--   introuvables aujourd'hui : aucune recherche textuelle ne peut les ramener.
--   La vision donne à ces rushes muets un contenu cherchable — dossards lus sur
--   les maillots, plaques minéralogiques, éléments visuels horodatés — là où la
--   voix n'a rien à dire.
--
-- Pourquoi UNE seule table avec une colonne `moteur` et pas une table par modèle :
--   Deux modèles vont tourner, tous deux via l'API Google : Gemma 4 31B pour la
--   passe large (gratuite), Gemini 3.6 Flash en contre-analyse ciblée. Une table par modèle ferait que l'une des deux écritures écrase
--   l'autre à chaque relance, sans jamais offrir de vision comparée. La colonne
--   `moteur` dans `vision_analyses` fait coexister les deux analyses sur le même
--   `file_id`, et les rend comparables par une simple requête
--   (`WHERE file_id = X` → une ligne par moteur). Les contraintes UNIQUE
--   `(file_id, moteur, prompt_version)` interdisent le doublon d'une même
--   exécution.
--
-- Pourquoi `vision_segments` :
--   La question utile n'est pas « quel rush contient un dossard 42 ? » mais
--   « OÙ, dans ce rush, passe le dossard 42 ? ». Réponse par segment temporel
--   (`t_debut_s`/`t_fin_s`). Granularité mesurée : 25 à 47 repères par rush une
--   fois les images horodatées — de quoi replacer un passage à des secondes près.
--
-- Pourquoi `certitude` (= 'affirme' | 'incertain') sur les observations :
--   Sur 105 appels de mesure, AUCUN modèle n'a jamais affirmé un dossard faux
--   (le faux enregistré était systématiquement marqué incertain). La distinction
--   affirmé/incertain est donc un signal fiable de confiance : on peut filtrer
--   les observations certifiées comme de la vérité terrain, sans fausse alarme.
--
-- Pourquoi `plausible` :
--   La liste blanche des dossards 01-78 est appliquée EN SORTIE, jamais dans le
--   prompt. La donner au modèle l'inciterait à caler une lecture hésitante sur
--   une valeur plausible (corruption des mesures : le seul numéro inventé du
--   test est apparu quand on demandait explicitement les dossards). On garde la
--   lecture brute, et on marque `plausible` pour la filtrer côté applicatif.
--
-- Pourquoi `vision_quota.jour_pacifique` :
--   Google remet ses compteurs journaliers de requêtes à zéro à
--   minuit HEURE DU PACIFIQUE, pas à minuit en France. Un compteur décalé
--   m'entraînerait à croire à des appels « hors quota » ou au contraire à
--   dépasser le plafond réel. La clé primaire `(jour_pacifique, moteur)` aligne
--   le suivi des tokens/requêtes sur le cycle réel de facturation.
--
-- Pourquoi la priorité dans `vision_jobs` :
--   Trois files logiques existent : Gemma (fond de file), Gemini automatique,
--   et Gemini prioritaire choisie par l'humain. Plutôt que d'écrire un code de
--   synchronisation entre files, un simple `ORDER BY priorite DESC, id` sur le
--   champ `priorite` réalise le tri des trois files sans verrou ni sémaphore.
--
-- À propos d'`embedding` (1024 dimensions) :
--   La dimension 1024 correspond EXACTEMENT au modèle utilisé par
--   `transcription.consolidated_segment.embedding`, à savoir
--   `intfloat/multilingual-e5-large` (001_baseline.sql:3140, commentaire à
--   :3201). Sans cette correspondance, la recherche sémantique ne pourrait
--   JAMAIS croiser texte (intervalle transcrit) et image (observation visuelle).
--   En V1, `embedding` est laissée NULL : on stocke le descripteur sur
--   `vision_analyses`/`vision_segments` sans encore indexer (il sera rempli au
--   fil de l'eau, quand la passerelle de recherche texte↔image sera câblée).
--
-- Invariants attendus après application :
--   - 6 nouvelles tables, réjouables sans casse (`IF NOT EXISTS`) ;
--   - `vision_controle` contient exactement UNE ligne (id=1, etat='arrete') ;
--   - un `file_id` ne peut porter qu'une analyse par (moteur, prompt_version) ;
--   - les colonnes à valeurs fermées sont bornées par CHECK
--     (statut, certitude, type, etat) ;
--   - index de consultation : par file_id sur analyses/segments/observations,
--     par valeur sur observations, et la file d'attente triable
--     (moteur, statut, priorite DESC, id) ;
--   - embedding bien en `public.vector(1024)` pour être croisée avec
--     consolidated_segment.

BEGIN;

-- ============================================================================
-- VISION_PROMPTS — versions des instructions envoyées aux modèles.
-- `version` choisie PAR LE CODE (pas une séquence) : c'est elle qui rend les
-- analyses reproductibles ex-post — on sait toujours quel prompt a produit quoi.
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_prompts (
    version      TEXT PRIMARY KEY,
    texte        TEXT NOT NULL,
    modele_cible TEXT,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    note         TEXT
);

COMMENT ON TABLE vision_prompts IS
  'Prompt stabilisé par version : reproductibilité des analyses vision (dossards/plaques).';
COMMENT ON COLUMN vision_prompts.version IS
  'Identifiant choisi par le code. Une analyse référence cette version pour rester rejouable.';
COMMENT ON COLUMN vision_prompts.texte IS 'Instructions exactes envoyées au modèle.';
COMMENT ON COLUMN vision_prompts.modele_cible IS 'Modèle visé par ce prompt (gemma/gemini…).';
COMMENT ON COLUMN vision_prompts.note IS 'Notes internes (date, motif de la révision).';

-- ============================================================================
-- VISION_ANALYSES — une exécution complète de vision sur un fichier.
-- Une analyse = (file_id, moteur, prompt_version) : l'UNIQUE interdit le doublon
-- de la même exécution. `embedding` reste NULL en V1 (cf. en-tête).
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_analyses (
    id             BIGSERIAL PRIMARY KEY,
    file_id        INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    moteur         TEXT NOT NULL,
    prompt_version TEXT NOT NULL REFERENCES vision_prompts(version),
    description    TEXT NOT NULL,
    embedding      public.vector(1024),
    n_images       SMALLINT,
    source_images  TEXT,
    tokens_entree  INTEGER,
    tokens_sortie  INTEGER,
    tokens_pensee  INTEGER,
    duree_appel_s  REAL,
    chemin_json    TEXT,
    cree_le        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (file_id, moteur, prompt_version)
);

COMMENT ON TABLE vision_analyses IS
  'Résultat d''une passe vision complète sur un rush, par moteur et version de prompt.';
COMMENT ON COLUMN vision_analyses.file_id IS 'Rush analysé (public.files).';
COMMENT ON COLUMN vision_analyses.moteur IS 'Identifiant du modèle (gemma-4-31b-it, gemini-3.6-flash), tous deux via l''API Google. Les deux analyses d''un même rush coexistent sans s''écraser.';
COMMENT ON COLUMN vision_analyses.prompt_version IS 'Version de vision_prompts utilisée — reproductibilité via UNIQUE (file_id, moteur, prompt_version).';
COMMENT ON COLUMN vision_analyses.embedding IS
  'Empreinte sémantique du TEXTE de la description (pas de l''image), public.vector(1024), même modèle que consolidated_segment (multilingual-e5-large) — c''est cette identité de modèle qui permettra de croiser parole et image dans une seule recherche. NULL en V1.';
COMMENT ON COLUMN vision_analyses.n_images IS 'Nombre d''images réellement envoyées au modèle.';
COMMENT ON COLUMN vision_analyses.source_images IS 'Provenance des images : ''original'' (extraites du rush 4K puis réduites en 720p au filtre Lanczos) ou ''proxy'' (cas des .insv 360, illisibles par ffmpeg).';
COMMENT ON COLUMN vision_analyses.tokens_entree IS 'Tokens d''entrée rapportés par le fournisseur (suivi quota).';
COMMENT ON COLUMN vision_analyses.tokens_sortie IS 'Tokens de sortie (suivi quota).';
COMMENT ON COLUMN vision_analyses.tokens_pensee IS 'Tokens de raisonnement (modèles qui en exposent).';
COMMENT ON COLUMN vision_analyses.duree_appel_s IS 'Durée de l''appel modèle en secondes.';
COMMENT ON COLUMN vision_analyses.chemin_json IS 'Chemin du JSON brut sauvegardé pour audit.';

-- ============================================================================
-- VISION_SEGMENTS — découpage temporel « quoi se passe OÙ », à la seconde près.
-- Granularité mesurée : 25 à 47 repères par rush sur images horodatées.
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_segments (
    id         BIGSERIAL PRIMARY KEY,
    analyse_id BIGINT  NOT NULL REFERENCES vision_analyses(id) ON DELETE CASCADE,
    file_id    INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    t_debut_s  REAL NOT NULL,
    t_fin_s    REAL,
    texte      TEXT NOT NULL,
    embedding  public.vector(1024)
);

COMMENT ON TABLE vision_segments IS
  'Sous-segments temporels d''une analyse : permet de répondre « où se passe X » et pas seulement « quel rush le contient ».';
COMMENT ON COLUMN vision_segments.analyse_id IS 'Analyse parente (vision_analyses).';
COMMENT ON COLUMN vision_segments.file_id IS 'Dénormalisé de l''analyse pour interroger sans jointure.';
COMMENT ON COLUMN vision_segments.t_debut_s IS 'Début du repère, en secondes depuis le début du rush.';
COMMENT ON COLUMN vision_segments.t_fin_s IS 'Fin du repère. NULL si ponctuel (image unique).';
COMMENT ON COLUMN vision_segments.embedding IS 'Descripteur du segment, public.vector(1024). NULL en V1.';

-- ============================================================================
-- VISION_OBSERVATIONS — faits visuels détectés (dossards/plaques).
-- `certitude` distingue une lecture sûre d''une lecture hésitante (signale fiable,
-- cf. en-tête) ; `plausible` = la valeur passe la liste blanche 01-78, appliquée
-- EN SORTIE et jamais dans le prompt.
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_observations (
    id         BIGSERIAL PRIMARY KEY,
    analyse_id BIGINT  NOT NULL REFERENCES vision_analyses(id) ON DELETE CASCADE,
    file_id    INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    type       TEXT NOT NULL,
    valeur     TEXT NOT NULL,
    certitude  TEXT NOT NULL,
    t_debut_s  REAL,
    person_id  INTEGER REFERENCES persons(id),
    plausible  BOOLEAN NOT NULL DEFAULT true,
    CONSTRAINT vision_observations_type_check   CHECK (type IN ('dossard', 'plaque')),
    CONSTRAINT vision_observations_certitude_check CHECK (certitude IN ('affirme', 'incertain'))
);

COMMENT ON TABLE vision_observations IS
  'Faits visuels : numéro de dossard lu sur un maillot, plaque de véhicule, etc.';
COMMENT ON COLUMN vision_observations.type IS 'Fermé : dossard | plaque.';
COMMENT ON COLUMN vision_observations.valeur IS 'Valeur lue (ex. numéro de dossard).';
COMMENT ON COLUMN vision_observations.certitude IS 'affirme | incertain. Aucun dossard faux n''a jamais été « affirmé » sur 105 appels (signal fiable).';
COMMENT ON COLUMN vision_observations.t_debut_s IS 'Moment (approx.) de l''observation dans le rush.';
COMMENT ON COLUMN vision_observations.person_id IS 'Personne éventuellement identifiée à partir de cette observation.';
COMMENT ON COLUMN vision_observations.plausible IS
  'TRUE si la valeur passe la liste blanche 01-78 appliquée EN SORTIE. Jamais de liste dans le prompt (risque de lecture calée).';

-- ============================================================================
-- VISION_JOBS — file d''attente de traitement.
-- Trois files logiques (gemma, gemini auto, gemini prioritaire) réalisées par
-- `priorite` : un simple ORDER BY priorite DESC, id suffit, pas de synchronisation.
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_jobs (
    id           BIGSERIAL PRIMARY KEY,
    file_id      INTEGER NOT NULL REFERENCES files(id) ON DELETE CASCADE,
    moteur       TEXT NOT NULL,
    priorite     SMALLINT NOT NULL DEFAULT 0,
    statut       TEXT NOT NULL DEFAULT 'en_attente',
    tentatives   SMALLINT NOT NULL DEFAULT 0,
    prochaine_le TIMESTAMPTZ,
    erreur       TEXT,
    cree_le      TIMESTAMPTZ NOT NULL DEFAULT now(),
    debut_le     TIMESTAMPTZ,
    fin_le       TIMESTAMPTZ,
    UNIQUE (file_id, moteur),
    CONSTRAINT vision_jobs_statut_check CHECK (statut IN ('en_attente', 'en_cours', 'fait', 'echec'))
);

COMMENT ON TABLE vision_jobs IS 'File d''attente des analyses vision, triée par (priorite DESC, id).';
COMMENT ON COLUMN vision_jobs.priorite IS '3 files logiques : 0=gemma fond de file, 1=gemini auto, 2=gemini prioritaire (choix humain).';
COMMENT ON COLUMN vision_jobs.statut IS 'en_attente | en_cours | fait | echec.';
COMMENT ON COLUMN vision_jobs.tentatives IS 'Nombre de relances déjà tentées (guide la remise en file).';
COMMENT ON COLUMN vision_jobs.prochaine_le IS 'Interdit de retenter avant cette date (cooldown).';
COMMENT ON COLUMN vision_jobs.erreur IS 'Dernier message d''erreur du job en échec.';

-- ============================================================================
-- VISION_QUOTA — comptage par (jour, moteur) aligné sur le cycle réel Google.
-- `jour_pacifique` : Google remet les compteurs à zéro à minuit heure du
-- PACIFIQUE (pas minuit en France) — la clé primaire colle au cycle de facturation.
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_quota (
    jour_pacifique DATE NOT NULL,
    moteur         TEXT NOT NULL,
    requetes       INTEGER NOT NULL DEFAULT 0,
    tokens_entree  BIGINT NOT NULL DEFAULT 0,
    tokens_sortie  BIGINT NOT NULL DEFAULT 0,
    PRIMARY KEY (jour_pacifique, moteur)
);

COMMENT ON TABLE vision_quota IS 'Consommation journalière par moteur, dans le fuseau PACIFIQUE (cycle de réinitialisation Google).';
COMMENT ON COLUMN vision_quota.jour_pacifique IS 'Jour ouvrable compté selon minuit heure du Pacifique.';
COMMENT ON COLUMN vision_quota.moteur IS 'Moteur concerné (gemma/gemini).';
COMMENT ON COLUMN vision_quota.requetes IS 'Nombre d''appels du jour.';
COMMENT ON COLUMN vision_quota.tokens_entree IS 'Tokens d''entrée cumulés du jour.';
COMMENT ON COLUMN vision_quota.tokens_sortie IS 'Tokens de sortie cumulés du jour.';

-- ============================================================================
-- VISION_CONTROLE — interrupteur général du module (unique ligne).
-- id=1 avec CHECK(id = 1) : impossible d''insérer accidentellement une 2e ligne.
-- ============================================================================
CREATE TABLE IF NOT EXISTS vision_controle (
    id     SMALLINT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    etat   TEXT NOT NULL DEFAULT 'arrete',
    maj_le TIMESTAMPTZ NOT NULL DEFAULT now(),
    note   TEXT,
    CONSTRAINT vision_controle_etat_check CHECK (etat IN ('en_marche', 'pause', 'arrete'))
);

COMMENT ON TABLE vision_controle IS 'Coupe-circuit général de la vision. Une seule ligne (id=1).';
COMMENT ON COLUMN vision_controle.etat IS 'en_marche | pause | arrete. Passer la ligne à arrete bloque de nouveaux jobs côté code.';

-- Ligne unique de contrôle, pré-arretée : la vision ne démarre qu''à la demande.
INSERT INTO vision_controle (id, etat)
VALUES (1, 'arrete')
ON CONFLICT (id) DO NOTHING;

-- ============================================================================
-- INDEX — consultation et tri.
--   - idx_vision_jobs_file : file d''attente triable (moteur, statut, priorite DESC, id)
--   - XXX_file_id : retrouver tout ce qui concerne un rush
--   - vision_observations(valeur) : recherche par dossard/plaque directement
-- ============================================================================
CREATE INDEX IF NOT EXISTS idx_vision_jobs_file
    ON vision_jobs (moteur, statut, priorite DESC, id);
CREATE INDEX IF NOT EXISTS idx_vision_analyses_file_id
    ON vision_analyses (file_id);
CREATE INDEX IF NOT EXISTS idx_vision_segments_file_id
    ON vision_segments (file_id);
CREATE INDEX IF NOT EXISTS idx_vision_observations_file_id
    ON vision_observations (file_id);
CREATE INDEX IF NOT EXISTS idx_vision_observations_valeur
    ON vision_observations (valeur);

COMMIT;
