-- Run this once against your Neon database, after 003_prune_decided_images.sql.
-- psql "$DATABASE_URL" -f migrations/004_resume_from_approved_avatar.sql
--
-- Supports "Refine my current avatar" in pages/1_Employee.py: when an
-- employee returns with a live, approved avatar, they can now either
-- refine that avatar directly or start fresh with a new headshot. To
-- resume refining the existing one, the app needs two things that were
-- never persisted before (only ever kept in that session's
-- st.session_state, so lost as soon as the tab/session ended):
--   - the background theme they originally described, so Compare/
--     Validate can be re-run against it
--   - the exact image content type of the stored avatar, so it can be
--     sent back into the Endeavor pipeline calls
ALTER TABLE drafts ADD COLUMN IF NOT EXISTS background_prompt TEXT;
ALTER TABLE submissions ADD COLUMN IF NOT EXISTS image_content_type TEXT NOT NULL DEFAULT 'image/png';
