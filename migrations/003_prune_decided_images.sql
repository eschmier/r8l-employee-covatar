-- Run this once against your Neon database, after 001_init.sql.
-- psql "$DATABASE_URL" -f migrations/003_prune_decided_images.sql
--
-- Lets submissions.image_bytes be NULL. Going forward, HR's decision
-- (src/db.py's decide_submission) prunes image bytes for every
-- submission except the one that is currently the live, approved
-- avatar for that employee - a rejected submission's image is cleared
-- the moment it's rejected, and an old approved submission's image is
-- cleared the moment a newer one replaces it. The row itself (status,
-- reviewer, notes, timestamps, reports) is kept forever either way, so
-- HR still has a permanent record of every decision - just not an
-- unbounded pile of superseded photos.

ALTER TABLE submissions ALTER COLUMN image_bytes DROP NOT NULL;
