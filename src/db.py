"""Neon/Postgres access. Uses psycopg3 directly (no ORM) since the
schema is small and fixed - see migrations/001_init.sql.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import psycopg


@contextmanager
def get_conn(database_url: str):
    conn = psycopg.connect(database_url, autocommit=True)
    try:
        yield conn
    finally:
        conn.close()


# ---- style book cache (output of Task 1 - Extract style parameters) -----
#
# Task 1 processes the whole employee photo library in one call, so it is
# not re-run per employee submission - it's run on demand by an HR admin
# (see pages/2_HR_Admin.py) whenever the library changes, and the result
# is cached here. Tasks 2-5 read the cached value as part of their
# `context` input - see pipeline.py.

def get_style_book(database_url: str) -> str | None:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute("SELECT style_book_text FROM style_book_cache WHERE id = 1")
        row = cur.fetchone()
        return row[0] if row else None


def set_style_book(database_url: str, style_book_text: str) -> None:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO style_book_cache (id, style_book_text, updated_at)
               VALUES (1, %s, now())
               ON CONFLICT (id) DO UPDATE SET style_book_text = EXCLUDED.style_book_text,
                                               updated_at = now()""",
            (style_book_text,),
        )


# ---- drafts -----------------------------------------------------------

def create_draft(
    database_url: str,
    employee_email: str,
    headshot_media_id: str,
    background_prompt: str | None = None,
) -> int:
    """`background_prompt` is persisted (unlike everything else about an
    in-progress draft) specifically so a later "refine my current avatar"
    can re-run Compare/Validate against the same background theme without
    the employee having to retype it - see get_live_avatar."""
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO drafts (employee_email, headshot_media_id, background_prompt)
               VALUES (%s, %s, %s) RETURNING id""",
            (employee_email, headshot_media_id, background_prompt),
        )
        return cur.fetchone()[0]


def abandon_other_drafts(database_url: str, employee_email: str, except_draft_id: int | None = None) -> None:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE drafts SET status = 'abandoned', updated_at = now()
               WHERE employee_email = %s AND status = 'in_progress' AND id != COALESCE(%s, -1)""",
            (employee_email, except_draft_id),
        )


# ---- generation rounds --------------------------------------------------

def add_generation_round(
    database_url: str,
    draft_id: int,
    round_number: int,
    prompt_text: str,
    model: str | None = None,
) -> int:
    """`model` is the Endeavor model slug that produced this round's
    image (StepResult.model), kept only as a light audit trail - the
    image itself lives in st.session_state until the draft is submitted
    (see pages/1_Employee.py's session/cache rule)."""
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO generation_rounds (draft_id, round_number, prompt_text, model)
               VALUES (%s,%s,%s,%s) RETURNING id""",
            (draft_id, round_number, prompt_text, model),
        )
        return cur.fetchone()[0]


# ---- submissions --------------------------------------------------------

def create_submission(
    database_url: str,
    draft_id: int,
    selected_round_id: int,
    image_bytes: bytes,
    image_content_type: str,
    compare_report_text: str,
    validate_report_text: str,
    validate_verdict: str,
    validate_checks: dict[str, Any],
) -> int:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO submissions
               (draft_id, selected_round_id, image_bytes, image_content_type,
                compare_report_text, validate_report_text, validate_verdict, validate_checks)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                draft_id,
                selected_round_id,
                image_bytes,
                image_content_type,
                compare_report_text,
                validate_report_text,
                validate_verdict,
                json.dumps(validate_checks),
            ),
        )
        submission_id = cur.fetchone()[0]
        cur.execute("UPDATE drafts SET status = 'submitted', updated_at = now() WHERE id = %s", (draft_id,))
        return submission_id


def list_pending_submissions(database_url: str) -> list[dict[str, Any]]:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.id, s.draft_id, d.employee_email, s.validate_verdict,
                      s.validate_checks, s.compare_report_text, s.validate_report_text,
                      s.submitted_at
               FROM submissions s JOIN drafts d ON d.id = s.draft_id
               WHERE s.hr_status = 'pending'
               ORDER BY s.submitted_at ASC"""
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


def get_live_avatar(database_url: str, employee_email: str) -> dict[str, Any] | None:
    """The most recently APPROVED submission for this email, across all of
    their drafts - i.e. whatever avatar is currently live in the corporate
    directory. An old approved avatar stays "live" (this keeps returning
    it) even while a newer submission from the same person is pending or
    gets rejected - new avatars always need HR approval before they
    replace anything.

    Also returns headshot_media_id, background_prompt and
    image_content_type from the originating draft/submission - everything
    pages/1_Employee.py needs to let the employee resume refining this
    exact avatar ("Refine my current avatar") without a fresh upload."""
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.id, s.validate_verdict, s.hr_notes, s.decided_at, s.submitted_at,
                      s.image_content_type, d.headshot_media_id, d.background_prompt
               FROM submissions s JOIN drafts d ON d.id = s.draft_id
               WHERE d.employee_email = %s AND s.hr_status = 'approved'
               ORDER BY s.decided_at DESC LIMIT 1""",
            (employee_email,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [c.name for c in cur.description]
        return dict(zip(cols, row))


def get_latest_submission(database_url: str, employee_email: str) -> dict[str, Any] | None:
    """The most recent submission overall for this email (any status) -
    "what's the state of the thing I last sent to HR", independent of
    whether it happens to also be the live approved avatar."""
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.id, s.hr_status, s.validate_verdict, s.compare_report_text,
                      s.validate_report_text, s.hr_notes, s.submitted_at, s.decided_at
               FROM submissions s JOIN drafts d ON d.id = s.draft_id
               WHERE d.employee_email = %s
               ORDER BY s.submitted_at DESC LIMIT 1""",
            (employee_email,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [c.name for c in cur.description]
        return dict(zip(cols, row))


def get_submission_image(database_url: str, submission_id: int) -> bytes:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute("SELECT image_bytes FROM submissions WHERE id = %s", (submission_id,))
        return cur.fetchone()[0]


def decide_submission(database_url: str, submission_id: int, reviewer: str, approve: bool, notes: str) -> None:
    """Records the decision permanently (status/reviewer/notes/timestamp
    never get pruned - that's HR's lasting record), but only ever keeps
    image bytes around for the one submission that is the employee's
    CURRENT approved avatar:
    - Rejected: this submission's own image is cleared immediately: a
      rejected photo isn't needed for anything going forward.
    - Approved: this submission's image is kept, but every OTHER
      submission by the same employee (an old approved avatar this one
      just superseded, or any rejected one that still had bytes) has
      its image cleared, so at most one photo per employee is ever
      stored at a time."""
    new_status = "approved" if approve else "rejected"
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE submissions
               SET hr_status = %s, hr_reviewer = %s, hr_notes = %s, decided_at = now()
               WHERE id = %s""",
            (new_status, reviewer, notes, submission_id),
        )
        cur.execute("SELECT draft_id FROM submissions WHERE id = %s", (submission_id,))
        draft_id = cur.fetchone()[0]
        cur.execute(
            "UPDATE drafts SET status = %s, updated_at = now() WHERE id = %s", (new_status, draft_id)
        )
        if approve:
            cur.execute(
                """UPDATE submissions AS s
                   SET image_bytes = NULL
                   FROM drafts AS d
                   WHERE s.draft_id = d.id
                     AND s.id != %s
                     AND s.image_bytes IS NOT NULL
                     AND d.employee_email = (SELECT employee_email FROM drafts WHERE id = %s)""",
                (submission_id, draft_id),
            )
        else:
            cur.execute(
                "UPDATE submissions SET image_bytes = NULL WHERE id = %s", (submission_id,)
            )


def list_decided_submissions(database_url: str, limit: int = 50) -> list[dict[str, Any]]:
    """HR's permanent decision history: every approved/rejected submission,
    most recent decision first. Always available regardless of whether the
    image itself was pruned (see decide_submission) - callers should check
    has_image before trying to render one."""
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.id, s.draft_id, d.employee_email, s.hr_status, s.hr_reviewer,
                      s.hr_notes, s.validate_verdict, s.submitted_at, s.decided_at,
                      (s.image_bytes IS NOT NULL) AS has_image
               FROM submissions s JOIN drafts d ON d.id = s.draft_id
               WHERE s.hr_status IN ('approved', 'rejected')
               ORDER BY s.decided_at DESC
               LIMIT %s""",
            (limit,),
        )
        cols = [c.name for c in cur.description]
        return [dict(zip(cols, row)) for row in cur.fetchall()]


# ---- hr admins ------------------------------------------------------------

def get_hr_admin(database_url: str, username: str) -> dict[str, Any] | None:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT username, password_hash, display_name, active FROM hr_admins WHERE username = %s",
            (username,),
        )
        row = cur.fetchone()
        if not row:
            return None
        cols = [c.name for c in cur.description]
        return dict(zip(cols, row))


def create_hr_admin(database_url: str, username: str, password_hash: str, display_name: str) -> None:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO hr_admins (username, password_hash, display_name)
               VALUES (%s,%s,%s)
               ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash""",
            (username, password_hash, display_name),
        )


def count_hr_admins(database_url: str) -> int:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM hr_admins")
        return cur.fetchone()[0]
