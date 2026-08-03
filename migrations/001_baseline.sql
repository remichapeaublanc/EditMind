-- ============================================================================
-- 001_baseline.sql — schéma complet (sans données), généré depuis le dump
-- pg_dump de la base réelle editmind_legacy au 2026-08-02
-- (EditMind_v0_2026-08-01/postgres/data/editmind_legacy_dump_20260802.sql).
--
-- Pour une base EXISTANTE (celle du NAS) : NE PAS EXÉCUTER cette migration
-- telle quelle — elle documente un schéma déjà en place. L'enregistrer comme
-- appliquée sans l'exécuter :
--   python3 migrations/migrate.py --mark-applied 001
--
-- Pour une base neuve, elle s'applique normalement via migrate.py.
-- Les méta-commandes psql \restrict / \unrestrict générées par pg_dump 16.14
-- ont été retirées : elles ne sont pas du SQL valide et cassent l'exécution
-- via psycopg2 (le chemin utilisé par migrate.py).
-- ============================================================================

--
-- PostgreSQL database dump
--


-- Dumped from database version 16.14 (Debian 16.14-1.pgdg12+1)
-- Dumped by pg_dump version 16.14 (Debian 16.14-1.pgdg12+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: narrative; Type: SCHEMA; Schema: -; Owner: editmind_user
--

CREATE SCHEMA narrative;


ALTER SCHEMA narrative OWNER TO editmind_user;

--
-- Name: SCHEMA narrative; Type: COMMENT; Schema: -; Owner: editmind_user
--

COMMENT ON SCHEMA narrative IS 'Module narratif EditMind. Contient les tables liées à la construction de l''ours du film LRT (scènes, blocs, séquences, arcs, etc.). Phase 1 minimal — sera étendu Phase 2.';


--
-- Name: transcription; Type: SCHEMA; Schema: -; Owner: editmind_user
--

CREATE SCHEMA transcription;


ALTER SCHEMA transcription OWNER TO editmind_user;

--
-- Name: SCHEMA transcription; Type: COMMENT; Schema: -; Owner: editmind_user
--

COMMENT ON SCHEMA transcription IS 'Transcriptions Gladia + Whisper des fichiers audio/vidéo. Indexation SQL pour accès rapide depuis les sous-agents narratifs et l''API. Les JSON bruts restent la source de vérité (voir /lrt/TRANSCRIPT/ pour Gladia et /lrt/TRANSCRIPT_WHISPER/ pour Whisper).';


--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: 
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';


--
-- Name: set_updated_at(); Type: FUNCTION; Schema: narrative; Owner: editmind_user
--

CREATE FUNCTION narrative.set_updated_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$;


ALTER FUNCTION narrative.set_updated_at() OWNER TO editmind_user;

SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: act; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.act (
    id integer NOT NULL,
    "position" integer NOT NULL,
    title text NOT NULL,
    description text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE narrative.act OWNER TO editmind_user;

--
-- Name: TABLE act; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.act IS 'v5 : actes dynamiques de l''ours. L''utilisateur peut ajouter, renommer, réordonner. Par défaut 3 (Anticipation/Galère/Entraide), modifiable.';


--
-- Name: act_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.act_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.act_id_seq OWNER TO editmind_user;

--
-- Name: act_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.act_id_seq OWNED BY narrative.act.id;


--
-- Name: cached_clip; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.cached_clip (
    id integer NOT NULL,
    sequence_id integer NOT NULL,
    editmind_clip_id uuid NOT NULL,
    track_index text NOT NULL,
    timeline_position_s real NOT NULL,
    duration_s real NOT NULL,
    media_type text NOT NULL,
    source_file_id integer,
    source_tc_in_s real,
    source_tc_out_s real,
    title text,
    synopsis text,
    justification text,
    citation_verbatim text,
    rating_ai smallint,
    rating_human smallint,
    score_composite real,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    origin text DEFAULT 'human'::text NOT NULL,
    xml_clipitem_id text,
    is_external_media boolean DEFAULT false NOT NULL,
    CONSTRAINT cached_clip_media_type_check CHECK ((media_type = ANY (ARRAY['rush'::text, 'music'::text, 'title'::text, 'black'::text, 'voiceover'::text, 'other'::text]))),
    CONSTRAINT cached_clip_origin_check CHECK ((origin = ANY (ARRAY['human'::text, 'ai'::text]))),
    CONSTRAINT cached_clip_rating_ai_check CHECK (((rating_ai >= 0) AND (rating_ai <= 5))),
    CONSTRAINT cached_clip_rating_human_check CHECK (((rating_human >= 0) AND (rating_human <= 5)))
);


ALTER TABLE narrative.cached_clip OWNER TO editmind_user;

--
-- Name: TABLE cached_clip; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.cached_clip IS 'v6.0 cache régénéré à chaque save .otio. La source de vérité reste le fichier .otio sur disque (narrative.sequence.timeline_path) — cette table est juste un cache pour les requêtes SQL des sous-agents.';


--
-- Name: COLUMN cached_clip.origin; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.cached_clip.origin IS 'v6.1 Option C : human (uploadé Premiere, tabula rasa à chaque import) ou ai (généré par sous-agent via append_clips). Préservé entre versions IA, réinitialisé à human à chaque import humain.';


--
-- Name: COLUMN cached_clip.xml_clipitem_id; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.cached_clip.xml_clipitem_id IS 'v6.1 : valeur de l''attribut id="..." du <clipitem> dans xml_source_path. Utile pour matching/debug, pas pour logique métier.';


--
-- Name: COLUMN cached_clip.is_external_media; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.cached_clip.is_external_media IS 'v6.1 : TRUE si le rush n''est pas dans public.files (ajouté manuellement dans Premiere par Rémi). Dans ce cas source_file_id est NULL.';


--
-- Name: cached_clip_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.cached_clip_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.cached_clip_id_seq OWNER TO editmind_user;

--
-- Name: cached_clip_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.cached_clip_id_seq OWNED BY narrative.cached_clip.id;


--
-- Name: clip_link; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.clip_link (
    id integer NOT NULL,
    clip_uuid_a uuid NOT NULL,
    clip_uuid_b uuid NOT NULL,
    sequence_a_id integer NOT NULL,
    sequence_b_id integer NOT NULL,
    link_type text NOT NULL,
    notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT clip_link_check CHECK ((clip_uuid_a <> clip_uuid_b)),
    CONSTRAINT clip_link_link_type_check CHECK ((link_type = ANY (ARRAY['echo'::text, 'contrechamp'::text, 'reponse'::text, 'rime'::text, 'contraste'::text])))
);


ALTER TABLE narrative.clip_link OWNER TO editmind_user;

--
-- Name: TABLE clip_link; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.clip_link IS 'v6.0 liens narratifs entre clips de séquences différentes (échos thématiques, contre-champs, rimes visuelles).';


--
-- Name: clip_link_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.clip_link_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.clip_link_id_seq OWNER TO editmind_user;

--
-- Name: clip_link_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.clip_link_id_seq OWNED BY narrative.clip_link.id;


--
-- Name: narrative_arc; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.narrative_arc (
    id integer NOT NULL,
    title text NOT NULL,
    description text,
    arc_type text NOT NULL,
    person_id integer,
    allan_revelation_level smallint,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    deleted_at timestamp with time zone,
    CONSTRAINT narrative_arc_allan_revelation_level_check CHECK (((allan_revelation_level IS NULL) OR ((allan_revelation_level >= 0) AND (allan_revelation_level <= 5)))),
    CONSTRAINT narrative_arc_arc_type_check CHECK ((arc_type = ANY (ARRAY['participant'::text, 'thematic'::text, 'emotional'::text])))
);


ALTER TABLE narrative.narrative_arc OWNER TO editmind_user;

--
-- Name: TABLE narrative_arc; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.narrative_arc IS 'Trajectoire narrative longue : participant / thematic / emotional.
   Pour arcs participants, référence vers public.persons. Relation N-N avec blocs via block_arc.';


--
-- Name: COLUMN narrative_arc.allan_revelation_level; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.narrative_arc.allan_revelation_level IS 'Spécifique au fil rouge Participant A : 0 absent / 1 mentionné / 2 aperçu / 3 arrière-plan / 4 gros plan / 5 arc principal';


--
-- Name: narrative_arc_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.narrative_arc_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.narrative_arc_id_seq OWNER TO editmind_user;

--
-- Name: narrative_arc_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.narrative_arc_id_seq OWNED BY narrative.narrative_arc.id;


--
-- Name: narrative_link; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.narrative_link (
    id integer NOT NULL,
    from_type text NOT NULL,
    from_id integer NOT NULL,
    to_type text NOT NULL,
    to_id integer NOT NULL,
    link_type text DEFAULT 'natural'::text NOT NULL,
    matter_type text,
    matter_id integer,
    matter_voice_over_text text,
    state text DEFAULT 'suggested'::text NOT NULL,
    rating_human smallint,
    rating_ai smallint,
    justification text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    sequence_id integer,
    editmind_clip_id uuid,
    CONSTRAINT narrative_link_from_type_check CHECK ((from_type = ANY (ARRAY['block'::text, 'scene'::text, 'sequence'::text]))),
    CONSTRAINT narrative_link_link_type_check CHECK ((link_type = ANY (ARRAY['natural'::text, 'illustration'::text, 'voice_over'::text, 'intermediate_rush'::text, 'empty'::text, 'cut_transition'::text, 'title'::text]))),
    CONSTRAINT narrative_link_matter_type_check CHECK (((matter_type IS NULL) OR (matter_type = ANY (ARRAY['rush_segment'::text, 'illustration'::text, 'voice_over_text'::text])))),
    CONSTRAINT narrative_link_rating_ai_check CHECK (((rating_ai IS NULL) OR ((rating_ai >= 0) AND (rating_ai <= 5)))),
    CONSTRAINT narrative_link_rating_human_check CHECK (((rating_human IS NULL) OR ((rating_human >= 0) AND (rating_human <= 5)))),
    CONSTRAINT narrative_link_state_check CHECK ((state = ANY (ARRAY['suggested'::text, 'needs_filling'::text, 'validated'::text, 'active_in_cut'::text]))),
    CONSTRAINT narrative_link_to_type_check CHECK ((to_type = ANY (ARRAY['block'::text, 'scene'::text, 'sequence'::text])))
);


ALTER TABLE narrative.narrative_link OWNER TO editmind_user;

--
-- Name: TABLE narrative_link; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.narrative_link IS 'Lien polymorphe entre 2 entités narratives (block/scene/sequence). Peut porter sa propre matière (matter_*).
   Si état ''needs_filling'' : lien sans matière, à combler par voice_over ou illustration.';


--
-- Name: narrative_link_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.narrative_link_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.narrative_link_id_seq OWNER TO editmind_user;

--
-- Name: narrative_link_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.narrative_link_id_seq OWNED BY narrative.narrative_link.id;


--
-- Name: sequence; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.sequence (
    id integer NOT NULL,
    version_string text NOT NULL,
    notes text,
    is_current boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    parent_sequence_id integer,
    major_version smallint DEFAULT 1 NOT NULL,
    minor_version integer DEFAULT 1 NOT NULL,
    narrative_axis text,
    xml_source_path text,
    xml_export_path text,
    timeline_path text,
    status text DEFAULT 'populated'::text NOT NULL,
    title text,
    synopsis text,
    intention text,
    act_id integer,
    rating_human smallint,
    rating_ai smallint,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    archived_at timestamp with time zone,
    order_in_act smallint,
    CONSTRAINT sequence_rating_ai_check CHECK (((rating_ai >= 0) AND (rating_ai <= 5))),
    CONSTRAINT sequence_rating_human_check CHECK (((rating_human >= 0) AND (rating_human <= 5))),
    CONSTRAINT sequence_status_check CHECK ((status = ANY (ARRAY['draft'::text, 'populated'::text, 'validated'::text])))
);


ALTER TABLE narrative.sequence OWNER TO editmind_user;

--
-- Name: TABLE sequence; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.sequence IS 'Ours (timeline du film) versionné. Un seul is_current=true à la fois. Format version libre : "2.3", "3.1", "1.0-alpha".';


--
-- Name: COLUMN sequence.parent_sequence_id; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.parent_sequence_id IS 'v5 : snapshot source si fork majeur (V2.1 parent = V1.150 par exemple). NULL si premier ours.';


--
-- Name: COLUMN sequence.major_version; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.major_version IS 'v5 : version majeure (1, 2, 3...). Chaque version majeure = nouvelle branche narrative.';


--
-- Name: COLUMN sequence.minor_version; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.minor_version IS 'v5 : version mineure incrémentée à chaque "Enregistrer". V1.1, V1.2, ... V1.150.';


--
-- Name: COLUMN sequence.narrative_axis; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.narrative_axis IS 'v5.1 : label textuel de l''axe narratif (ex: "nicolas-destructure", "allan-revelation"). Propagé aux snapshots mineurs via POST /cuts/{id}/save. Changer d''axe = POST /cuts/new_axis (major+1, feuille blanche).';


--
-- Name: COLUMN sequence.xml_source_path; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.xml_source_path IS 'v5.1 : chemin du XML uploadé via POST /cuts/{id}/import_xml qui a créé ce cut. NULL si cut créé côté IA sans upload.';


--
-- Name: COLUMN sequence.xml_export_path; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.xml_export_path IS 'v5.1 : chemin du dernier XML exporté via GET /cuts/{id}/export_xml. Mis à jour à chaque export.';


--
-- Name: COLUMN sequence.timeline_path; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.timeline_path IS 'v6.0 : chemin du fichier .otio JSON sur disque (source de vérité de la timeline). Si NULL pour status=draft : .otio vide à créer à la première manipulation.';


--
-- Name: COLUMN sequence.status; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.status IS 'v6.0 : draft = idée pure (texte uniquement, .otio vide ou absent), populated = au moins 1 plan, validated = notation humaine ≥4★.';


--
-- Name: COLUMN sequence.archived_at; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.archived_at IS 'v6.0 Sprint 2C : soft-delete. NULL = sequence active, NOT NULL = archivee. Affichage UI dans la zone Archives (modale) avec bouton Desarchiver.';


--
-- Name: COLUMN sequence.order_in_act; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON COLUMN narrative.sequence.order_in_act IS 'v6.0 Sprint 2C : ordre dans la colonne de l''acte (zone "Mon film par actes"). NULL si la sequence n''est pas dans un acte. Sinon position 1..N. Reordonnable via drag-and-drop dans l''UI.';


--
-- Name: sequence_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.sequence_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.sequence_id_seq OWNER TO editmind_user;

--
-- Name: sequence_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.sequence_id_seq OWNED BY narrative.sequence.id;


--
-- Name: sequence_tree; Type: VIEW; Schema: narrative; Owner: editmind_user
--

CREATE VIEW narrative.sequence_tree AS
 SELECT c.id,
    ((('V'::text || c.major_version) || '.'::text) || c.minor_version) AS version,
    c.version_string,
    c.parent_sequence_id AS parent_cut_id,
    p.major_version AS parent_major,
    p.minor_version AS parent_minor,
    c.is_current,
    c.notes,
    c.created_at
   FROM (narrative.sequence c
     LEFT JOIN narrative.sequence p ON ((p.id = c.parent_sequence_id)))
  ORDER BY c.major_version, c.minor_version;


ALTER VIEW narrative.sequence_tree OWNER TO editmind_user;

--
-- Name: theme; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.theme (
    id integer NOT NULL,
    name text NOT NULL,
    description text,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE narrative.theme OWNER TO editmind_user;

--
-- Name: TABLE theme; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.theme IS 'Motifs narratifs récurrents (ex: "moto-compagnon", "entraide", "solitude").';


--
-- Name: theme_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.theme_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.theme_id_seq OWNER TO editmind_user;

--
-- Name: theme_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.theme_id_seq OWNED BY narrative.theme.id;


--
-- Name: verification_report; Type: TABLE; Schema: narrative; Owner: editmind_user
--

CREATE TABLE narrative.verification_report (
    id integer NOT NULL,
    generated_at timestamp with time zone DEFAULT now() NOT NULL,
    generated_by text,
    verdict text,
    report_text text,
    candidate_rushes_json jsonb,
    sequence_id integer,
    editmind_clip_id uuid,
    CONSTRAINT verification_report_verdict_check CHECK (((verdict IS NULL) OR (verdict = ANY (ARRAY['doable'::text, 'partial'::text, 'blocked'::text]))))
);


ALTER TABLE narrative.verification_report OWNER TO editmind_user;

--
-- Name: TABLE verification_report; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON TABLE narrative.verification_report IS 'Historique des rapports de vérification IA. Un bloc peut avoir plusieurs rapports successifs.';


--
-- Name: verification_report_id_seq; Type: SEQUENCE; Schema: narrative; Owner: editmind_user
--

CREATE SEQUENCE narrative.verification_report_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE narrative.verification_report_id_seq OWNER TO editmind_user;

--
-- Name: verification_report_id_seq; Type: SEQUENCE OWNED BY; Schema: narrative; Owner: editmind_user
--

ALTER SEQUENCE narrative.verification_report_id_seq OWNED BY narrative.verification_report.id;


--
-- Name: audio_segments; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.audio_segments (
    id integer NOT NULL,
    file_id integer,
    speaker_id integer,
    start_ms integer NOT NULL,
    end_ms integer NOT NULL,
    emotion text,
    emotion_score real,
    energy_level real,
    speech_rate real,
    sound_type text,
    notes text,
    CONSTRAINT audio_segments_energy_level_check CHECK (((energy_level >= (0)::double precision) AND (energy_level <= (1)::double precision)))
);


ALTER TABLE public.audio_segments OWNER TO editmind_user;

--
-- Name: TABLE audio_segments; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.audio_segments IS 'Segments audio — classification fine (parole, musique, ambiance, etc.)';


--
-- Name: COLUMN audio_segments.sound_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.audio_segments.sound_type IS 'Type: speech, music, ambient, silence, engine, crowd';


--
-- Name: audio_segments_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.audio_segments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.audio_segments_id_seq OWNER TO editmind_user;

--
-- Name: audio_segments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.audio_segments_id_seq OWNED BY public.audio_segments.id;


--
-- Name: camera_tc_offsets; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.camera_tc_offsets (
    id integer NOT NULL,
    day_label text NOT NULL,
    camera text NOT NULL,
    operator text,
    offset_seconds double precision,
    offset_stddev double precision,
    n_sync_points integer,
    reference_camera text,
    method text,
    notes text,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.camera_tc_offsets OWNER TO editmind_user;

--
-- Name: camera_tc_offsets_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.camera_tc_offsets_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.camera_tc_offsets_id_seq OWNER TO editmind_user;

--
-- Name: camera_tc_offsets_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.camera_tc_offsets_id_seq OWNED BY public.camera_tc_offsets.id;


--
-- Name: checkpoint_passages; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.checkpoint_passages (
    id bigint NOT NULL,
    person_id integer,
    bib_number integer NOT NULL,
    stage_code text NOT NULL,
    checkpoint_name text NOT NULL,
    checkpoint_type text,
    troncon text,
    passed_at timestamp with time zone NOT NULL
);


ALTER TABLE public.checkpoint_passages OWNER TO editmind_user;

--
-- Name: checkpoint_passages_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.checkpoint_passages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.checkpoint_passages_id_seq OWNER TO editmind_user;

--
-- Name: checkpoint_passages_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.checkpoint_passages_id_seq OWNED BY public.checkpoint_passages.id;


--
-- Name: claims; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.claims (
    id integer NOT NULL,
    entity_type text NOT NULL,
    entity_id integer NOT NULL,
    claim_type text NOT NULL,
    value_text text,
    value_int integer,
    value_float real,
    value_json jsonb,
    value_ref_id integer,
    value_ref_type text,
    confidence real DEFAULT 1.0 NOT NULL,
    aggregated_confidence real,
    source_type text NOT NULL,
    source_model text,
    source_prompt text,
    llm_analysis_id integer,
    status text DEFAULT 'auto'::text NOT NULL,
    validated_by text,
    validated_at timestamp with time zone,
    notes text,
    created_at timestamp with time zone DEFAULT now(),
    CONSTRAINT claims_confidence_check CHECK (((confidence >= (0)::double precision) AND (confidence <= (1)::double precision)))
);


ALTER TABLE public.claims OWNER TO editmind_user;

--
-- Name: TABLE claims; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.claims IS 'TABLE CENTRALE DU SYSTÈME D ANALYSE MULTIMODALE.
   Chaque affirmation sur le corpus est stockée comme un claim
   indépendant avec sa source et sa confiance.
   Plusieurs sources peuvent faire des claims identiques ou
   contradictoires sur la même entité — elles s accumulent.';


--
-- Name: COLUMN claims.entity_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.claims.entity_type IS 'Type de l entité concernée. Détermine dans quelle table
   chercher entity_id. Ex: entity_type=file → files.id';


--
-- Name: COLUMN claims.confidence; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.claims.confidence IS 'Confiance de CETTE source uniquement (0.0 à 1.0).
   Ne pas modifier après création.';


--
-- Name: COLUMN claims.aggregated_confidence; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.claims.aggregated_confidence IS 'Score calculé en agrégeant toutes les sources non-rejetées.
   Mis à jour par le script aggregate_claims.py après chaque batch.';


--
-- Name: COLUMN claims.source_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.claims.source_type IS 'Origine de l analyse : metadata, llm_text, llm_vision, ocr,
   face_recognition, acoustic, human.';


--
-- Name: claim_confidence_summary; Type: VIEW; Schema: public; Owner: editmind_user
--

CREATE VIEW public.claim_confidence_summary AS
 SELECT entity_type,
    entity_id,
    claim_type,
    value_text,
    value_ref_id,
    value_ref_type,
    count(*) AS total_sources,
    round((avg(confidence))::numeric, 3) AS avg_confidence,
    max(confidence) AS max_confidence,
    count(*) FILTER (WHERE ((confidence > (0.6)::double precision) AND (status <> ALL (ARRAY['rejected'::text, 'superseded'::text])))) AS confirming_sources,
    count(*) FILTER (WHERE ((confidence < (0.4)::double precision) AND (status <> ALL (ARRAY['rejected'::text, 'superseded'::text])))) AS contradicting_sources,
    bool_or((status = 'confirmed'::text)) AS human_confirmed,
    bool_or((status = 'rejected'::text)) AS human_rejected,
    string_agg(DISTINCT source_type, ', '::text ORDER BY source_type) AS sources_list,
    max(created_at) AS last_updated
   FROM public.claims
  WHERE (status <> 'superseded'::text)
  GROUP BY entity_type, entity_id, claim_type, value_text, value_ref_id, value_ref_type;


ALTER VIEW public.claim_confidence_summary OWNER TO editmind_user;

--
-- Name: VIEW claim_confidence_summary; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON VIEW public.claim_confidence_summary IS 'Vue agrégée des claims par entité/type/valeur.
   Usage principal : savoir si une affirmation est confirmée
   par plusieurs sources et à quel niveau de confiance.';


--
-- Name: claims_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.claims_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.claims_id_seq OWNER TO editmind_user;

--
-- Name: claims_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.claims_id_seq OWNED BY public.claims.id;


--
-- Name: decisions; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.decisions (
    id integer NOT NULL,
    entity_type text NOT NULL,
    entity_id integer NOT NULL,
    decision text NOT NULL,
    reason text,
    made_by text DEFAULT 'human'::text,
    session_id integer,
    created_at timestamp with time zone DEFAULT now(),
    CONSTRAINT decisions_entity_type_check CHECK ((entity_type = ANY (ARRAY['file'::text, 'sequence'::text, 'scene'::text, 'person'::text, 'theme'::text])))
);


ALTER TABLE public.decisions OWNER TO editmind_user;

--
-- Name: TABLE decisions; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.decisions IS 'Décisions éditoriales — historique tracé (humain et IA)';


--
-- Name: COLUMN decisions.entity_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.decisions.entity_type IS 'Type entité: file, sequence, scene, person, theme';


--
-- Name: decisions_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.decisions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.decisions_id_seq OWNER TO editmind_user;

--
-- Name: decisions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.decisions_id_seq OWNED BY public.decisions.id;


--
-- Name: file_scenes; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.file_scenes (
    file_id integer NOT NULL,
    scene_id integer NOT NULL,
    start_ms integer,
    end_ms integer
);


ALTER TABLE public.file_scenes OWNER TO editmind_user;

--
-- Name: TABLE file_scenes; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.file_scenes IS 'Liaison fichiers ↔ scènes (many-to-many)';


--
-- Name: file_tc_sources; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.file_tc_sources (
    id integer NOT NULL,
    file_id integer NOT NULL,
    source text NOT NULL,
    tc_string text,
    tc_seconds double precision,
    tc_date text,
    fps integer,
    probe_field text,
    notes text,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.file_tc_sources OWNER TO editmind_user;

--
-- Name: file_tc_sources_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.file_tc_sources_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.file_tc_sources_id_seq OWNER TO editmind_user;

--
-- Name: file_tc_sources_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.file_tc_sources_id_seq OWNED BY public.file_tc_sources.id;


--
-- Name: file_themes; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.file_themes (
    file_id integer NOT NULL,
    theme_id integer NOT NULL,
    relevance real DEFAULT 1.0,
    source text DEFAULT 'ai'::text
);


ALTER TABLE public.file_themes OWNER TO editmind_user;

--
-- Name: TABLE file_themes; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.file_themes IS 'Liaison fichiers ↔ thèmes (many-to-many avec relevance)';


--
-- Name: file_timing_resolved; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.file_timing_resolved (
    file_id integer NOT NULL,
    wall_clock_start timestamp with time zone,
    wall_clock_end timestamp with time zone,
    method text,
    primary_source text,
    offset_applied_s double precision,
    confidence text,
    is_in_premiere boolean DEFAULT false,
    notes text,
    updated_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.file_timing_resolved OWNER TO editmind_user;

--
-- Name: files; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.files (
    id integer NOT NULL,
    rel_path text NOT NULL,
    filename text NOT NULL,
    extension text NOT NULL,
    source_dir text NOT NULL,
    shoot_date text,
    operator text,
    card_name text,
    camera text,
    duration_s real,
    file_size_bytes bigint,
    video_codec text,
    video_resolution text,
    video_fps real,
    audio_codec text,
    audio_channels integer,
    audio_sample_rate integer,
    audio_streams_json text,
    has_ltc integer DEFAULT 0,
    creation_time text,
    thumbnail_path text,
    status_index text DEFAULT 'pending'::text,
    status_analyze text DEFAULT 'pending'::text,
    status_extract text DEFAULT 'pending'::text,
    status_transcribe text DEFAULT 'pending'::text,
    vision_status text DEFAULT 'pending'::text,
    audio_status text DEFAULT 'pending'::text,
    speaker_status text DEFAULT 'pending'::text,
    audio_rms_db real,
    audio_priority integer,
    audio_has_speech integer,
    extract_path text,
    extract_format text,
    extract_size_bytes bigint,
    extract_best_channel integer,
    extract_channel_scores text,
    transcript_request_id text,
    transcript_status text,
    transcript_path text,
    subtitle_path text,
    transcript_preview text,
    transcript_duration_s real,
    transcript_language text,
    transcript_error text,
    tags text DEFAULT '[]'::text,
    notes text,
    user_priority integer,
    created_at timestamp with time zone DEFAULT now(),
    indexed_at timestamp with time zone,
    analyzed_at timestamp with time zone,
    extracted_at timestamp with time zone,
    transcribed_at timestamp with time zone,
    updated_at timestamp with time zone DEFAULT now(),
    speaker_count integer
);


ALTER TABLE public.files OWNER TO editmind_user;

--
-- Name: TABLE files; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.files IS 'Table principale — un enregistrement par fichier vidéo/audio source';


--
-- Name: COLUMN files.rel_path; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.files.rel_path IS 'Chemin relatif depuis la racine LRT (ex: RUSHES/2026-01-17/TOM/card/file.MP4)';


--
-- Name: COLUMN files.audio_priority; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.files.audio_priority IS 'Priorité audio P1-P5 (1=voix claire, 5=silence/bruit)';


--
-- Name: files_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.files_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.files_id_seq OWNER TO editmind_user;

--
-- Name: files_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.files_id_seq OWNED BY public.files.id;


--
-- Name: gps_copresence; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.gps_copresence (
    id integer NOT NULL,
    tracker_a_id integer NOT NULL,
    tracker_b_id integer NOT NULL,
    day_label text NOT NULL,
    min_distance_m integer NOT NULL,
    duration_100m_s integer DEFAULT 0 NOT NULL,
    duration_500m_s integer DEFAULT 0 NOT NULL,
    duration_1000m_s integer DEFAULT 0 NOT NULL,
    duration_2000m_s integer DEFAULT 0 NOT NULL,
    duration_5000m_s integer DEFAULT 0 NOT NULL,
    duration_10000m_s integer DEFAULT 0 NOT NULL,
    closest_at timestamp with time zone,
    n_events integer DEFAULT 0 NOT NULL,
    computed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT gps_copresence_check CHECK ((tracker_a_id < tracker_b_id))
);


ALTER TABLE public.gps_copresence OWNER TO editmind_user;

--
-- Name: gps_copresence_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.gps_copresence_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.gps_copresence_id_seq OWNER TO editmind_user;

--
-- Name: gps_copresence_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.gps_copresence_id_seq OWNED BY public.gps_copresence.id;


--
-- Name: gps_points; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.gps_points (
    id bigint NOT NULL,
    track_id integer NOT NULL,
    lat double precision NOT NULL,
    lon double precision NOT NULL,
    ele double precision,
    recorded_at timestamp with time zone NOT NULL,
    dist_prev_m double precision,
    elapsed_prev_s double precision,
    speed_kmh double precision,
    gap_type text
);


ALTER TABLE public.gps_points OWNER TO editmind_user;

--
-- Name: gps_points_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.gps_points_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.gps_points_id_seq OWNER TO editmind_user;

--
-- Name: gps_points_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.gps_points_id_seq OWNED BY public.gps_points.id;


--
-- Name: gps_trackers; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.gps_trackers (
    id integer NOT NULL,
    filename_key text NOT NULL,
    category text NOT NULL,
    dossard integer,
    vehicle_code text,
    display_name text NOT NULL,
    person_id integer,
    notes text,
    dnf_day_label text,
    gps_confidence real DEFAULT 1.0,
    CONSTRAINT gps_trackers_gps_confidence_check CHECK (((gps_confidence > (0)::double precision) AND (gps_confidence <= (1.0)::double precision)))
);


ALTER TABLE public.gps_trackers OWNER TO editmind_user;

--
-- Name: COLUMN gps_trackers.gps_confidence; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.gps_trackers.gps_confidence IS 'Confidence weight for GPS signal: 1.0=personal tracker (participant), 0.5=shared vehicle (staff). Synced with operator_tracker_map for consistency.';


--
-- Name: gps_trackers_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.gps_trackers_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.gps_trackers_id_seq OWNER TO editmind_user;

--
-- Name: gps_trackers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.gps_trackers_id_seq OWNED BY public.gps_trackers.id;


--
-- Name: gps_tracks; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.gps_tracks (
    id integer NOT NULL,
    tracker_id integer NOT NULL,
    day_label text NOT NULL,
    gpx_path text NOT NULL,
    point_count integer DEFAULT 0 NOT NULL,
    started_at timestamp with time zone,
    ended_at timestamp with time zone,
    distance_km numeric(8,3)
);


ALTER TABLE public.gps_tracks OWNER TO editmind_user;

--
-- Name: gps_tracks_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.gps_tracks_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.gps_tracks_id_seq OWNER TO editmind_user;

--
-- Name: gps_tracks_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.gps_tracks_id_seq OWNED BY public.gps_tracks.id;


--
-- Name: gps_vehicle_info; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.gps_vehicle_info (
    id integer NOT NULL,
    vehicle_code text NOT NULL,
    friendly_name text,
    vehicle_type text,
    usual_person_ids integer[],
    notes text
);


ALTER TABLE public.gps_vehicle_info OWNER TO editmind_user;

--
-- Name: gps_vehicle_info_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.gps_vehicle_info_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.gps_vehicle_info_id_seq OWNER TO editmind_user;

--
-- Name: gps_vehicle_info_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.gps_vehicle_info_id_seq OWNED BY public.gps_vehicle_info.id;


--
-- Name: jobs; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.jobs (
    id integer NOT NULL,
    file_id integer,
    job_type text NOT NULL,
    status text DEFAULT 'pending'::text,
    priority integer DEFAULT 3,
    attempts integer DEFAULT 0,
    max_attempts integer DEFAULT 3,
    error_message text,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    CONSTRAINT jobs_priority_check CHECK (((priority >= 1) AND (priority <= 5)))
);


ALTER TABLE public.jobs OWNER TO editmind_user;

--
-- Name: TABLE jobs; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.jobs IS 'Queue de traitement — tâches asynchrones (vision, audio, OCR, embeddings)';


--
-- Name: COLUMN jobs.job_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.jobs.job_type IS 'Type: vision, audio, ocr, speaker, embedding, retry';


--
-- Name: COLUMN jobs.status; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.jobs.status IS 'Statut: pending, running, done, error, skipped';


--
-- Name: jobs_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.jobs_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.jobs_id_seq OWNER TO editmind_user;

--
-- Name: jobs_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.jobs_id_seq OWNED BY public.jobs.id;


--
-- Name: llm_analyses; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.llm_analyses (
    id integer NOT NULL,
    scope text NOT NULL,
    scope_file_id integer,
    scope_label text,
    model text NOT NULL,
    prompt_template text,
    raw_response text,
    claims_created integer DEFAULT 0,
    claims_updated integer DEFAULT 0,
    status text DEFAULT 'done'::text,
    tokens_used integer,
    cost_usd real,
    session_id integer,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.llm_analyses OWNER TO editmind_user;

--
-- Name: TABLE llm_analyses; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.llm_analyses IS 'Trace chaque appel LLM : quel périmètre, quel modèle, quel prompt,
   quelle réponse brute. Permet de rejouer ou comparer des analyses.
   Chaque llm_analysis peut générer N claims.';


--
-- Name: llm_analyses_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.llm_analyses_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.llm_analyses_id_seq OWNER TO editmind_user;

--
-- Name: llm_analyses_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.llm_analyses_id_seq OWNED BY public.llm_analyses.id;


--
-- Name: locations; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.locations (
    id integer NOT NULL,
    name text NOT NULL,
    type text,
    gps_lat real,
    gps_lng real,
    notes text
);


ALTER TABLE public.locations OWNER TO editmind_user;

--
-- Name: TABLE locations; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.locations IS 'Lieux de tournage — pistes, bivouacs, villes du parcours';


--
-- Name: COLUMN locations.type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.locations.type IS 'Type: piste, bivouac, route, paddock, ville';


--
-- Name: locations_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.locations_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.locations_id_seq OWNER TO editmind_user;

--
-- Name: locations_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.locations_id_seq OWNED BY public.locations.id;


--
-- Name: narrative_threads; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.narrative_threads (
    id integer NOT NULL,
    title text NOT NULL,
    description text,
    arc text
);


ALTER TABLE public.narrative_threads OWNER TO editmind_user;

--
-- Name: TABLE narrative_threads; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.narrative_threads IS 'Fils narratifs — arcs transversaux du documentaire';


--
-- Name: COLUMN narrative_threads.arc; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.narrative_threads.arc IS 'Position dans arc: exposition, montee, climax, resolution';


--
-- Name: narrative_threads_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.narrative_threads_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.narrative_threads_id_seq OWNER TO editmind_user;

--
-- Name: narrative_threads_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.narrative_threads_id_seq OWNED BY public.narrative_threads.id;


--
-- Name: operator_tracker_map; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.operator_tracker_map (
    id integer NOT NULL,
    operator text NOT NULL,
    tracker_id integer,
    day_label text DEFAULT ''::text NOT NULL,
    gps_confidence real DEFAULT 1.0,
    notes text,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    CONSTRAINT operator_tracker_map_gps_confidence_check CHECK (((gps_confidence > (0)::double precision) AND (gps_confidence <= (1.0)::double precision)))
);


ALTER TABLE public.operator_tracker_map OWNER TO editmind_user;

--
-- Name: TABLE operator_tracker_map; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.operator_tracker_map IS 'Maps camera operators to GPS trackers. Staff operators share vehicles (confidence=0.5), participants have personal trackers (confidence=1.0).';


--
-- Name: COLUMN operator_tracker_map.gps_confidence; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.operator_tracker_map.gps_confidence IS '1.0 = personal tracker, 0.5 = shared vehicle. Used to weight GPS signal in scoring.';


--
-- Name: operator_tracker_map_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.operator_tracker_map_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.operator_tracker_map_id_seq OWNER TO editmind_user;

--
-- Name: operator_tracker_map_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.operator_tracker_map_id_seq OWNED BY public.operator_tracker_map.id;


--
-- Name: person_selfies; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.person_selfies (
    id integer NOT NULL,
    person_id integer NOT NULL,
    filename text NOT NULL,
    original_filename text,
    file_size_bytes bigint,
    duration_s real,
    uploaded_at timestamp with time zone DEFAULT now(),
    gladia_status text DEFAULT 'pending'::text,
    gladia_job_id text,
    gladia_result jsonb,
    pyannote_status text DEFAULT 'pending'::text,
    pyannote_queued_at timestamp with time zone,
    vision_status text DEFAULT 'pending'::text,
    notes text,
    created_at timestamp with time zone DEFAULT now(),
    updated_at timestamp with time zone DEFAULT now(),
    CONSTRAINT person_selfies_gladia_status_check CHECK ((gladia_status = ANY (ARRAY['pending'::text, 'processing'::text, 'done'::text, 'error'::text, 'skipped'::text]))),
    CONSTRAINT person_selfies_pyannote_status_check CHECK ((pyannote_status = ANY (ARRAY['pending'::text, 'queued'::text, 'processing'::text, 'done'::text, 'error'::text, 'skipped'::text]))),
    CONSTRAINT person_selfies_vision_status_check CHECK ((vision_status = ANY (ARRAY['pending'::text, 'queued'::text, 'processing'::text, 'done'::text, 'error'::text, 'skipped'::text])))
);


ALTER TABLE public.person_selfies OWNER TO editmind_user;

--
-- Name: person_selfies_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.person_selfies_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.person_selfies_id_seq OWNER TO editmind_user;

--
-- Name: person_selfies_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.person_selfies_id_seq OWNED BY public.person_selfies.id;


--
-- Name: persons; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.persons (
    id integer NOT NULL,
    name text NOT NULL,
    role text,
    description text,
    reference_voice_path text,
    created_at timestamp with time zone DEFAULT now(),
    reference_face_path text,
    identity_confidence real DEFAULT 1.0,
    updated_at timestamp with time zone DEFAULT now(),
    bib_number integer,
    notes text,
    voice_embedding public.vector(256),
    voice_model text,
    voice_centroid public.vector(256),
    dossard integer,
    race_category text,
    license_plate text,
    license_plate_country text,
    bike_raw text,
    bike_brand text,
    bike_model text,
    bike_engine_cc integer,
    bike_notes text,
    centroid_threshold_used real,
    centroid_n_speakers integer,
    centroid_method text,
    centroid_computed_at timestamp with time zone,
    centroid_target_reached boolean
);


ALTER TABLE public.persons OWNER TO editmind_user;

--
-- Name: TABLE persons; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.persons IS 'Personnes identifiées dans le corpus. Enrichie progressivement
   par toutes les analyses (LLM, vision, audio, humain).
   identity_confidence = confiance sur l existence même de la personne
   (1.0 = personne confirmée, 0.5 = doublon probable avec une autre fiche)';


--
-- Name: COLUMN persons.role; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.persons.role IS 'Rôle: participant, organisateur, cameraman, inconnu';


--
-- Name: COLUMN persons.reference_voice_path; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.persons.reference_voice_path IS 'Chemin vers un échantillon audio propre pour PyAnnote (Phase 3)';


--
-- Name: COLUMN persons.reference_face_path; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.persons.reference_face_path IS 'Chemin vers une photo de référence pour la reconnaissance faciale (Phase 3)';


--
-- Name: persons_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.persons_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.persons_id_seq OWNER TO editmind_user;

--
-- Name: persons_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.persons_id_seq OWNED BY public.persons.id;


--
-- Name: premiere_clips; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.premiere_clips (
    id integer NOT NULL,
    sequence_id integer NOT NULL,
    file_id integer,
    filename text NOT NULL,
    pathurl text,
    track_name text,
    operator text,
    camera text,
    seq_start_frames integer,
    seq_end_frames integer,
    seq_timebase integer,
    seq_start_s double precision,
    src_in_frames integer,
    src_out_frames integer,
    src_fps integer,
    import_tc_string text,
    import_tc_fps integer,
    import_tc_at_in_s double precision,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.premiere_clips OWNER TO editmind_user;

--
-- Name: premiere_clips_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.premiere_clips_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.premiere_clips_id_seq OWNER TO editmind_user;

--
-- Name: premiere_clips_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.premiere_clips_id_seq OWNED BY public.premiere_clips.id;


--
-- Name: premiere_sequences; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.premiere_sequences (
    id integer NOT NULL,
    day_label text NOT NULL,
    shoot_date date NOT NULL,
    sequence_name text,
    timebase integer,
    zero_point_ticks bigint,
    duration_frames integer,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.premiere_sequences OWNER TO editmind_user;

--
-- Name: premiere_sequences_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.premiere_sequences_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.premiere_sequences_id_seq OWNER TO editmind_user;

--
-- Name: premiere_sequences_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.premiere_sequences_id_seq OWNED BY public.premiere_sequences.id;


--
-- Name: race_alerts; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.race_alerts (
    id integer NOT NULL,
    person_id integer,
    bib_number integer NOT NULL,
    alert_type text NOT NULL,
    alerted_at timestamp with time zone NOT NULL,
    tracker_type text
);


ALTER TABLE public.race_alerts OWNER TO editmind_user;

--
-- Name: race_alerts_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.race_alerts_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.race_alerts_id_seq OWNER TO editmind_user;

--
-- Name: race_alerts_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.race_alerts_id_seq OWNED BY public.race_alerts.id;


--
-- Name: race_results; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.race_results (
    id integer NOT NULL,
    person_id integer,
    bib_number integer NOT NULL,
    stage_code text NOT NULL,
    stage_name text,
    status text,
    "position" integer,
    total_time_s integer,
    total_distance_km numeric(8,2),
    validations integer,
    stage_score integer,
    penalty integer DEFAULT 0,
    category_rank integer,
    stage_order integer
);


ALTER TABLE public.race_results OWNER TO editmind_user;

--
-- Name: race_results_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.race_results_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.race_results_id_seq OWNER TO editmind_user;

--
-- Name: race_results_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.race_results_id_seq OWNED BY public.race_results.id;


--
-- Name: scenes; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.scenes (
    id integer NOT NULL,
    parent_id integer,
    type text NOT NULL,
    title text,
    description text,
    date_shoot date,
    location_id integer,
    order_index integer DEFAULT 0,
    notes text,
    CONSTRAINT scenes_type_check CHECK ((type = ANY (ARRAY['journee'::text, 'scene'::text, 'moment'::text])))
);


ALTER TABLE public.scenes OWNER TO editmind_user;

--
-- Name: TABLE scenes; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.scenes IS 'Structure narrative — arbre Journée > Scène > Moment';


--
-- Name: COLUMN scenes.type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.scenes.type IS 'Niveau: journee (racine), scene, moment (feuille)';


--
-- Name: COLUMN scenes.order_index; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.scenes.order_index IS 'Ordre de tri dans le parent';


--
-- Name: scenes_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.scenes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.scenes_id_seq OWNER TO editmind_user;

--
-- Name: scenes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.scenes_id_seq OWNED BY public.scenes.id;


--
-- Name: sequence_threads; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.sequence_threads (
    sequence_id integer NOT NULL,
    narrative_thread_id integer NOT NULL,
    role text
);


ALTER TABLE public.sequence_threads OWNER TO editmind_user;

--
-- Name: TABLE sequence_threads; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.sequence_threads IS 'Liaison séquences ↔ fils narratifs (many-to-many)';


--
-- Name: sequences; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.sequences (
    id integer NOT NULL,
    file_id integer,
    scene_id integer,
    start_ms integer NOT NULL,
    end_ms integer NOT NULL,
    title text,
    status text DEFAULT 'candidate'::text,
    priority integer DEFAULT 3,
    usage_type text,
    notes text,
    created_by text DEFAULT 'human'::text,
    created_at timestamp with time zone DEFAULT now(),
    CONSTRAINT sequences_priority_check CHECK (((priority >= 1) AND (priority <= 5))),
    CONSTRAINT sequences_status_check CHECK ((status = ANY (ARRAY['candidate'::text, 'selected'::text, 'rejected'::text, 'maybe'::text])))
);


ALTER TABLE public.sequences OWNER TO editmind_user;

--
-- Name: TABLE sequences; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.sequences IS 'Séquences sélectionnées — extraits candidats pour le montage';


--
-- Name: COLUMN sequences.usage_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.sequences.usage_type IS 'Type: interview, action, ambiance, broll, transition';


--
-- Name: sequences_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.sequences_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.sequences_id_seq OWNER TO editmind_user;

--
-- Name: sequences_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.sequences_id_seq OWNED BY public.sequences.id;


--
-- Name: sessions; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.sessions (
    id integer NOT NULL,
    started_at timestamp with time zone DEFAULT now(),
    ended_at timestamp with time zone,
    context text,
    rushes_processed integer DEFAULT 0,
    model_used text,
    notes text
);


ALTER TABLE public.sessions OWNER TO editmind_user;

--
-- Name: TABLE sessions; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.sessions IS 'Sessions de travail — trace chaque interaction avec le système';


--
-- Name: COLUMN sessions.model_used; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.sessions.model_used IS 'Modèle IA utilisé (claude-opus-4-6, paligemma2, etc.)';


--
-- Name: sessions_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.sessions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.sessions_id_seq OWNER TO editmind_user;

--
-- Name: sessions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.sessions_id_seq OWNED BY public.sessions.id;


--
-- Name: speaker_candidates; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speaker_candidates (
    id integer NOT NULL,
    speaker_id integer NOT NULL,
    person_id integer NOT NULL,
    s_vocal real,
    s_gps real,
    s_cofile real,
    s_transcript real,
    s_opwin real,
    s_composite real,
    file_id integer,
    detail jsonb,
    computed_at timestamp with time zone DEFAULT now(),
    status text DEFAULT 'suggested'::text,
    CONSTRAINT speaker_candidates_s_cofile_check CHECK (((s_cofile IS NULL) OR ((s_cofile >= (0)::double precision) AND (s_cofile <= (1.0)::double precision)))),
    CONSTRAINT speaker_candidates_s_composite_check CHECK (((s_composite IS NULL) OR ((s_composite >= (0)::double precision) AND (s_composite <= (1.0)::double precision)))),
    CONSTRAINT speaker_candidates_s_gps_check CHECK (((s_gps IS NULL) OR ((s_gps >= (0)::double precision) AND (s_gps <= (1.0)::double precision)))),
    CONSTRAINT speaker_candidates_s_opwin_check CHECK (((s_opwin IS NULL) OR ((s_opwin >= (0)::double precision) AND (s_opwin <= (1.0)::double precision)))),
    CONSTRAINT speaker_candidates_s_transcript_check CHECK (((s_transcript IS NULL) OR ((s_transcript >= (0)::double precision) AND (s_transcript <= (1.0)::double precision)))),
    CONSTRAINT speaker_candidates_s_vocal_check CHECK (((s_vocal IS NULL) OR ((s_vocal >= (0)::double precision) AND (s_vocal <= (1.0)::double precision)))),
    CONSTRAINT speaker_candidates_status_check CHECK ((status = ANY (ARRAY['suggested'::text, 'validated'::text, 'rejected'::text])))
);


ALTER TABLE public.speaker_candidates OWNER TO editmind_user;

--
-- Name: TABLE speaker_candidates; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.speaker_candidates IS 'Scoring table for speaker-to-person candidate matching. Stores 5-signal composite score: 0.40*vocal + 0.20*gps + 0.15*cofile + 0.15*transcript + 0.10*opwin.';


--
-- Name: COLUMN speaker_candidates.s_vocal; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.s_vocal IS 'Cosine similarity between speaker acoustic embedding and person voice_centroid. Range [0, 1].';


--
-- Name: COLUMN speaker_candidates.s_gps; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.s_gps IS 'GPS proximity signal (0 if no GPS data or far away, up to 1.0 if co-present). Weighted by gps_confidence from operator_tracker_map.';


--
-- Name: COLUMN speaker_candidates.s_cofile; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.s_cofile IS 'Binary-like: person already identified in same file. 1.0 if yes, 0.0 if no.';


--
-- Name: COLUMN speaker_candidates.s_transcript; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.s_transcript IS 'Name mention signal from transcript_name_mentions. 1.0 if full_name, 0.7 if unique first_name, 0.4 if last_name.';


--
-- Name: COLUMN speaker_candidates.s_opwin; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.s_opwin IS 'Operator window signal: person appears in adjacent file from same operator. 0 if no match, up to 1.0 for strong adjacent match.';


--
-- Name: COLUMN speaker_candidates.s_composite; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.s_composite IS 'Weighted composite: 0.40*s_vocal + 0.20*s_gps + 0.15*s_cofile + 0.15*s_transcript + 0.10*s_opwin. NULL if any required signal missing.';


--
-- Name: COLUMN speaker_candidates.status; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speaker_candidates.status IS 'suggested = computed and awaiting review; validated = user confirmed match; rejected = user marked as non-match.';


--
-- Name: speaker_candidates_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.speaker_candidates_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.speaker_candidates_id_seq OWNER TO editmind_user;

--
-- Name: speaker_candidates_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.speaker_candidates_id_seq OWNED BY public.speaker_candidates.id;


--
-- Name: speaker_cluster_groups; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speaker_cluster_groups (
    id integer NOT NULL,
    person_id integer,
    conflict boolean DEFAULT false,
    n_clusters integer DEFAULT 0,
    n_validated integer DEFAULT 0,
    n_pending integer DEFAULT 0,
    n_incertain integer DEFAULT 0,
    label text,
    updated_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.speaker_cluster_groups OWNER TO editmind_user;

--
-- Name: speaker_cluster_members; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speaker_cluster_members (
    speaker_id integer NOT NULL,
    cluster_id integer NOT NULL,
    similarity_to_centroid real,
    is_representative boolean DEFAULT false NOT NULL,
    assigned_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.speaker_cluster_members OWNER TO editmind_user;

--
-- Name: speaker_clusters; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speaker_clusters (
    id integer NOT NULL,
    person_id integer,
    centroid public.vector(256),
    n_speakers integer DEFAULT 0 NOT NULL,
    n_files integer DEFAULT 0 NOT NULL,
    total_speech_s real DEFAULT 0 NOT NULL,
    avg_intra_similarity real,
    status text DEFAULT 'pending'::text NOT NULL,
    merged_into_id integer,
    label text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    best_match_person_id integer,
    best_match_score real,
    group_id integer,
    first_seen_at timestamp with time zone,
    last_seen_at timestamp with time zone,
    CONSTRAINT speaker_clusters_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'validated'::text, 'rejected'::text, 'merged'::text, 'incertain'::text])))
);


ALTER TABLE public.speaker_clusters OWNER TO editmind_user;

--
-- Name: speaker_clusters_backup_20260407; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speaker_clusters_backup_20260407 (
    id integer,
    person_id integer,
    centroid public.vector(256),
    n_speakers integer,
    n_files integer,
    total_speech_s real,
    avg_intra_similarity real,
    status text,
    merged_into_id integer,
    label text,
    created_at timestamp with time zone,
    updated_at timestamp with time zone,
    best_match_person_id integer,
    best_match_score real
);


ALTER TABLE public.speaker_clusters_backup_20260407 OWNER TO editmind_user;

--
-- Name: speaker_clusters_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.speaker_clusters_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.speaker_clusters_id_seq OWNER TO editmind_user;

--
-- Name: speaker_clusters_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.speaker_clusters_id_seq OWNED BY public.speaker_clusters.id;


--
-- Name: speaker_segments; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speaker_segments (
    id integer NOT NULL,
    file_id integer NOT NULL,
    speaker_id integer NOT NULL,
    speaker_label text NOT NULL,
    start_s real NOT NULL,
    end_s real NOT NULL,
    duration_s real GENERATED ALWAYS AS ((end_s - start_s)) STORED,
    is_solo boolean NOT NULL,
    n_concurrent_voices integer DEFAULT 0 NOT NULL,
    concurrent_labels_json jsonb,
    overlap_seconds real DEFAULT 0 NOT NULL,
    purity_pct real,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE public.speaker_segments OWNER TO editmind_user;

--
-- Name: speaker_segments_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.speaker_segments_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.speaker_segments_id_seq OWNER TO editmind_user;

--
-- Name: speaker_segments_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.speaker_segments_id_seq OWNED BY public.speaker_segments.id;


--
-- Name: speakers; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speakers (
    id integer NOT NULL,
    file_id integer,
    speaker_label text NOT NULL,
    person_id integer,
    confidence real,
    identification_method text DEFAULT 'unknown'::text,
    notes text,
    acoustic_embedding public.vector(256),
    embedding_model text DEFAULT 'wespeaker-voxceleb-resnet34-LM'::text,
    total_speech_s real,
    updated_at timestamp with time zone DEFAULT now(),
    human_confirmed_at timestamp with time zone,
    is_noise boolean DEFAULT false,
    total_solo_s real,
    total_overlap_s real,
    purity_pct real,
    n_segments integer,
    max_concurrent_voices integer,
    segments_computed_at timestamp with time zone,
    CONSTRAINT speakers_confidence_check CHECK (((confidence >= (0)::double precision) AND (confidence <= (1)::double precision)))
);


ALTER TABLE public.speakers OWNER TO editmind_user;

--
-- Name: TABLE speakers; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.speakers IS 'Speakers par fichier — mapping label Gladia → personne identifiée';


--
-- Name: COLUMN speakers.identification_method; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.speakers.identification_method IS 'Méthode: acoustic, llm_inference, manual, unknown';


--
-- Name: speakers_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.speakers_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.speakers_id_seq OWNER TO editmind_user;

--
-- Name: speakers_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.speakers_id_seq OWNED BY public.speakers.id;


--
-- Name: speakers_to_embed; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.speakers_to_embed (
    id integer NOT NULL,
    file_id integer NOT NULL,
    speaker_label text NOT NULL,
    speaker_index integer,
    start_s real NOT NULL,
    end_s real NOT NULL,
    person_id integer NOT NULL,
    quality_score real DEFAULT 1.0 NOT NULL,
    notes text,
    status text DEFAULT 'pending'::text NOT NULL,
    error_message text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    processed_at timestamp with time zone,
    CONSTRAINT speakers_to_embed_status_check CHECK ((status = ANY (ARRAY['pending'::text, 'processing'::text, 'done'::text, 'error'::text])))
);


ALTER TABLE public.speakers_to_embed OWNER TO editmind_user;

--
-- Name: TABLE speakers_to_embed; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.speakers_to_embed IS 'Queue de validation humaine en attente d extraction PyAnnote.
 Alimentée par l interface NAS (validation humaine).
 Consommée par poll_and_embed.py sur le Mac.';


--
-- Name: speakers_to_embed_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.speakers_to_embed_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.speakers_to_embed_id_seq OWNER TO editmind_user;

--
-- Name: speakers_to_embed_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.speakers_to_embed_id_seq OWNED BY public.speakers_to_embed.id;


--
-- Name: team_members; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.team_members (
    team_id integer NOT NULL,
    person_id integer NOT NULL
);


ALTER TABLE public.team_members OWNER TO editmind_user;

--
-- Name: teams; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.teams (
    id integer NOT NULL,
    code text NOT NULL,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE public.teams OWNER TO editmind_user;

--
-- Name: teams_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.teams_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.teams_id_seq OWNER TO editmind_user;

--
-- Name: teams_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.teams_id_seq OWNED BY public.teams.id;


--
-- Name: themes; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.themes (
    id integer NOT NULL,
    label text NOT NULL,
    category text
);


ALTER TABLE public.themes OWNER TO editmind_user;

--
-- Name: TABLE themes; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.themes IS 'Thématiques — tags de classification des contenus';


--
-- Name: COLUMN themes.category; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.themes.category IS 'Catégorie: narratif, technique, emotionnel, lieu, action';


--
-- Name: themes_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.themes_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.themes_id_seq OWNER TO editmind_user;

--
-- Name: themes_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.themes_id_seq OWNED BY public.themes.id;


--
-- Name: tracker_switches; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.tracker_switches (
    id integer NOT NULL,
    person_id integer,
    bib_number integer NOT NULL,
    from_tracker_key text,
    to_spare_key text NOT NULL,
    switched_at timestamp with time zone NOT NULL,
    reason text
);


ALTER TABLE public.tracker_switches OWNER TO editmind_user;

--
-- Name: tracker_switches_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.tracker_switches_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.tracker_switches_id_seq OWNER TO editmind_user;

--
-- Name: tracker_switches_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.tracker_switches_id_seq OWNED BY public.tracker_switches.id;


--
-- Name: transcript_name_mentions; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.transcript_name_mentions (
    id integer NOT NULL,
    file_id integer NOT NULL,
    person_id integer NOT NULL,
    mention_type text NOT NULL,
    mention_count integer DEFAULT 1,
    spoken_by_speaker_label integer,
    context_snippet text,
    confidence real DEFAULT 0.5,
    created_at timestamp with time zone DEFAULT now(),
    CONSTRAINT transcript_name_mentions_confidence_check CHECK (((confidence >= (0)::double precision) AND (confidence <= (1.0)::double precision))),
    CONSTRAINT transcript_name_mentions_mention_count_check CHECK ((mention_count > 0)),
    CONSTRAINT transcript_name_mentions_mention_type_check CHECK ((mention_type = ANY (ARRAY['full_name'::text, 'first_name'::text, 'last_name'::text])))
);


ALTER TABLE public.transcript_name_mentions OWNER TO editmind_user;

--
-- Name: TABLE transcript_name_mentions; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.transcript_name_mentions IS 'Name mentions extracted from Gladia transcriptions. Used to score speaker-person associations via transcript signal.';


--
-- Name: COLUMN transcript_name_mentions.mention_type; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.transcript_name_mentions.mention_type IS 'full_name (confidence 1.0), first_name (0.7 if unique), last_name (0.4).';


--
-- Name: COLUMN transcript_name_mentions.spoken_by_speaker_label; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.transcript_name_mentions.spoken_by_speaker_label IS 'Gladia speaker label (int, 0-indexed) if mention can be attributed to a specific speaker; NULL if unknown or mentioned by multiple speakers.';


--
-- Name: COLUMN transcript_name_mentions.confidence; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.transcript_name_mentions.confidence IS 'Signal confidence: 1.0=full name, 0.7=unique first name, 0.4=last name only. May be overridden if mention_count>1.';


--
-- Name: transcript_name_mentions_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.transcript_name_mentions_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.transcript_name_mentions_id_seq OWNER TO editmind_user;

--
-- Name: transcript_name_mentions_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.transcript_name_mentions_id_seq OWNED BY public.transcript_name_mentions.id;


--
-- Name: trophy_points; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.trophy_points (
    id integer NOT NULL,
    stage character varying(4) NOT NULL,
    type character varying(20) NOT NULL,
    name character varying(200),
    lat double precision,
    lon double precision,
    difficulty character varying(10),
    points_value integer,
    description text,
    gpx_url text,
    open_time character varying(20),
    close_time character varying(20),
    sort_order integer DEFAULT 0,
    track_geojson text
);


ALTER TABLE public.trophy_points OWNER TO editmind_user;

--
-- Name: trophy_points_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.trophy_points_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.trophy_points_id_seq OWNER TO editmind_user;

--
-- Name: trophy_points_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.trophy_points_id_seq OWNED BY public.trophy_points.id;


--
-- Name: utterances; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.utterances (
    id integer NOT NULL,
    file_id integer,
    speaker_id integer,
    start_ms integer NOT NULL,
    end_ms integer NOT NULL,
    text text NOT NULL,
    confidence real,
    language text,
    emotion text,
    emotion_score real,
    text_embedding public.vector(768)
);


ALTER TABLE public.utterances OWNER TO editmind_user;

--
-- Name: TABLE utterances; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.utterances IS 'Utterances — segments de transcription Gladia avec embeddings';


--
-- Name: COLUMN utterances.text_embedding; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.utterances.text_embedding IS 'Embedding vectoriel 768d pour recherche sémantique';


--
-- Name: utterances_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.utterances_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.utterances_id_seq OWNER TO editmind_user;

--
-- Name: utterances_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.utterances_id_seq OWNED BY public.utterances.id;


--
-- Name: v_gps_tracker_full; Type: VIEW; Schema: public; Owner: editmind_user
--

CREATE VIEW public.v_gps_tracker_full AS
 SELECT t.id,
    t.display_name,
    t.dossard,
    t.vehicle_code,
    t.person_id,
    t.notes AS tracker_notes,
        CASE
            WHEN ((t.person_id IS NOT NULL) AND (p.role = 'participant'::text)) THEN 'participant'::text
            WHEN ((t.person_id IS NOT NULL) AND (p.role = 'staff'::text)) THEN 'staff'::text
            ELSE 'staff'::text
        END AS type,
        CASE
            WHEN (t.person_id IS NOT NULL) THEN lower(p.race_category)
            WHEN (v.vehicle_type IS NOT NULL) THEN v.vehicle_type
            ELSE 'inconnu'::text
        END AS subcategory,
    p.name AS person_name,
    p.role AS person_role,
    p.dossard AS person_dossard,
    v.friendly_name AS vehicle_name,
    v.vehicle_type,
    v.usual_person_ids
   FROM ((public.gps_trackers t
     LEFT JOIN public.persons p ON ((t.person_id = p.id)))
     LEFT JOIN public.gps_vehicle_info v ON ((t.vehicle_code = v.vehicle_code)));


ALTER VIEW public.v_gps_tracker_full OWNER TO editmind_user;

--
-- Name: v_race_standings; Type: VIEW; Schema: public; Owner: editmind_user
--

CREATE VIEW public.v_race_standings AS
 WITH daily AS (
         SELECT rr.bib_number,
            p.name,
            p.race_category,
            rr.stage_code,
            rr.stage_order,
            rr."position" AS stage_rank,
            rr.stage_score AS daily_points,
            sum(rr."position") OVER (PARTITION BY rr.bib_number ORDER BY rr.stage_order) AS general_points_cumul
           FROM (public.race_results rr
             JOIN public.persons p ON ((rr.person_id = p.id)))
          WHERE (((rr.stage_order >= 1) AND (rr.stage_order <= 7)) AND (rr."position" IS NOT NULL) AND (rr.stage_score IS NOT NULL))
        )
 SELECT bib_number,
    name,
    race_category,
    stage_code,
    stage_order,
    stage_rank,
    daily_points,
    general_points_cumul,
    rank() OVER (PARTITION BY stage_code ORDER BY general_points_cumul) AS general_rank
   FROM daily;


ALTER VIEW public.v_race_standings OWNER TO editmind_user;

--
-- Name: video_frames; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.video_frames (
    id integer NOT NULL,
    file_id integer,
    timestamp_ms integer NOT NULL,
    frame_path text,
    description text,
    detected_objects jsonb,
    ocr_texts jsonb,
    detected_faces jsonb,
    analysis_confidence real,
    visual_embedding public.vector(768),
    analyzed_at timestamp with time zone,
    model_used text
);


ALTER TABLE public.video_frames OWNER TO editmind_user;

--
-- Name: TABLE video_frames; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.video_frames IS 'Frames vidéo analysées — captures analysées par vision IA (Phase 3)';


--
-- Name: video_frames_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.video_frames_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.video_frames_id_seq OWNER TO editmind_user;

--
-- Name: video_frames_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.video_frames_id_seq OWNED BY public.video_frames.id;


--
-- Name: voice_references; Type: TABLE; Schema: public; Owner: editmind_user
--

CREATE TABLE public.voice_references (
    id integer NOT NULL,
    person_id integer NOT NULL,
    file_id integer NOT NULL,
    speaker_label text NOT NULL,
    speaker_index integer,
    start_s real NOT NULL,
    end_s real NOT NULL,
    duration_s real GENERATED ALWAYS AS ((end_s - start_s)) STORED,
    embedding public.vector(256) NOT NULL,
    embedding_model text DEFAULT 'wespeaker-voxceleb-resnet34-LM'::text NOT NULL,
    quality_score real DEFAULT 1.0 NOT NULL,
    validated_by text DEFAULT 'human'::text NOT NULL,
    notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT voice_references_quality_score_check CHECK (((quality_score >= (0.0)::double precision) AND (quality_score <= (1.0)::double precision)))
);


ALTER TABLE public.voice_references OWNER TO editmind_user;

--
-- Name: TABLE voice_references; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON TABLE public.voice_references IS 'Segments de parole validés manuellement.
 Un seul humain décide qui parle dans chaque segment.
 Source de vérité absolue pour le matching cross-fichiers.
 Ne jamais alimenter automatiquement.';


--
-- Name: COLUMN voice_references.speaker_index; Type: COMMENT; Schema: public; Owner: editmind_user
--

COMMENT ON COLUMN public.voice_references.speaker_index IS 'Index 0-based dans result.speaker_embeddings de PyAnnote 4.x.
 Nécessaire car speaker_embeddings est un numpy array (N, 256)
 et non un dict. Croiser avec itertracks() pour la correspondance.';


--
-- Name: voice_references_id_seq; Type: SEQUENCE; Schema: public; Owner: editmind_user
--

CREATE SEQUENCE public.voice_references_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE public.voice_references_id_seq OWNER TO editmind_user;

--
-- Name: voice_references_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: editmind_user
--

ALTER SEQUENCE public.voice_references_id_seq OWNED BY public.voice_references.id;


--
-- Name: comparison_flag; Type: TABLE; Schema: transcription; Owner: editmind_user
--

CREATE TABLE transcription.comparison_flag (
    id integer NOT NULL,
    file_id integer NOT NULL,
    flag_type text NOT NULL,
    severity text DEFAULT 'medium'::text NOT NULL,
    details_json jsonb,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    resolved_at timestamp with time zone,
    resolution text,
    resolution_notes text,
    CONSTRAINT transcription_flags_flag_type_check CHECK ((flag_type = ANY (ARRAY['whisper_rescue'::text, 'gladia_only'::text, 'lang_mismatch_whisper_non_fr'::text, 'major_divergence'::text, 'both_minimal'::text, 'whisper_hallucination'::text]))),
    CONSTRAINT transcription_flags_resolution_check CHECK (((resolution IS NULL) OR (resolution = ANY (ARRAY['kept_whisper'::text, 'kept_gladia'::text, 'merged'::text, 'audio_unusable'::text, 're_transcribe'::text, 'other'::text])))),
    CONSTRAINT transcription_flags_severity_check CHECK ((severity = ANY (ARRAY['low'::text, 'medium'::text, 'high'::text])))
);


ALTER TABLE transcription.comparison_flag OWNER TO editmind_user;

--
-- Name: TABLE comparison_flag; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON TABLE transcription.comparison_flag IS 'Flags auto-générés lors de la comparaison Gladia ↔ Whisper (whisper_rescue, major_divergence, whisper_hallucination…). Résolution différée : remplis quand l''utilisateur tranche dans l''UI narrative (pas encore implémenté). Déplacé depuis narrative.transcription_flags le 2026-04-24 (mig 025).';


--
-- Name: comparison_flag_id_seq; Type: SEQUENCE; Schema: transcription; Owner: editmind_user
--

CREATE SEQUENCE transcription.comparison_flag_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE transcription.comparison_flag_id_seq OWNER TO editmind_user;

--
-- Name: comparison_flag_id_seq; Type: SEQUENCE OWNED BY; Schema: transcription; Owner: editmind_user
--

ALTER SEQUENCE transcription.comparison_flag_id_seq OWNED BY transcription.comparison_flag.id;


--
-- Name: consolidated_segment; Type: TABLE; Schema: transcription; Owner: editmind_user
--

CREATE TABLE transcription.consolidated_segment (
    id bigint NOT NULL,
    file_id integer NOT NULL,
    speaker_id integer,
    start_s real NOT NULL,
    end_s real NOT NULL,
    text text,
    language text,
    text_source text NOT NULL,
    gladia_text_raw text,
    whisper_text_raw text,
    sentiment text,
    emotion text,
    is_pepite boolean DEFAULT false NOT NULL,
    tags text[],
    person_mentions text[],
    embedding public.vector(1024),
    merge_confidence real,
    decision_reason text,
    decision_metadata jsonb,
    needs_review boolean DEFAULT false NOT NULL,
    human_validated_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now(),
    narrative_rating smallint,
    CONSTRAINT consolidated_segment_narrative_rating_check CHECK (((narrative_rating IS NULL) OR ((narrative_rating >= 0) AND (narrative_rating <= 5)))),
    CONSTRAINT consolidated_segment_text_source_check CHECK ((text_source = ANY (ARRAY['gladia'::text, 'whisper'::text, 'ai_merge'::text, 'gladia_only_source'::text, 'whisper_only_source'::text, 'both_empty'::text, 'manual_override'::text])))
);


ALTER TABLE transcription.consolidated_segment OWNER TO editmind_user;

--
-- Name: TABLE consolidated_segment; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON TABLE transcription.consolidated_segment IS 'Phase 2 chantier consolidation 2026-04-26 — Table cible. Texte consolidé Gladia↔Whisper + sentiment Gladia direct + tags/personnes/embedding LLM. Une ligne par segment Pyannote (ou TC Whisper si pas Pyannote).';


--
-- Name: COLUMN consolidated_segment.text_source; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.text_source IS 'Source du texte final. Cascade : both_empty < gladia_only_source/whisper_only_source < gladia/whisper (similarity > 0.85) < ai_merge (LLM arbitre).';


--
-- Name: COLUMN consolidated_segment.sentiment; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.sentiment IS 'Direct Gladia sentiment_analysis. Validation Rémi 2026-04-26 : signal directionnel ~70-80% fiable. Vocabulaire métier moto peut tromper. À utiliser comme filtre, pas comme vérité absolue.';


--
-- Name: COLUMN consolidated_segment.emotion; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.emotion IS 'Direct Gladia. ~25 valeurs (anger, triumph, fear, relief, contentment, disappointment, ...). Précision plus faible que sentiment.';


--
-- Name: COLUMN consolidated_segment.is_pepite; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.is_pepite IS 'TRUE = citation marquante (biographique, manifeste, humour fort). LLM Phase 3, RARE (<5%).';


--
-- Name: COLUMN consolidated_segment.tags; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.tags IS 'LLM Phase 3 — vocabulaire fermé : galère, entraide, peur, joie, départ, accident, mécanique, route, repos, fatigue, paysage, équipe, technique, blessure, abandon.';


--
-- Name: COLUMN consolidated_segment.embedding; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.embedding IS 'sentence-transformers multilingual-e5-large (1024D, normalisé). Phase 4 chantier consolidation. Recherche sémantique via cosine similarity.';


--
-- Name: COLUMN consolidated_segment.needs_review; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.needs_review IS 'TRUE si LLM low-confidence (<0.6) ou cas limite. Permet double-passe Sonnet ou validation manuelle.';


--
-- Name: COLUMN consolidated_segment.narrative_rating; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.consolidated_segment.narrative_rating IS 'Échelle 0-5 stricte (Rémi 2026-04-27). 0=ordinaire (95%), 1=intéressant (3%), 2=très intéressant (1.5%), 3=exceptionnel (0.4%), 4=très exceptionnel (0.08%), 5=pépite absolue (0.02%). À utiliser comme filtre principal pour la détection narrative. is_pepite kept legacy = (narrative_rating >= 3).';


--
-- Name: consolidated_segment_id_seq; Type: SEQUENCE; Schema: transcription; Owner: editmind_user
--

CREATE SEQUENCE transcription.consolidated_segment_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE transcription.consolidated_segment_id_seq OWNER TO editmind_user;

--
-- Name: consolidated_segment_id_seq; Type: SEQUENCE OWNED BY; Schema: transcription; Owner: editmind_user
--

ALTER SEQUENCE transcription.consolidated_segment_id_seq OWNED BY transcription.consolidated_segment.id;


--
-- Name: gladia_segment; Type: TABLE; Schema: transcription; Owner: editmind_user
--

CREATE TABLE transcription.gladia_segment (
    id bigint NOT NULL,
    file_id integer NOT NULL,
    segment_idx integer NOT NULL,
    start_s real NOT NULL,
    end_s real NOT NULL,
    text text,
    language text,
    speaker integer,
    channel integer,
    sentiment text,
    emotion text,
    confidence real,
    words jsonb,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE transcription.gladia_segment OWNER TO editmind_user;

--
-- Name: TABLE gladia_segment; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON TABLE transcription.gladia_segment IS 'Phase 1 chantier consolidation 2026-04-26 — Ingestion JSONs Gladia (utterances + sentiment + emotion). Source de vérité = /lrt/TRANSCRIPT/**.json. Re-ingestion idempotente via UNIQUE(file_id, segment_idx).';


--
-- Name: COLUMN gladia_segment.speaker; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.gladia_segment.speaker IS 'Gladia diarisation — UTILISER UNIQUEMENT POUR AUDIT. Mauvaise qualité. Source vraie = public.speakers (Pyannote).';


--
-- Name: COLUMN gladia_segment.sentiment; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.gladia_segment.sentiment IS 'positive | neutral | negative (Gladia sentiment_analysis fusionné par overlap TC sur l''utterance)';


--
-- Name: COLUMN gladia_segment.emotion; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.gladia_segment.emotion IS 'Libre Gladia — frustration, relief, joy, anger, neutral, ... (~20+ valeurs observées)';


--
-- Name: gladia_segment_id_seq; Type: SEQUENCE; Schema: transcription; Owner: editmind_user
--

CREATE SEQUENCE transcription.gladia_segment_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE transcription.gladia_segment_id_seq OWNER TO editmind_user;

--
-- Name: gladia_segment_id_seq; Type: SEQUENCE OWNED BY; Schema: transcription; Owner: editmind_user
--

ALTER SEQUENCE transcription.gladia_segment_id_seq OWNED BY transcription.gladia_segment.id;


--
-- Name: gladia_summary; Type: TABLE; Schema: transcription; Owner: editmind_user
--

CREATE TABLE transcription.gladia_summary (
    file_id integer NOT NULL,
    summary_text text,
    summary_language text,
    is_valid boolean DEFAULT true NOT NULL,
    exec_time real,
    created_at timestamp with time zone DEFAULT now()
);


ALTER TABLE transcription.gladia_summary OWNER TO editmind_user;

--
-- Name: TABLE gladia_summary; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON TABLE transcription.gladia_summary IS 'Phase 1 chantier consolidation 2026-04-26 — Résumé Gladia par fichier. Mine d''or pour briefing rapide orchestrator narratif.';


--
-- Name: COLUMN gladia_summary.is_valid; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON COLUMN transcription.gladia_summary.is_valid IS 'FALSE si Gladia a renvoyé un résumé vide ou un bug (ex: "A summary should be created in English"). Filtrer dessus dans les requêtes.';


--
-- Name: whisper_segment; Type: TABLE; Schema: transcription; Owner: editmind_user
--

CREATE TABLE transcription.whisper_segment (
    id integer NOT NULL,
    file_id integer NOT NULL,
    segment_idx integer NOT NULL,
    start_ms integer NOT NULL,
    end_ms integer NOT NULL,
    text text NOT NULL,
    language text,
    no_speech_prob real,
    avg_logprob real,
    compression_ratio real,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


ALTER TABLE transcription.whisper_segment OWNER TO editmind_user;

--
-- Name: TABLE whisper_segment; Type: COMMENT; Schema: transcription; Owner: editmind_user
--

COMMENT ON TABLE transcription.whisper_segment IS 'Transcription Whisper (mlx-whisper large-v3-turbo) segmentée — 1 ligne = 1 segment. Source brute : /lrt/TRANSCRIPT_WHISPER/**/*.json (6372 fichiers). Config B : sans prompt + auto-detect langue + hallucination_silence_threshold 2.0. Déplacé depuis narrative.utterances_whisper le 2026-04-24 (mig 025).';


--
-- Name: whisper_segment_id_seq; Type: SEQUENCE; Schema: transcription; Owner: editmind_user
--

CREATE SEQUENCE transcription.whisper_segment_id_seq
    AS integer
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


ALTER SEQUENCE transcription.whisper_segment_id_seq OWNER TO editmind_user;

--
-- Name: whisper_segment_id_seq; Type: SEQUENCE OWNED BY; Schema: transcription; Owner: editmind_user
--

ALTER SEQUENCE transcription.whisper_segment_id_seq OWNED BY transcription.whisper_segment.id;


--
-- Name: act id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.act ALTER COLUMN id SET DEFAULT nextval('narrative.act_id_seq'::regclass);


--
-- Name: cached_clip id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.cached_clip ALTER COLUMN id SET DEFAULT nextval('narrative.cached_clip_id_seq'::regclass);


--
-- Name: clip_link id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.clip_link ALTER COLUMN id SET DEFAULT nextval('narrative.clip_link_id_seq'::regclass);


--
-- Name: narrative_arc id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.narrative_arc ALTER COLUMN id SET DEFAULT nextval('narrative.narrative_arc_id_seq'::regclass);


--
-- Name: narrative_link id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.narrative_link ALTER COLUMN id SET DEFAULT nextval('narrative.narrative_link_id_seq'::regclass);


--
-- Name: sequence id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.sequence ALTER COLUMN id SET DEFAULT nextval('narrative.sequence_id_seq'::regclass);


--
-- Name: theme id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.theme ALTER COLUMN id SET DEFAULT nextval('narrative.theme_id_seq'::regclass);


--
-- Name: verification_report id; Type: DEFAULT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.verification_report ALTER COLUMN id SET DEFAULT nextval('narrative.verification_report_id_seq'::regclass);


--
-- Name: audio_segments id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.audio_segments ALTER COLUMN id SET DEFAULT nextval('public.audio_segments_id_seq'::regclass);


--
-- Name: camera_tc_offsets id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.camera_tc_offsets ALTER COLUMN id SET DEFAULT nextval('public.camera_tc_offsets_id_seq'::regclass);


--
-- Name: checkpoint_passages id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.checkpoint_passages ALTER COLUMN id SET DEFAULT nextval('public.checkpoint_passages_id_seq'::regclass);


--
-- Name: claims id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.claims ALTER COLUMN id SET DEFAULT nextval('public.claims_id_seq'::regclass);


--
-- Name: decisions id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.decisions ALTER COLUMN id SET DEFAULT nextval('public.decisions_id_seq'::regclass);


--
-- Name: file_tc_sources id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_tc_sources ALTER COLUMN id SET DEFAULT nextval('public.file_tc_sources_id_seq'::regclass);


--
-- Name: files id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.files ALTER COLUMN id SET DEFAULT nextval('public.files_id_seq'::regclass);


--
-- Name: gps_copresence id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_copresence ALTER COLUMN id SET DEFAULT nextval('public.gps_copresence_id_seq'::regclass);


--
-- Name: gps_points id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_points ALTER COLUMN id SET DEFAULT nextval('public.gps_points_id_seq'::regclass);


--
-- Name: gps_trackers id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_trackers ALTER COLUMN id SET DEFAULT nextval('public.gps_trackers_id_seq'::regclass);


--
-- Name: gps_tracks id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_tracks ALTER COLUMN id SET DEFAULT nextval('public.gps_tracks_id_seq'::regclass);


--
-- Name: gps_vehicle_info id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_vehicle_info ALTER COLUMN id SET DEFAULT nextval('public.gps_vehicle_info_id_seq'::regclass);


--
-- Name: jobs id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.jobs ALTER COLUMN id SET DEFAULT nextval('public.jobs_id_seq'::regclass);


--
-- Name: llm_analyses id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.llm_analyses ALTER COLUMN id SET DEFAULT nextval('public.llm_analyses_id_seq'::regclass);


--
-- Name: locations id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.locations ALTER COLUMN id SET DEFAULT nextval('public.locations_id_seq'::regclass);


--
-- Name: narrative_threads id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.narrative_threads ALTER COLUMN id SET DEFAULT nextval('public.narrative_threads_id_seq'::regclass);


--
-- Name: operator_tracker_map id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.operator_tracker_map ALTER COLUMN id SET DEFAULT nextval('public.operator_tracker_map_id_seq'::regclass);


--
-- Name: person_selfies id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.person_selfies ALTER COLUMN id SET DEFAULT nextval('public.person_selfies_id_seq'::regclass);


--
-- Name: persons id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.persons ALTER COLUMN id SET DEFAULT nextval('public.persons_id_seq'::regclass);


--
-- Name: premiere_clips id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.premiere_clips ALTER COLUMN id SET DEFAULT nextval('public.premiere_clips_id_seq'::regclass);


--
-- Name: premiere_sequences id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.premiere_sequences ALTER COLUMN id SET DEFAULT nextval('public.premiere_sequences_id_seq'::regclass);


--
-- Name: race_alerts id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_alerts ALTER COLUMN id SET DEFAULT nextval('public.race_alerts_id_seq'::regclass);


--
-- Name: race_results id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_results ALTER COLUMN id SET DEFAULT nextval('public.race_results_id_seq'::regclass);


--
-- Name: scenes id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.scenes ALTER COLUMN id SET DEFAULT nextval('public.scenes_id_seq'::regclass);


--
-- Name: sequences id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequences ALTER COLUMN id SET DEFAULT nextval('public.sequences_id_seq'::regclass);


--
-- Name: sessions id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sessions ALTER COLUMN id SET DEFAULT nextval('public.sessions_id_seq'::regclass);


--
-- Name: speaker_candidates id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_candidates ALTER COLUMN id SET DEFAULT nextval('public.speaker_candidates_id_seq'::regclass);


--
-- Name: speaker_clusters id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_clusters ALTER COLUMN id SET DEFAULT nextval('public.speaker_clusters_id_seq'::regclass);


--
-- Name: speaker_segments id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_segments ALTER COLUMN id SET DEFAULT nextval('public.speaker_segments_id_seq'::regclass);


--
-- Name: speakers id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers ALTER COLUMN id SET DEFAULT nextval('public.speakers_id_seq'::regclass);


--
-- Name: speakers_to_embed id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers_to_embed ALTER COLUMN id SET DEFAULT nextval('public.speakers_to_embed_id_seq'::regclass);


--
-- Name: teams id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.teams ALTER COLUMN id SET DEFAULT nextval('public.teams_id_seq'::regclass);


--
-- Name: themes id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.themes ALTER COLUMN id SET DEFAULT nextval('public.themes_id_seq'::regclass);


--
-- Name: tracker_switches id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.tracker_switches ALTER COLUMN id SET DEFAULT nextval('public.tracker_switches_id_seq'::regclass);


--
-- Name: transcript_name_mentions id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.transcript_name_mentions ALTER COLUMN id SET DEFAULT nextval('public.transcript_name_mentions_id_seq'::regclass);


--
-- Name: trophy_points id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.trophy_points ALTER COLUMN id SET DEFAULT nextval('public.trophy_points_id_seq'::regclass);


--
-- Name: utterances id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.utterances ALTER COLUMN id SET DEFAULT nextval('public.utterances_id_seq'::regclass);


--
-- Name: video_frames id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.video_frames ALTER COLUMN id SET DEFAULT nextval('public.video_frames_id_seq'::regclass);


--
-- Name: voice_references id; Type: DEFAULT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.voice_references ALTER COLUMN id SET DEFAULT nextval('public.voice_references_id_seq'::regclass);


--
-- Name: comparison_flag id; Type: DEFAULT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.comparison_flag ALTER COLUMN id SET DEFAULT nextval('transcription.comparison_flag_id_seq'::regclass);


--
-- Name: consolidated_segment id; Type: DEFAULT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.consolidated_segment ALTER COLUMN id SET DEFAULT nextval('transcription.consolidated_segment_id_seq'::regclass);


--
-- Name: gladia_segment id; Type: DEFAULT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.gladia_segment ALTER COLUMN id SET DEFAULT nextval('transcription.gladia_segment_id_seq'::regclass);


--
-- Name: whisper_segment id; Type: DEFAULT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.whisper_segment ALTER COLUMN id SET DEFAULT nextval('transcription.whisper_segment_id_seq'::regclass);


--
-- Data for Name: act; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: cached_clip; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: clip_link; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: narrative_arc; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: narrative_link; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: sequence; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: theme; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: verification_report; Type: TABLE DATA; Schema: narrative; Owner: editmind_user
--



--
-- Data for Name: audio_segments; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: camera_tc_offsets; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: checkpoint_passages; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: claims; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: decisions; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: file_scenes; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: file_tc_sources; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: file_themes; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: file_timing_resolved; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: files; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: gps_copresence; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: gps_points; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: gps_trackers; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: gps_tracks; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: gps_vehicle_info; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: jobs; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: llm_analyses; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: locations; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: narrative_threads; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: operator_tracker_map; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: person_selfies; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: persons; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: premiere_clips; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: premiere_sequences; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: race_alerts; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: race_results; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: scenes; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: sequence_threads; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: sequences; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: sessions; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speaker_candidates; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speaker_cluster_groups; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speaker_cluster_members; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speaker_clusters; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speaker_clusters_backup_20260407; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speaker_segments; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speakers; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: speakers_to_embed; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: team_members; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: teams; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: themes; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: tracker_switches; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: transcript_name_mentions; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: trophy_points; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: utterances; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: video_frames; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: voice_references; Type: TABLE DATA; Schema: public; Owner: editmind_user
--



--
-- Data for Name: comparison_flag; Type: TABLE DATA; Schema: transcription; Owner: editmind_user
--



--
-- Data for Name: consolidated_segment; Type: TABLE DATA; Schema: transcription; Owner: editmind_user
--



--
-- Data for Name: gladia_segment; Type: TABLE DATA; Schema: transcription; Owner: editmind_user
--



--
-- Data for Name: gladia_summary; Type: TABLE DATA; Schema: transcription; Owner: editmind_user
--



--
-- Data for Name: whisper_segment; Type: TABLE DATA; Schema: transcription; Owner: editmind_user
--



--
-- Name: act_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.act_id_seq', 3, true);


--
-- Name: cached_clip_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.cached_clip_id_seq', 2117, true);


--
-- Name: clip_link_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.clip_link_id_seq', 1, false);


--
-- Name: narrative_arc_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.narrative_arc_id_seq', 1, false);


--
-- Name: narrative_link_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.narrative_link_id_seq', 1, false);


--
-- Name: sequence_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.sequence_id_seq', 87, true);


--
-- Name: theme_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.theme_id_seq', 1, false);


--
-- Name: verification_report_id_seq; Type: SEQUENCE SET; Schema: narrative; Owner: editmind_user
--

SELECT pg_catalog.setval('narrative.verification_report_id_seq', 1, false);


--
-- Name: audio_segments_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.audio_segments_id_seq', 1, false);


--
-- Name: camera_tc_offsets_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.camera_tc_offsets_id_seq', 71, true);


--
-- Name: checkpoint_passages_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.checkpoint_passages_id_seq', 10908, true);


--
-- Name: claims_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.claims_id_seq', 217948, true);


--
-- Name: decisions_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.decisions_id_seq', 1, false);


--
-- Name: file_tc_sources_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.file_tc_sources_id_seq', 16418, true);


--
-- Name: files_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.files_id_seq', 6572, true);


--
-- Name: gps_copresence_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.gps_copresence_id_seq', 32133, true);


--
-- Name: gps_points_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.gps_points_id_seq', 1838972, true);


--
-- Name: gps_trackers_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.gps_trackers_id_seq', 102, true);


--
-- Name: gps_tracks_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.gps_tracks_id_seq', 1020, true);


--
-- Name: gps_vehicle_info_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.gps_vehicle_info_id_seq', 35, true);


--
-- Name: jobs_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.jobs_id_seq', 12942, true);


--
-- Name: llm_analyses_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.llm_analyses_id_seq', 1, false);


--
-- Name: locations_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.locations_id_seq', 1, false);


--
-- Name: narrative_threads_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.narrative_threads_id_seq', 1, false);


--
-- Name: operator_tracker_map_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.operator_tracker_map_id_seq', 12, true);


--
-- Name: person_selfies_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.person_selfies_id_seq', 40, true);


--
-- Name: persons_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.persons_id_seq', 120, true);


--
-- Name: premiere_clips_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.premiere_clips_id_seq', 5722, true);


--
-- Name: premiere_sequences_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.premiere_sequences_id_seq', 13, true);


--
-- Name: race_alerts_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.race_alerts_id_seq', 104, true);


--
-- Name: race_results_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.race_results_id_seq', 1390, true);


--
-- Name: scenes_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.scenes_id_seq', 1, false);


--
-- Name: sequences_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.sequences_id_seq', 1, false);


--
-- Name: sessions_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.sessions_id_seq', 1, false);


--
-- Name: speaker_candidates_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.speaker_candidates_id_seq', 84662, true);


--
-- Name: speaker_clusters_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.speaker_clusters_id_seq', 230784, true);


--
-- Name: speaker_segments_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.speaker_segments_id_seq', 60895, true);


--
-- Name: speakers_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.speakers_id_seq', 231088, true);


--
-- Name: speakers_to_embed_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.speakers_to_embed_id_seq', 2, true);


--
-- Name: teams_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.teams_id_seq', 13, true);


--
-- Name: themes_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.themes_id_seq', 1, false);


--
-- Name: tracker_switches_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.tracker_switches_id_seq', 4, true);


--
-- Name: transcript_name_mentions_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.transcript_name_mentions_id_seq', 1059, true);


--
-- Name: trophy_points_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.trophy_points_id_seq', 584, true);


--
-- Name: utterances_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.utterances_id_seq', 1, false);


--
-- Name: video_frames_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.video_frames_id_seq', 1, false);


--
-- Name: voice_references_id_seq; Type: SEQUENCE SET; Schema: public; Owner: editmind_user
--

SELECT pg_catalog.setval('public.voice_references_id_seq', 1, false);


--
-- Name: comparison_flag_id_seq; Type: SEQUENCE SET; Schema: transcription; Owner: editmind_user
--

SELECT pg_catalog.setval('transcription.comparison_flag_id_seq', 31076, true);


--
-- Name: consolidated_segment_id_seq; Type: SEQUENCE SET; Schema: transcription; Owner: editmind_user
--

SELECT pg_catalog.setval('transcription.consolidated_segment_id_seq', 61799, true);


--
-- Name: gladia_segment_id_seq; Type: SEQUENCE SET; Schema: transcription; Owner: editmind_user
--

SELECT pg_catalog.setval('transcription.gladia_segment_id_seq', 60888, true);


--
-- Name: whisper_segment_id_seq; Type: SEQUENCE SET; Schema: transcription; Owner: editmind_user
--

SELECT pg_catalog.setval('transcription.whisper_segment_id_seq', 60909, true);


--
-- Name: act act_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.act
    ADD CONSTRAINT act_pkey PRIMARY KEY (id);


--
-- Name: act act_position_key; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.act
    ADD CONSTRAINT act_position_key UNIQUE ("position");


--
-- Name: cached_clip cached_clip_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.cached_clip
    ADD CONSTRAINT cached_clip_pkey PRIMARY KEY (id);


--
-- Name: cached_clip cached_clip_sequence_id_editmind_clip_id_key; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.cached_clip
    ADD CONSTRAINT cached_clip_sequence_id_editmind_clip_id_key UNIQUE (sequence_id, editmind_clip_id);


--
-- Name: clip_link clip_link_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.clip_link
    ADD CONSTRAINT clip_link_pkey PRIMARY KEY (id);


--
-- Name: narrative_arc narrative_arc_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.narrative_arc
    ADD CONSTRAINT narrative_arc_pkey PRIMARY KEY (id);


--
-- Name: narrative_link narrative_link_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.narrative_link
    ADD CONSTRAINT narrative_link_pkey PRIMARY KEY (id);


--
-- Name: sequence sequence_axis_version_unique; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.sequence
    ADD CONSTRAINT sequence_axis_version_unique UNIQUE (narrative_axis, version_string);


--
-- Name: sequence sequence_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.sequence
    ADD CONSTRAINT sequence_pkey PRIMARY KEY (id);


--
-- Name: theme theme_name_key; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.theme
    ADD CONSTRAINT theme_name_key UNIQUE (name);


--
-- Name: theme theme_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.theme
    ADD CONSTRAINT theme_pkey PRIMARY KEY (id);


--
-- Name: verification_report verification_report_pkey; Type: CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.verification_report
    ADD CONSTRAINT verification_report_pkey PRIMARY KEY (id);


--
-- Name: audio_segments audio_segments_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.audio_segments
    ADD CONSTRAINT audio_segments_pkey PRIMARY KEY (id);


--
-- Name: camera_tc_offsets camera_tc_offsets_day_label_camera_operator_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.camera_tc_offsets
    ADD CONSTRAINT camera_tc_offsets_day_label_camera_operator_key UNIQUE (day_label, camera, operator);


--
-- Name: camera_tc_offsets camera_tc_offsets_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.camera_tc_offsets
    ADD CONSTRAINT camera_tc_offsets_pkey PRIMARY KEY (id);


--
-- Name: checkpoint_passages checkpoint_passages_bib_number_stage_code_checkpoint_name_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.checkpoint_passages
    ADD CONSTRAINT checkpoint_passages_bib_number_stage_code_checkpoint_name_key UNIQUE (bib_number, stage_code, checkpoint_name);


--
-- Name: checkpoint_passages checkpoint_passages_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.checkpoint_passages
    ADD CONSTRAINT checkpoint_passages_pkey PRIMARY KEY (id);


--
-- Name: claims claims_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.claims
    ADD CONSTRAINT claims_pkey PRIMARY KEY (id);


--
-- Name: decisions decisions_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.decisions
    ADD CONSTRAINT decisions_pkey PRIMARY KEY (id);


--
-- Name: file_scenes file_scenes_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_scenes
    ADD CONSTRAINT file_scenes_pkey PRIMARY KEY (file_id, scene_id);


--
-- Name: file_tc_sources file_tc_sources_file_id_source_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_tc_sources
    ADD CONSTRAINT file_tc_sources_file_id_source_key UNIQUE (file_id, source);


--
-- Name: file_tc_sources file_tc_sources_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_tc_sources
    ADD CONSTRAINT file_tc_sources_pkey PRIMARY KEY (id);


--
-- Name: file_themes file_themes_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_themes
    ADD CONSTRAINT file_themes_pkey PRIMARY KEY (file_id, theme_id);


--
-- Name: file_timing_resolved file_timing_resolved_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_timing_resolved
    ADD CONSTRAINT file_timing_resolved_pkey PRIMARY KEY (file_id);


--
-- Name: files files_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_pkey PRIMARY KEY (id);


--
-- Name: files files_rel_path_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.files
    ADD CONSTRAINT files_rel_path_key UNIQUE (rel_path);


--
-- Name: gps_copresence gps_copresence_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_copresence
    ADD CONSTRAINT gps_copresence_pkey PRIMARY KEY (id);


--
-- Name: gps_copresence gps_copresence_tracker_a_id_tracker_b_id_day_label_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_copresence
    ADD CONSTRAINT gps_copresence_tracker_a_id_tracker_b_id_day_label_key UNIQUE (tracker_a_id, tracker_b_id, day_label);


--
-- Name: gps_points gps_points_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_points
    ADD CONSTRAINT gps_points_pkey PRIMARY KEY (id);


--
-- Name: gps_trackers gps_trackers_filename_key_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_trackers
    ADD CONSTRAINT gps_trackers_filename_key_key UNIQUE (filename_key);


--
-- Name: gps_trackers gps_trackers_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_trackers
    ADD CONSTRAINT gps_trackers_pkey PRIMARY KEY (id);


--
-- Name: gps_tracks gps_tracks_gpx_path_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_tracks
    ADD CONSTRAINT gps_tracks_gpx_path_key UNIQUE (gpx_path);


--
-- Name: gps_tracks gps_tracks_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_tracks
    ADD CONSTRAINT gps_tracks_pkey PRIMARY KEY (id);


--
-- Name: gps_vehicle_info gps_vehicle_info_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_vehicle_info
    ADD CONSTRAINT gps_vehicle_info_pkey PRIMARY KEY (id);


--
-- Name: gps_vehicle_info gps_vehicle_info_vehicle_code_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_vehicle_info
    ADD CONSTRAINT gps_vehicle_info_vehicle_code_key UNIQUE (vehicle_code);


--
-- Name: jobs jobs_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT jobs_pkey PRIMARY KEY (id);


--
-- Name: llm_analyses llm_analyses_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.llm_analyses
    ADD CONSTRAINT llm_analyses_pkey PRIMARY KEY (id);


--
-- Name: locations locations_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.locations
    ADD CONSTRAINT locations_pkey PRIMARY KEY (id);


--
-- Name: narrative_threads narrative_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.narrative_threads
    ADD CONSTRAINT narrative_threads_pkey PRIMARY KEY (id);


--
-- Name: operator_tracker_map operator_tracker_map_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.operator_tracker_map
    ADD CONSTRAINT operator_tracker_map_pkey PRIMARY KEY (id);


--
-- Name: operator_tracker_map operator_tracker_unique; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.operator_tracker_map
    ADD CONSTRAINT operator_tracker_unique UNIQUE (operator, day_label);


--
-- Name: person_selfies person_selfies_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.person_selfies
    ADD CONSTRAINT person_selfies_pkey PRIMARY KEY (id);


--
-- Name: persons persons_bib_number_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.persons
    ADD CONSTRAINT persons_bib_number_key UNIQUE (bib_number);


--
-- Name: persons persons_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.persons
    ADD CONSTRAINT persons_pkey PRIMARY KEY (id);


--
-- Name: premiere_clips premiere_clips_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.premiere_clips
    ADD CONSTRAINT premiere_clips_pkey PRIMARY KEY (id);


--
-- Name: premiere_sequences premiere_sequences_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.premiere_sequences
    ADD CONSTRAINT premiere_sequences_pkey PRIMARY KEY (id);


--
-- Name: race_alerts race_alerts_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_alerts
    ADD CONSTRAINT race_alerts_pkey PRIMARY KEY (id);


--
-- Name: race_results race_results_bib_number_stage_code_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_results
    ADD CONSTRAINT race_results_bib_number_stage_code_key UNIQUE (bib_number, stage_code);


--
-- Name: race_results race_results_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_results
    ADD CONSTRAINT race_results_pkey PRIMARY KEY (id);


--
-- Name: scenes scenes_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.scenes
    ADD CONSTRAINT scenes_pkey PRIMARY KEY (id);


--
-- Name: sequence_threads sequence_threads_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequence_threads
    ADD CONSTRAINT sequence_threads_pkey PRIMARY KEY (sequence_id, narrative_thread_id);


--
-- Name: sequences sequences_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequences
    ADD CONSTRAINT sequences_pkey PRIMARY KEY (id);


--
-- Name: sessions sessions_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sessions
    ADD CONSTRAINT sessions_pkey PRIMARY KEY (id);


--
-- Name: speaker_candidates speaker_candidates_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_candidates
    ADD CONSTRAINT speaker_candidates_pkey PRIMARY KEY (id);


--
-- Name: speaker_candidates speaker_candidates_unique; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_candidates
    ADD CONSTRAINT speaker_candidates_unique UNIQUE (speaker_id, person_id);


--
-- Name: speaker_cluster_groups speaker_cluster_groups_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_cluster_groups
    ADD CONSTRAINT speaker_cluster_groups_pkey PRIMARY KEY (id);


--
-- Name: speaker_cluster_members speaker_cluster_members_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_cluster_members
    ADD CONSTRAINT speaker_cluster_members_pkey PRIMARY KEY (speaker_id);


--
-- Name: speaker_clusters speaker_clusters_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_clusters
    ADD CONSTRAINT speaker_clusters_pkey PRIMARY KEY (id);


--
-- Name: speaker_segments speaker_segments_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_segments
    ADD CONSTRAINT speaker_segments_pkey PRIMARY KEY (id);


--
-- Name: speakers speakers_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers
    ADD CONSTRAINT speakers_pkey PRIMARY KEY (id);


--
-- Name: speakers_to_embed speakers_to_embed_file_id_speaker_label_start_s_end_s_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers_to_embed
    ADD CONSTRAINT speakers_to_embed_file_id_speaker_label_start_s_end_s_key UNIQUE (file_id, speaker_label, start_s, end_s);


--
-- Name: speakers_to_embed speakers_to_embed_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers_to_embed
    ADD CONSTRAINT speakers_to_embed_pkey PRIMARY KEY (id);


--
-- Name: team_members team_members_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.team_members
    ADD CONSTRAINT team_members_pkey PRIMARY KEY (team_id, person_id);


--
-- Name: teams teams_code_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.teams
    ADD CONSTRAINT teams_code_key UNIQUE (code);


--
-- Name: teams teams_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.teams
    ADD CONSTRAINT teams_pkey PRIMARY KEY (id);


--
-- Name: themes themes_label_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.themes
    ADD CONSTRAINT themes_label_key UNIQUE (label);


--
-- Name: themes themes_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.themes
    ADD CONSTRAINT themes_pkey PRIMARY KEY (id);


--
-- Name: tracker_switches tracker_switches_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.tracker_switches
    ADD CONSTRAINT tracker_switches_pkey PRIMARY KEY (id);


--
-- Name: transcript_name_mentions transcript_name_mentions_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.transcript_name_mentions
    ADD CONSTRAINT transcript_name_mentions_pkey PRIMARY KEY (id);


--
-- Name: transcript_name_mentions transcript_nm_unique; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.transcript_name_mentions
    ADD CONSTRAINT transcript_nm_unique UNIQUE (file_id, person_id, mention_type);


--
-- Name: trophy_points trophy_points_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.trophy_points
    ADD CONSTRAINT trophy_points_pkey PRIMARY KEY (id);


--
-- Name: speakers uq_speakers_file_label; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers
    ADD CONSTRAINT uq_speakers_file_label UNIQUE (file_id, speaker_label);


--
-- Name: utterances utterances_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.utterances
    ADD CONSTRAINT utterances_pkey PRIMARY KEY (id);


--
-- Name: video_frames video_frames_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.video_frames
    ADD CONSTRAINT video_frames_pkey PRIMARY KEY (id);


--
-- Name: voice_references voice_references_file_id_speaker_label_start_s_end_s_key; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.voice_references
    ADD CONSTRAINT voice_references_file_id_speaker_label_start_s_end_s_key UNIQUE (file_id, speaker_label, start_s, end_s);


--
-- Name: voice_references voice_references_pkey; Type: CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.voice_references
    ADD CONSTRAINT voice_references_pkey PRIMARY KEY (id);


--
-- Name: consolidated_segment consolidated_segment_pkey; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.consolidated_segment
    ADD CONSTRAINT consolidated_segment_pkey PRIMARY KEY (id);


--
-- Name: gladia_segment gladia_segment_file_id_segment_idx_key; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.gladia_segment
    ADD CONSTRAINT gladia_segment_file_id_segment_idx_key UNIQUE (file_id, segment_idx);


--
-- Name: gladia_segment gladia_segment_pkey; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.gladia_segment
    ADD CONSTRAINT gladia_segment_pkey PRIMARY KEY (id);


--
-- Name: gladia_summary gladia_summary_pkey; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.gladia_summary
    ADD CONSTRAINT gladia_summary_pkey PRIMARY KEY (file_id);


--
-- Name: comparison_flag transcription_flags_file_id_flag_type_key; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.comparison_flag
    ADD CONSTRAINT transcription_flags_file_id_flag_type_key UNIQUE (file_id, flag_type);


--
-- Name: comparison_flag transcription_flags_pkey; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.comparison_flag
    ADD CONSTRAINT transcription_flags_pkey PRIMARY KEY (id);


--
-- Name: whisper_segment utterances_whisper_file_id_segment_idx_key; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.whisper_segment
    ADD CONSTRAINT utterances_whisper_file_id_segment_idx_key UNIQUE (file_id, segment_idx);


--
-- Name: whisper_segment utterances_whisper_pkey; Type: CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.whisper_segment
    ADD CONSTRAINT utterances_whisper_pkey PRIMARY KEY (id);


--
-- Name: idx_arc_person; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_arc_person ON narrative.narrative_arc USING btree (person_id) WHERE (person_id IS NOT NULL);


--
-- Name: idx_arc_type; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_arc_type ON narrative.narrative_arc USING btree (arc_type);


--
-- Name: idx_cached_clip_file; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_cached_clip_file ON narrative.cached_clip USING btree (source_file_id) WHERE (source_file_id IS NOT NULL);


--
-- Name: idx_cached_clip_media_type; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_cached_clip_media_type ON narrative.cached_clip USING btree (media_type);


--
-- Name: idx_cached_clip_origin; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_cached_clip_origin ON narrative.cached_clip USING btree (sequence_id, origin);


--
-- Name: idx_cached_clip_sequence; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_cached_clip_sequence ON narrative.cached_clip USING btree (sequence_id);


--
-- Name: idx_clip_link_a; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_clip_link_a ON narrative.clip_link USING btree (clip_uuid_a);


--
-- Name: idx_clip_link_b; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_clip_link_b ON narrative.clip_link USING btree (clip_uuid_b);


--
-- Name: idx_cut_parent; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_cut_parent ON narrative.sequence USING btree (parent_sequence_id);


--
-- Name: idx_link_from; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_link_from ON narrative.narrative_link USING btree (from_type, from_id);


--
-- Name: idx_link_state; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_link_state ON narrative.narrative_link USING btree (state);


--
-- Name: idx_link_to; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_link_to ON narrative.narrative_link USING btree (to_type, to_id);


--
-- Name: idx_sequence_act; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_sequence_act ON narrative.sequence USING btree (act_id) WHERE (act_id IS NOT NULL);


--
-- Name: idx_sequence_act_order; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_sequence_act_order ON narrative.sequence USING btree (act_id, order_in_act) WHERE (act_id IS NOT NULL);


--
-- Name: idx_sequence_archived; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_sequence_archived ON narrative.sequence USING btree (archived_at) WHERE (archived_at IS NOT NULL);


--
-- Name: idx_sequence_major; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_sequence_major ON narrative.sequence USING btree (major_version, minor_version);


--
-- Name: idx_sequence_narrative_axis; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE INDEX idx_sequence_narrative_axis ON narrative.sequence USING btree (narrative_axis) WHERE (narrative_axis IS NOT NULL);


--
-- Name: idx_sequence_one_current_per_axis; Type: INDEX; Schema: narrative; Owner: editmind_user
--

CREATE UNIQUE INDEX idx_sequence_one_current_per_axis ON narrative.sequence USING btree (narrative_axis) WHERE ((is_current = true) AND (narrative_axis IS NOT NULL));


--
-- Name: INDEX idx_sequence_one_current_per_axis; Type: COMMENT; Schema: narrative; Owner: editmind_user
--

COMMENT ON INDEX narrative.idx_sequence_one_current_per_axis IS 'v6.0 Sprint 2D : un seul row is_current=TRUE par narrative_axis. Remplace l''ancien idx_cut_only_one_current global qui datait du modele mono-axe ne supportant qu''un seul "ours courant".';


--
-- Name: idx_alerts_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_alerts_person ON public.race_alerts USING btree (person_id);


--
-- Name: idx_alerts_time; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_alerts_time ON public.race_alerts USING btree (alerted_at);


--
-- Name: idx_audio_segments_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_audio_segments_file ON public.audio_segments USING btree (file_id);


--
-- Name: idx_claims_confidence; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_confidence ON public.claims USING btree (confidence);


--
-- Name: idx_claims_entity; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_entity ON public.claims USING btree (entity_type, entity_id);


--
-- Name: idx_claims_source_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_source_type ON public.claims USING btree (source_type);


--
-- Name: idx_claims_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_status ON public.claims USING btree (status);


--
-- Name: idx_claims_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_type ON public.claims USING btree (claim_type);


--
-- Name: idx_claims_value_ref; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_value_ref ON public.claims USING btree (value_ref_id, value_ref_type);


--
-- Name: idx_claims_value_text; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_claims_value_text ON public.claims USING btree (value_text);


--
-- Name: idx_copresence_a_day; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_copresence_a_day ON public.gps_copresence USING btree (tracker_a_id, day_label);


--
-- Name: idx_copresence_b_day; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_copresence_b_day ON public.gps_copresence USING btree (tracker_b_id, day_label);


--
-- Name: idx_copresence_day; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_copresence_day ON public.gps_copresence USING btree (day_label);


--
-- Name: idx_copresence_min_dist; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_copresence_min_dist ON public.gps_copresence USING btree (min_distance_m);


--
-- Name: idx_cp_name; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_cp_name ON public.checkpoint_passages USING btree (checkpoint_name);


--
-- Name: idx_cp_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_cp_person ON public.checkpoint_passages USING btree (person_id);


--
-- Name: idx_cp_stage; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_cp_stage ON public.checkpoint_passages USING btree (stage_code);


--
-- Name: idx_cp_time; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_cp_time ON public.checkpoint_passages USING btree (passed_at);


--
-- Name: idx_decisions_entity; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_decisions_entity ON public.decisions USING btree (entity_type, entity_id);


--
-- Name: idx_decisions_session; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_decisions_session ON public.decisions USING btree (session_id);


--
-- Name: idx_file_tc_sources_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_file_tc_sources_file ON public.file_tc_sources USING btree (file_id);


--
-- Name: idx_file_tc_sources_source; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_file_tc_sources_source ON public.file_tc_sources USING btree (source);


--
-- Name: idx_files_audio_priority; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_audio_priority ON public.files USING btree (audio_priority);


--
-- Name: idx_files_audio_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_audio_status ON public.files USING btree (audio_status);


--
-- Name: idx_files_camera; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_camera ON public.files USING btree (camera);


--
-- Name: idx_files_operator; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_operator ON public.files USING btree (operator);


--
-- Name: idx_files_shoot_date; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_shoot_date ON public.files USING btree (shoot_date);


--
-- Name: idx_files_speaker_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_speaker_status ON public.files USING btree (speaker_status);


--
-- Name: idx_files_status_extract; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_status_extract ON public.files USING btree (status_extract);


--
-- Name: idx_files_status_index; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_status_index ON public.files USING btree (status_index);


--
-- Name: idx_files_status_transcribe; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_status_transcribe ON public.files USING btree (status_transcribe);


--
-- Name: idx_files_vision_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_files_vision_status ON public.files USING btree (vision_status);


--
-- Name: idx_ftr_confidence; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_ftr_confidence ON public.file_timing_resolved USING btree (confidence);


--
-- Name: idx_ftr_method; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_ftr_method ON public.file_timing_resolved USING btree (method);


--
-- Name: idx_ftr_wall_clock; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_ftr_wall_clock ON public.file_timing_resolved USING btree (wall_clock_start);


--
-- Name: idx_gps_points_gap_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_gps_points_gap_type ON public.gps_points USING btree (gap_type);


--
-- Name: idx_gps_points_time; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_gps_points_time ON public.gps_points USING btree (recorded_at);


--
-- Name: idx_gps_points_track; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_gps_points_track ON public.gps_points USING btree (track_id);


--
-- Name: idx_gps_tracks_day; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_gps_tracks_day ON public.gps_tracks USING btree (day_label);


--
-- Name: idx_gps_tracks_started; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_gps_tracks_started ON public.gps_tracks USING btree (started_at);


--
-- Name: idx_gps_tracks_tracker; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_gps_tracks_tracker ON public.gps_tracks USING btree (tracker_id);


--
-- Name: idx_jobs_file_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_jobs_file_id ON public.jobs USING btree (file_id);


--
-- Name: idx_jobs_priority; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_jobs_priority ON public.jobs USING btree (priority);


--
-- Name: idx_jobs_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_jobs_status ON public.jobs USING btree (status);


--
-- Name: idx_jobs_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_jobs_type ON public.jobs USING btree (job_type);


--
-- Name: idx_llm_analyses_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_llm_analyses_file ON public.llm_analyses USING btree (scope_file_id);


--
-- Name: idx_llm_analyses_model; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_llm_analyses_model ON public.llm_analyses USING btree (model);


--
-- Name: idx_otm_day_label; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_otm_day_label ON public.operator_tracker_map USING btree (day_label);


--
-- Name: idx_otm_operator; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_otm_operator ON public.operator_tracker_map USING btree (operator);


--
-- Name: idx_otm_tracker_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_otm_tracker_id ON public.operator_tracker_map USING btree (tracker_id);


--
-- Name: idx_person_selfies_person_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_person_selfies_person_id ON public.person_selfies USING btree (person_id);


--
-- Name: idx_person_selfies_pyannote_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_person_selfies_pyannote_status ON public.person_selfies USING btree (pyannote_status);


--
-- Name: idx_person_selfies_vision_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_person_selfies_vision_status ON public.person_selfies USING btree (vision_status);


--
-- Name: idx_persons_bike_brand; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_persons_bike_brand ON public.persons USING btree (bike_brand);


--
-- Name: idx_persons_centroid_threshold; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_persons_centroid_threshold ON public.persons USING btree (centroid_threshold_used);


--
-- Name: idx_persons_name; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE UNIQUE INDEX idx_persons_name ON public.persons USING btree (name);


--
-- Name: idx_persons_plate_country; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_persons_plate_country ON public.persons USING btree (license_plate_country);


--
-- Name: idx_persons_voice_centroid; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_persons_voice_centroid ON public.persons USING hnsw (voice_centroid public.vector_cosine_ops);


--
-- Name: idx_premiere_clips_camera; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_premiere_clips_camera ON public.premiere_clips USING btree (camera);


--
-- Name: idx_premiere_clips_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_premiere_clips_file ON public.premiere_clips USING btree (file_id);


--
-- Name: idx_premiere_clips_seq_start; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_premiere_clips_seq_start ON public.premiere_clips USING btree (seq_start_s);


--
-- Name: idx_premiere_clips_sequence; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_premiere_clips_sequence ON public.premiere_clips USING btree (sequence_id);


--
-- Name: idx_race_results_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_race_results_person ON public.race_results USING btree (person_id);


--
-- Name: idx_race_results_stage; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_race_results_stage ON public.race_results USING btree (stage_code);


--
-- Name: idx_sc_composite; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_composite ON public.speaker_candidates USING btree (s_composite DESC NULLS LAST);


--
-- Name: idx_sc_group_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_group_id ON public.speaker_clusters USING btree (group_id);


--
-- Name: idx_sc_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_person ON public.speaker_candidates USING btree (person_id);


--
-- Name: idx_sc_person_composite; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_person_composite ON public.speaker_candidates USING btree (person_id, s_composite DESC NULLS LAST);


--
-- Name: idx_sc_speaker; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_speaker ON public.speaker_candidates USING btree (speaker_id);


--
-- Name: idx_sc_speaker_composite; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_speaker_composite ON public.speaker_candidates USING btree (speaker_id, s_composite DESC NULLS LAST);


--
-- Name: idx_sc_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sc_status ON public.speaker_candidates USING btree (status);


--
-- Name: idx_scenes_date; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_scenes_date ON public.scenes USING btree (date_shoot);


--
-- Name: idx_scenes_location; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_scenes_location ON public.scenes USING btree (location_id);


--
-- Name: idx_scenes_parent; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_scenes_parent ON public.scenes USING btree (parent_id);


--
-- Name: idx_scenes_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_scenes_type ON public.scenes USING btree (type);


--
-- Name: idx_scg_person_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_scg_person_id ON public.speaker_cluster_groups USING btree (person_id);


--
-- Name: idx_segs_concurrent; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_segs_concurrent ON public.speaker_segments USING btree (n_concurrent_voices);


--
-- Name: idx_segs_duration; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_segs_duration ON public.speaker_segments USING btree (duration_s DESC);


--
-- Name: idx_segs_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_segs_file ON public.speaker_segments USING btree (file_id, start_s);


--
-- Name: idx_segs_solo; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_segs_solo ON public.speaker_segments USING btree (speaker_id) WHERE is_solo;


--
-- Name: idx_segs_speaker; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_segs_speaker ON public.speaker_segments USING btree (speaker_id);


--
-- Name: idx_sequences_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sequences_file ON public.sequences USING btree (file_id);


--
-- Name: idx_sequences_scene; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sequences_scene ON public.sequences USING btree (scene_id);


--
-- Name: idx_sequences_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_sequences_status ON public.sequences USING btree (status);


--
-- Name: idx_speaker_cluster_members_cluster_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speaker_cluster_members_cluster_id ON public.speaker_cluster_members USING btree (cluster_id);


--
-- Name: idx_speaker_cluster_members_representative; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speaker_cluster_members_representative ON public.speaker_cluster_members USING btree (cluster_id, is_representative) WHERE (is_representative = true);


--
-- Name: idx_speaker_clusters_centroid; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speaker_clusters_centroid ON public.speaker_clusters USING hnsw (centroid public.vector_cosine_ops);


--
-- Name: idx_speaker_clusters_person_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speaker_clusters_person_id ON public.speaker_clusters USING btree (person_id);


--
-- Name: idx_speaker_clusters_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speaker_clusters_status ON public.speaker_clusters USING btree (status);


--
-- Name: idx_speakers_embedding_hnsw; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speakers_embedding_hnsw ON public.speakers USING hnsw (acoustic_embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: idx_speakers_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speakers_file ON public.speakers USING btree (file_id);


--
-- Name: idx_speakers_human_confirmed; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speakers_human_confirmed ON public.speakers USING btree (human_confirmed_at) WHERE (human_confirmed_at IS NOT NULL);


--
-- Name: idx_speakers_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speakers_person ON public.speakers USING btree (person_id);


--
-- Name: idx_speakers_purity; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_speakers_purity ON public.speakers USING btree (purity_pct DESC NULLS LAST);


--
-- Name: idx_ste_file_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_ste_file_id ON public.speakers_to_embed USING btree (file_id);


--
-- Name: idx_ste_status; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_ste_status ON public.speakers_to_embed USING btree (status) WHERE (status = 'pending'::text);


--
-- Name: idx_team_members_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_team_members_person ON public.team_members USING btree (person_id);


--
-- Name: idx_tnm_confidence; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_tnm_confidence ON public.transcript_name_mentions USING btree (confidence DESC);


--
-- Name: idx_tnm_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_tnm_file ON public.transcript_name_mentions USING btree (file_id);


--
-- Name: idx_tnm_mention_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_tnm_mention_type ON public.transcript_name_mentions USING btree (mention_type);


--
-- Name: idx_tnm_person; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_tnm_person ON public.transcript_name_mentions USING btree (person_id);


--
-- Name: idx_trophy_stage; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_trophy_stage ON public.trophy_points USING btree (stage);


--
-- Name: idx_trophy_type; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_trophy_type ON public.trophy_points USING btree (type);


--
-- Name: idx_utterances_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_utterances_file ON public.utterances USING btree (file_id);


--
-- Name: idx_utterances_speaker; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_utterances_speaker ON public.utterances USING btree (speaker_id);


--
-- Name: idx_video_frames_file; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_video_frames_file ON public.video_frames USING btree (file_id);


--
-- Name: idx_video_frames_ts; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_video_frames_ts ON public.video_frames USING btree (timestamp_ms);


--
-- Name: idx_voice_ref_embedding_hnsw; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_voice_ref_embedding_hnsw ON public.voice_references USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: idx_voice_ref_file_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_voice_ref_file_id ON public.voice_references USING btree (file_id);


--
-- Name: idx_voice_ref_person_id; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE INDEX idx_voice_ref_person_id ON public.voice_references USING btree (person_id);


--
-- Name: uq_claim_per_source; Type: INDEX; Schema: public; Owner: editmind_user
--

CREATE UNIQUE INDEX uq_claim_per_source ON public.claims USING btree (entity_type, entity_id, claim_type, COALESCE(value_text, ''::text), source_type, COALESCE(source_model, ''::text));


--
-- Name: cs_embedding; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_embedding ON transcription.consolidated_segment USING ivfflat (embedding public.vector_cosine_ops) WITH (lists='100');


--
-- Name: cs_emotion; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_emotion ON transcription.consolidated_segment USING btree (emotion);


--
-- Name: cs_file_temporal; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_file_temporal ON transcription.consolidated_segment USING btree (file_id, start_s);


--
-- Name: cs_narrative_rating; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_narrative_rating ON transcription.consolidated_segment USING btree (narrative_rating) WHERE ((narrative_rating IS NOT NULL) AND (narrative_rating >= 2));


--
-- Name: cs_pepite; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_pepite ON transcription.consolidated_segment USING btree (is_pepite) WHERE (is_pepite = true);


--
-- Name: cs_persons; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_persons ON transcription.consolidated_segment USING gin (person_mentions);


--
-- Name: cs_sentiment; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_sentiment ON transcription.consolidated_segment USING btree (sentiment);


--
-- Name: cs_speaker; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_speaker ON transcription.consolidated_segment USING btree (speaker_id) WHERE (speaker_id IS NOT NULL);


--
-- Name: cs_tags; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_tags ON transcription.consolidated_segment USING gin (tags);


--
-- Name: cs_text_fts; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_text_fts ON transcription.consolidated_segment USING gin (to_tsvector('french'::regconfig, COALESCE(text, ''::text)));


--
-- Name: cs_text_source; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX cs_text_source ON transcription.consolidated_segment USING btree (text_source);


--
-- Name: gs_emotion_idx; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX gs_emotion_idx ON transcription.gladia_segment USING btree (emotion);


--
-- Name: gs_file_idx; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX gs_file_idx ON transcription.gladia_segment USING btree (file_id, start_s);


--
-- Name: gs_sentiment_idx; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX gs_sentiment_idx ON transcription.gladia_segment USING btree (sentiment);


--
-- Name: gs_text_fts; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX gs_text_fts ON transcription.gladia_segment USING gin (to_tsvector('french'::regconfig, COALESCE(text, ''::text)));


--
-- Name: gsum_valid_idx; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX gsum_valid_idx ON transcription.gladia_summary USING btree (is_valid);


--
-- Name: idx_flags_file; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX idx_flags_file ON transcription.comparison_flag USING btree (file_id);


--
-- Name: idx_flags_severity_unresolved; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX idx_flags_severity_unresolved ON transcription.comparison_flag USING btree (severity) WHERE (resolved_at IS NULL);


--
-- Name: idx_flags_type_resolved; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX idx_flags_type_resolved ON transcription.comparison_flag USING btree (flag_type, resolved_at);


--
-- Name: idx_utt_wh_file; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX idx_utt_wh_file ON transcription.whisper_segment USING btree (file_id);


--
-- Name: idx_utt_wh_lang; Type: INDEX; Schema: transcription; Owner: editmind_user
--

CREATE INDEX idx_utt_wh_lang ON transcription.whisper_segment USING btree (language);


--
-- Name: act trg_act_updated_at; Type: TRIGGER; Schema: narrative; Owner: editmind_user
--

CREATE TRIGGER trg_act_updated_at BEFORE UPDATE ON narrative.act FOR EACH ROW EXECUTE FUNCTION narrative.set_updated_at();


--
-- Name: narrative_arc trg_narrative_arc_updated_at; Type: TRIGGER; Schema: narrative; Owner: editmind_user
--

CREATE TRIGGER trg_narrative_arc_updated_at BEFORE UPDATE ON narrative.narrative_arc FOR EACH ROW EXECUTE FUNCTION narrative.set_updated_at();


--
-- Name: narrative_link trg_narrative_link_updated_at; Type: TRIGGER; Schema: narrative; Owner: editmind_user
--

CREATE TRIGGER trg_narrative_link_updated_at BEFORE UPDATE ON narrative.narrative_link FOR EACH ROW EXECUTE FUNCTION narrative.set_updated_at();


--
-- Name: cached_clip cached_clip_sequence_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.cached_clip
    ADD CONSTRAINT cached_clip_sequence_id_fkey FOREIGN KEY (sequence_id) REFERENCES narrative.sequence(id) ON DELETE CASCADE;


--
-- Name: cached_clip cached_clip_source_file_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.cached_clip
    ADD CONSTRAINT cached_clip_source_file_id_fkey FOREIGN KEY (source_file_id) REFERENCES public.files(id) ON DELETE SET NULL;


--
-- Name: clip_link clip_link_sequence_a_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.clip_link
    ADD CONSTRAINT clip_link_sequence_a_id_fkey FOREIGN KEY (sequence_a_id) REFERENCES narrative.sequence(id) ON DELETE CASCADE;


--
-- Name: clip_link clip_link_sequence_b_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.clip_link
    ADD CONSTRAINT clip_link_sequence_b_id_fkey FOREIGN KEY (sequence_b_id) REFERENCES narrative.sequence(id) ON DELETE CASCADE;


--
-- Name: narrative_arc narrative_arc_person_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.narrative_arc
    ADD CONSTRAINT narrative_arc_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: narrative_link narrative_link_sequence_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.narrative_link
    ADD CONSTRAINT narrative_link_sequence_id_fkey FOREIGN KEY (sequence_id) REFERENCES narrative.sequence(id) ON DELETE CASCADE;


--
-- Name: sequence sequence_act_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.sequence
    ADD CONSTRAINT sequence_act_id_fkey FOREIGN KEY (act_id) REFERENCES narrative.act(id) ON DELETE SET NULL;


--
-- Name: sequence sequence_parent_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.sequence
    ADD CONSTRAINT sequence_parent_fkey FOREIGN KEY (parent_sequence_id) REFERENCES narrative.sequence(id) ON DELETE SET NULL;


--
-- Name: verification_report verification_report_sequence_id_fkey; Type: FK CONSTRAINT; Schema: narrative; Owner: editmind_user
--

ALTER TABLE ONLY narrative.verification_report
    ADD CONSTRAINT verification_report_sequence_id_fkey FOREIGN KEY (sequence_id) REFERENCES narrative.sequence(id) ON DELETE CASCADE;


--
-- Name: audio_segments audio_segments_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.audio_segments
    ADD CONSTRAINT audio_segments_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: audio_segments audio_segments_speaker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.audio_segments
    ADD CONSTRAINT audio_segments_speaker_id_fkey FOREIGN KEY (speaker_id) REFERENCES public.speakers(id);


--
-- Name: checkpoint_passages checkpoint_passages_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.checkpoint_passages
    ADD CONSTRAINT checkpoint_passages_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: claims claims_llm_analysis_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.claims
    ADD CONSTRAINT claims_llm_analysis_id_fkey FOREIGN KEY (llm_analysis_id) REFERENCES public.llm_analyses(id) ON DELETE SET NULL;


--
-- Name: decisions decisions_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.decisions
    ADD CONSTRAINT decisions_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.sessions(id);


--
-- Name: file_scenes file_scenes_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_scenes
    ADD CONSTRAINT file_scenes_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: file_scenes file_scenes_scene_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_scenes
    ADD CONSTRAINT file_scenes_scene_id_fkey FOREIGN KEY (scene_id) REFERENCES public.scenes(id) ON DELETE CASCADE;


--
-- Name: file_tc_sources file_tc_sources_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_tc_sources
    ADD CONSTRAINT file_tc_sources_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: file_themes file_themes_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_themes
    ADD CONSTRAINT file_themes_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: file_themes file_themes_theme_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_themes
    ADD CONSTRAINT file_themes_theme_id_fkey FOREIGN KEY (theme_id) REFERENCES public.themes(id) ON DELETE CASCADE;


--
-- Name: file_timing_resolved file_timing_resolved_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.file_timing_resolved
    ADD CONSTRAINT file_timing_resolved_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: jobs fk_jobs_file_id; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.jobs
    ADD CONSTRAINT fk_jobs_file_id FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: gps_copresence gps_copresence_tracker_a_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_copresence
    ADD CONSTRAINT gps_copresence_tracker_a_id_fkey FOREIGN KEY (tracker_a_id) REFERENCES public.gps_trackers(id) ON DELETE CASCADE;


--
-- Name: gps_copresence gps_copresence_tracker_b_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_copresence
    ADD CONSTRAINT gps_copresence_tracker_b_id_fkey FOREIGN KEY (tracker_b_id) REFERENCES public.gps_trackers(id) ON DELETE CASCADE;


--
-- Name: gps_points gps_points_track_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_points
    ADD CONSTRAINT gps_points_track_id_fkey FOREIGN KEY (track_id) REFERENCES public.gps_tracks(id) ON DELETE CASCADE;


--
-- Name: gps_trackers gps_trackers_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_trackers
    ADD CONSTRAINT gps_trackers_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: gps_tracks gps_tracks_tracker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.gps_tracks
    ADD CONSTRAINT gps_tracks_tracker_id_fkey FOREIGN KEY (tracker_id) REFERENCES public.gps_trackers(id) ON DELETE CASCADE;


--
-- Name: llm_analyses llm_analyses_scope_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.llm_analyses
    ADD CONSTRAINT llm_analyses_scope_file_id_fkey FOREIGN KEY (scope_file_id) REFERENCES public.files(id) ON DELETE SET NULL;


--
-- Name: llm_analyses llm_analyses_session_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.llm_analyses
    ADD CONSTRAINT llm_analyses_session_id_fkey FOREIGN KEY (session_id) REFERENCES public.sessions(id);


--
-- Name: operator_tracker_map operator_tracker_map_tracker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.operator_tracker_map
    ADD CONSTRAINT operator_tracker_map_tracker_id_fkey FOREIGN KEY (tracker_id) REFERENCES public.gps_trackers(id) ON DELETE RESTRICT;


--
-- Name: person_selfies person_selfies_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.person_selfies
    ADD CONSTRAINT person_selfies_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE CASCADE;


--
-- Name: premiere_clips premiere_clips_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.premiere_clips
    ADD CONSTRAINT premiere_clips_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE SET NULL;


--
-- Name: premiere_clips premiere_clips_sequence_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.premiere_clips
    ADD CONSTRAINT premiere_clips_sequence_id_fkey FOREIGN KEY (sequence_id) REFERENCES public.premiere_sequences(id) ON DELETE CASCADE;


--
-- Name: race_alerts race_alerts_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_alerts
    ADD CONSTRAINT race_alerts_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: race_results race_results_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.race_results
    ADD CONSTRAINT race_results_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: scenes scenes_location_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.scenes
    ADD CONSTRAINT scenes_location_id_fkey FOREIGN KEY (location_id) REFERENCES public.locations(id);


--
-- Name: scenes scenes_parent_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.scenes
    ADD CONSTRAINT scenes_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.scenes(id);


--
-- Name: sequence_threads sequence_threads_narrative_thread_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequence_threads
    ADD CONSTRAINT sequence_threads_narrative_thread_id_fkey FOREIGN KEY (narrative_thread_id) REFERENCES public.narrative_threads(id) ON DELETE CASCADE;


--
-- Name: sequence_threads sequence_threads_sequence_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequence_threads
    ADD CONSTRAINT sequence_threads_sequence_id_fkey FOREIGN KEY (sequence_id) REFERENCES public.sequences(id) ON DELETE CASCADE;


--
-- Name: sequences sequences_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequences
    ADD CONSTRAINT sequences_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: sequences sequences_scene_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.sequences
    ADD CONSTRAINT sequences_scene_id_fkey FOREIGN KEY (scene_id) REFERENCES public.scenes(id);


--
-- Name: speaker_candidates speaker_candidates_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_candidates
    ADD CONSTRAINT speaker_candidates_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE SET NULL;


--
-- Name: speaker_candidates speaker_candidates_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_candidates
    ADD CONSTRAINT speaker_candidates_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE CASCADE;


--
-- Name: speaker_candidates speaker_candidates_speaker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_candidates
    ADD CONSTRAINT speaker_candidates_speaker_id_fkey FOREIGN KEY (speaker_id) REFERENCES public.speakers(id) ON DELETE CASCADE;


--
-- Name: speaker_cluster_groups speaker_cluster_groups_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_cluster_groups
    ADD CONSTRAINT speaker_cluster_groups_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id);


--
-- Name: speaker_cluster_members speaker_cluster_members_cluster_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_cluster_members
    ADD CONSTRAINT speaker_cluster_members_cluster_id_fkey FOREIGN KEY (cluster_id) REFERENCES public.speaker_clusters(id) ON DELETE CASCADE;


--
-- Name: speaker_cluster_members speaker_cluster_members_speaker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_cluster_members
    ADD CONSTRAINT speaker_cluster_members_speaker_id_fkey FOREIGN KEY (speaker_id) REFERENCES public.speakers(id) ON DELETE CASCADE;


--
-- Name: speaker_clusters speaker_clusters_best_match_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_clusters
    ADD CONSTRAINT speaker_clusters_best_match_person_id_fkey FOREIGN KEY (best_match_person_id) REFERENCES public.persons(id);


--
-- Name: speaker_clusters speaker_clusters_merged_into_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_clusters
    ADD CONSTRAINT speaker_clusters_merged_into_id_fkey FOREIGN KEY (merged_into_id) REFERENCES public.speaker_clusters(id) ON DELETE SET NULL;


--
-- Name: speaker_clusters speaker_clusters_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_clusters
    ADD CONSTRAINT speaker_clusters_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: speaker_segments speaker_segments_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_segments
    ADD CONSTRAINT speaker_segments_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: speaker_segments speaker_segments_speaker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speaker_segments
    ADD CONSTRAINT speaker_segments_speaker_id_fkey FOREIGN KEY (speaker_id) REFERENCES public.speakers(id) ON DELETE CASCADE;


--
-- Name: speakers speakers_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers
    ADD CONSTRAINT speakers_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: speakers speakers_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers
    ADD CONSTRAINT speakers_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id);


--
-- Name: speakers_to_embed speakers_to_embed_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers_to_embed
    ADD CONSTRAINT speakers_to_embed_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id);


--
-- Name: speakers_to_embed speakers_to_embed_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.speakers_to_embed
    ADD CONSTRAINT speakers_to_embed_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id);


--
-- Name: team_members team_members_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.team_members
    ADD CONSTRAINT team_members_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE CASCADE;


--
-- Name: team_members team_members_team_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.team_members
    ADD CONSTRAINT team_members_team_id_fkey FOREIGN KEY (team_id) REFERENCES public.teams(id) ON DELETE CASCADE;


--
-- Name: tracker_switches tracker_switches_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.tracker_switches
    ADD CONSTRAINT tracker_switches_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE SET NULL;


--
-- Name: transcript_name_mentions transcript_name_mentions_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.transcript_name_mentions
    ADD CONSTRAINT transcript_name_mentions_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: transcript_name_mentions transcript_name_mentions_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.transcript_name_mentions
    ADD CONSTRAINT transcript_name_mentions_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE CASCADE;


--
-- Name: utterances utterances_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.utterances
    ADD CONSTRAINT utterances_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: utterances utterances_speaker_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.utterances
    ADD CONSTRAINT utterances_speaker_id_fkey FOREIGN KEY (speaker_id) REFERENCES public.speakers(id);


--
-- Name: video_frames video_frames_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.video_frames
    ADD CONSTRAINT video_frames_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: voice_references voice_references_file_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.voice_references
    ADD CONSTRAINT voice_references_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: voice_references voice_references_person_id_fkey; Type: FK CONSTRAINT; Schema: public; Owner: editmind_user
--

ALTER TABLE ONLY public.voice_references
    ADD CONSTRAINT voice_references_person_id_fkey FOREIGN KEY (person_id) REFERENCES public.persons(id) ON DELETE CASCADE;


--
-- Name: consolidated_segment consolidated_segment_file_id_fkey; Type: FK CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.consolidated_segment
    ADD CONSTRAINT consolidated_segment_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: consolidated_segment consolidated_segment_speaker_id_fkey; Type: FK CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.consolidated_segment
    ADD CONSTRAINT consolidated_segment_speaker_id_fkey FOREIGN KEY (speaker_id) REFERENCES public.speakers(id);


--
-- Name: gladia_segment gladia_segment_file_id_fkey; Type: FK CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.gladia_segment
    ADD CONSTRAINT gladia_segment_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: gladia_summary gladia_summary_file_id_fkey; Type: FK CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.gladia_summary
    ADD CONSTRAINT gladia_summary_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: comparison_flag transcription_flags_file_id_fkey; Type: FK CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.comparison_flag
    ADD CONSTRAINT transcription_flags_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- Name: whisper_segment utterances_whisper_file_id_fkey; Type: FK CONSTRAINT; Schema: transcription; Owner: editmind_user
--

ALTER TABLE ONLY transcription.whisper_segment
    ADD CONSTRAINT utterances_whisper_file_id_fkey FOREIGN KEY (file_id) REFERENCES public.files(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--


