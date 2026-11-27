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


# ---- drafts -----------------------------------------------------------

def create_draft(database_url: str, employee_email: str, headshot_media_id: str) -> int:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO drafts (employee_email, headshot_media_id) VALUES (%s, %s) RETURNING id",
            (employee_email, headshot_media_id),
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
    testcase_id: str | None,
    experiment_id: str | None,
    generation_id: str | None,
    output_media_id: str | None,
) -> int:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO generation_rounds
               (draft_id, round_number, prompt_text, endeavor_testcase_id,
                endeavor_experiment_id, endeavor_generation_id, output_media_id)
               VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (draft_id, round_number, prompt_text, testcase_id, experiment_id, generation_id, output_media_id),
        )
        return cur.fetchone()[0]


# ---- submissions --------------------------------------------------------

def create_submission(
    database_url: str,
    draft_id: int,
    selected_round_id: int,
    image_bytes: bytes,
    compare_report_text: str,
    compare_experiment_id: str,
    validate_report_text: str,
    validate_experiment_id: str,
    validate_verdict: str,
    validate_checks: dict[str, Any],
) -> int:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO submissions
               (draft_id, selected_round_id, image_bytes, compare_report_text,
                compare_experiment_id, validate_report_text, validate_experiment_id,
                validate_verdict, validate_checks)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (
                draft_id,
                selected_round_id,
                image_bytes,
                compare_report_text,
                compare_experiment_id,
                validate_report_text,
                validate_experiment_id,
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


def get_submission_image(database_url: str, submission_id: int) -> bytes:
    with get_conn(database_url) as conn, conn.cursor() as cur:
        cur.execute("SELECT image_bytes FROM submissions WHERE id = %s", (submission_id,))
        return cur.fetchone()[0]


def decide_submission(database_url: str, submission_id: int, reviewer: str, approve: bool, notes: str) -> None:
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
