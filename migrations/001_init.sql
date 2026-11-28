-- Run this once against your Neon database before first use.
-- psql "$DATABASE_URL" -f migrations/001_init.sql

CREATE TABLE IF NOT EXISTS hr_admins (
    username        TEXT PRIMARY KEY,
    password_hash   TEXT NOT NULL,
    display_name    TEXT NOT NULL,
    active          BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS drafts (
    id                  BIGSERIAL PRIMARY KEY,
    employee_email      TEXT NOT NULL,
    headshot_media_id   TEXT NOT NULL,
    status              TEXT NOT NULL DEFAULT 'in_progress'
                         CHECK (status IN ('in_progress','submitted','approved','rejected','abandoned')),
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS generation_rounds (
    id                      BIGSERIAL PRIMARY KEY,
    draft_id                BIGINT NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
    round_number            INT NOT NULL,
    prompt_text             TEXT NOT NULL,
    endeavor_testcase_id    TEXT,
    endeavor_experiment_id  TEXT,
    endeavor_generation_id  TEXT,
    output_media_id         TEXT,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS submissions (
    id                      BIGSERIAL PRIMARY KEY,
    draft_id                BIGINT NOT NULL REFERENCES drafts(id) ON DELETE CASCADE,
    selected_round_id       BIGINT NOT NULL REFERENCES generation_rounds(id),
    image_bytes             BYTEA NOT NULL,
    compare_report_text     TEXT,
    compare_experiment_id   TEXT,
    validate_report_text    TEXT,
    validate_experiment_id  TEXT,
    validate_verdict        TEXT CHECK (validate_verdict IN ('PUBLISH','DO_NOT_PUBLISH')),
    validate_checks         JSONB,
    hr_status               TEXT NOT NULL DEFAULT 'pending'
                             CHECK (hr_status IN ('pending','approved','rejected')),
    hr_reviewer              TEXT REFERENCES hr_admins(username),
    hr_notes                 TEXT,
    submitted_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    decided_at               TIMESTAMPTZ
);

CREATE INDEX IF NOT EXISTS idx_generation_rounds_draft ON generation_rounds(draft_id);
CREATE INDEX IF NOT EXISTS idx_submissions_status ON submissions(hr_status);

-- One persistent Endeavor experiment per task (generate/refine/compare/
-- validate), created once and reused for every call - rather than
-- spawning a brand-new experiment per employee per round. See the
-- "One experiment per task, not per run" section of README.md.
CREATE TABLE IF NOT EXISTS task_experiments (
    task_key        TEXT PRIMARY KEY,
    experiment_id   TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
