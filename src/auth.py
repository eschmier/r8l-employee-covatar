"""Minimal auth helpers.

Employees: identified by email only, no password (per the agreed design -
this is an internal tool; the email just scopes drafts/history to that
person). HR admins: username + bcrypt-hashed password, small fixed team.
"""
from __future__ import annotations

import re

import bcrypt

from . import db

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_valid_email(email: str) -> bool:
    return bool(EMAIL_RE.match(email.strip()))


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def verify_hr_login(database_url: str, username: str, password: str) -> dict | None:
    admin = db.get_hr_admin(database_url, username.strip())
    if not admin or not admin["active"]:
        return None
    if bcrypt.checkpw(password.encode("utf-8"), admin["password_hash"].encode("utf-8")):
        return admin
    return None


def seed_hr_admin(database_url: str, username: str, password: str, display_name: str) -> None:
    """Convenience one-off: run via `python -c` locally to create/update an
    HR admin account. Example:
        python -c "from src.auth import seed_hr_admin; seed_hr_admin('postgresql://...', 'jsmith', 'temp-pass-123', 'Jane Smith')"
    """
    db.create_hr_admin(database_url, username, hash_password(password), display_name)
