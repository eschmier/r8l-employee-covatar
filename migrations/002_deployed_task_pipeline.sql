-- Run this once against your Neon database after 001_init.sql, to move
-- the schema in line with the "chain deployed task endpoints" rewrite
-- (see README.md and src/pipeline.py). Safe to run even if some of these
-- objects don't exist yet.
-- psql "$DATABASE_URL" -f migrations/002_deployed_task_pipeline.sql

-- Caches the output of Task 1 (Extract style parameters) - see
-- db.get_style_book / db.set_style_book. Single-row table (id is always 1).
CREATE TABLE IF NOT EXISTS style_book_cache (
    id               INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),
    style_book_text  TEXT NOT NULL,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- No longer needed: every task is called via its deployed-release
-- endpoint (POST /api/{agent}/{task}) instead of a persistent
-- hand-managed experiment.
DROP TABLE IF EXISTS task_experiments;

-- generation_rounds and submissions used to track Endeavor
-- testcase/experiment/generation ids from the old create-experiment-per-
-- call flow. The deployed-endpoint flow doesn't produce any of those -
-- each call is a single stateless HTTP round-trip - so those columns are
-- replaced with a single "model" slug column kept only as a light audit
-- trail (the actual image lives in st.session_state until submission,
-- per the existing session/cache rule).
ALTER TABLE generation_rounds DROP COLUMN IF EXISTS endeavor_testcase_id;
ALTER TABLE generation_rounds DROP COLUMN IF EXISTS endeavor_experiment_id;
ALTER TABLE generation_rounds DROP COLUMN IF EXISTS endeavor_generation_id;
ALTER TABLE generation_rounds DROP COLUMN IF EXISTS output_media_id;
ALTER TABLE generation_rounds ADD COLUMN IF NOT EXISTS model TEXT;

ALTER TABLE submissions DROP COLUMN IF EXISTS compare_experiment_id;
ALTER TABLE submissions DROP COLUMN IF EXISTS validate_experiment_id;
