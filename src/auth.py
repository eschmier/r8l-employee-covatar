"""Auth helpers.

Employees: identified via a pluggable `EmployeeAuthProvider` (see below) -
`get_employee_auth_provider(settings)` returns the one `settings.
employee_auth_mode` selects. HR admins: username + bcrypt-hashed password,
small fixed team (unaffected by any of this - see verify_hr_login below).
"""
from __future__ import annotations

import base64
import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass

import bcrypt
import requests
import streamlit as st

from . import db

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def is_valid_email(email: str) -> bool:
    return bool(EMAIL_RE.match(email.strip()))


# ---- employee identity/auth (pluggable) ------------------------------------
#
# Two completely separate things both happen to involve Quarterdeck, and
# it's worth keeping them mentally distinct:
#   1. The SERVICE credential this app uses to call Endeavor on everyone's
#      behalf (see endeavor_client.py / config.py - ENDEAVOR_USER_EMAIL etc).
#      This never changes based on who's using the Streamlit app.
#   2. EMPLOYEE identity - "who is looking at this page right now" - which
#      is what this section is about. Today that's EmailOnlyAuthProvider
#      (a typed, unverified string). QuarterdeckAuthProvider below is a
#      real-login alternative, built but NOT wired on by default - see its
#      docstring for why.


@dataclass(frozen=True)
class EmployeeIdentity:
    email: str
    display_name: str | None = None


class EmployeeAuthProvider(ABC):
    """Implementations render whatever UI they need and return a verified
    `EmployeeIdentity` once one is available for this run, else None. All
    session-state persistence (remembering the identity across reruns) is
    the caller's job (see pages/1_Employee.py) - a provider is stateless
    and only knows how to produce an identity from this run's inputs."""

    @abstractmethod
    def render(self, key_prefix: str = "employee_auth") -> EmployeeIdentity | None:
        raise NotImplementedError


class EmailOnlyAuthProvider(EmployeeAuthProvider):
    """Today's behavior: a single text box, no verification at all. Scopes
    drafts/history to "whatever string was typed" - anyone who knows (or
    guesses) a colleague's email can see and act on their drafts and
    submission status. Acceptable only because this is treated as an
    internal tool; see QuarterdeckAuthProvider for the real fix."""

    def render(self, key_prefix: str = "employee_auth") -> EmployeeIdentity | None:
        email = st.text_input("Your work email", key=f"{key_prefix}_email")
        if not email or not is_valid_email(email):
            if email:
                st.error("Please enter a valid work email.")
            return None
        return EmployeeIdentity(email=email.strip())


class QuarterdeckAuthProvider(EmployeeAuthProvider):
    """Real login via Quarterdeck's POST /v1/login - built so the swap
    from EmailOnlyAuthProvider is just a config flip, but NOT safe to
    enable yet. Before setting EMPLOYEE_AUTH_MODE=quarterdeck, confirm:

    1. `login_url` points at a PRODUCTION Quarterdeck instance.
       `auth.qa.guidelight.dev` (this app's only instance so far) is a QA
       environment - every account on it so far (e.g. the edwin4 account
       used for Endeavor service auth) was created ad hoc via the raw API
       because the "User Management" admin page was broken. Real employee
       logins should not point at a QA instance.
    2. Quarterdeck actually supports onboarding an arbitrary company's
       whole employee population - self-service signup or, better, SSO/
       OIDC federation to the company's real IdP (Okta, Google Workspace,
       etc.) - rather than one-by-one admin-provisioned accounts, which is
       all that's been confirmed to work so far.
    3. It's acceptable for employee identity to live in Rotational's auth
       system rather than this app's own database - a data-ownership/
       vendor question worth a deliberate yes, not a default.

    This class authenticates the EMPLOYEE only - it does not touch, reuse,
    or replace the app's own Endeavor service credential (see the module
    docstring above). The bearer token /v1/login returns here is used
    once, synchronously, to confirm the login and read an email/name
    claim back out of it - it is NOT stored or used to call Endeavor.
    """

    def __init__(self, login_url: str, timeout: float = 15.0):
        if not login_url:
            raise ValueError(
                "QuarterdeckAuthProvider needs a login_url - set "
                "QUARTERDECK_EMPLOYEE_LOGIN_URL (see config.py). There is "
                "deliberately no default: see this class's docstring for "
                "why a QA instance shouldn't be used here."
            )
        self.login_url = login_url
        self.timeout = timeout

    def render(self, key_prefix: str = "employee_auth") -> EmployeeIdentity | None:
        with st.form(f"{key_prefix}_quarterdeck_login"):
            email = st.text_input("Work email")
            password = st.text_input("Password", type="password")
            submitted = st.form_submit_button("Log in")
        if not submitted:
            return None
        if not email or not password:
            st.error("Email and password are both required.")
            return None
        try:
            claims = self._login(email.strip(), password)
        except EmployeeLoginError as e:
            st.error(str(e))
            return None
        resolved_email = claims.get("email") or email.strip()
        display_name = claims.get("name") or claims.get("display_name")
        return EmployeeIdentity(email=resolved_email, display_name=display_name)

    def _login(self, email: str, password: str) -> dict:
        # Same CSRF-style requirement confirmed on this flow elsewhere in
        # the app (see endeavor_client.QuarterdeckAuth._refresh) - a bare
        # server-to-server POST needs explicit Origin/Referer or Quarterdeck
        # rejects it with 403 "csrf verification failed for request".
        origin = "/".join(self.login_url.split("/")[:3])
        resp = requests.post(
            self.login_url,
            json={"email": email, "password": password},
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": origin,
                "Referer": origin + "/login",
            },
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise EmployeeLoginError("Incorrect email or password.")
        data = resp.json()
        token = data.get("access_token") or data.get("token")
        claims: dict = {}
        if token:
            claims = _decode_jwt_claims_unverified(token)
        # Prefer an explicit user object in the response body if present,
        # falling back to whatever the JWT's own claims carry - UNCONFIRMED
        # which shape a real Quarterdeck /v1/login response actually uses;
        # verify this against a real instance before relying on it.
        user_obj = data.get("user") or {}
        return {**claims, **user_obj}


class EmployeeLoginError(RuntimeError):
    pass


def _decode_jwt_claims_unverified(token: str) -> dict:
    """Reads the payload segment of a JWT WITHOUT verifying its signature.
    Safe here only because we're not using the claims to authorize
    anything - just to read a display email/name immediately after a
    login call we ourselves just made over TLS. Never reuse this helper
    to make an authorization decision from a token obtained any other way."""
    try:
        payload_b64 = token.split(".")[1]
        padded = payload_b64 + "=" * (-len(payload_b64) % 4)
        return json.loads(base64.urlsafe_b64decode(padded))
    except Exception:
        return {}


def get_employee_auth_provider(settings) -> EmployeeAuthProvider:
    """Factory - returns whichever provider `settings.employee_auth_mode`
    selects. pages/1_Employee.py only ever talks to this, never to a
    concrete provider class, so changing the mode is a config change."""
    if settings.employee_auth_mode == "quarterdeck":
        return QuarterdeckAuthProvider(login_url=settings.quarterdeck_employee_login_url)
    return EmailOnlyAuthProvider()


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
