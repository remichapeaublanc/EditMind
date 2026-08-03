-- EditMind Migration 000: schema_migrations
-- Table de suivi des migrations appliquées, lue et écrite par migrate.py.

CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
