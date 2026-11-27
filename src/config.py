"""Central place to read configuration from Streamlit secrets (preferred)
or environment variables (fallback, useful for local scripts/tests that
don't run inside Streamlit).

Two ways to authenticate to Endeavor, picked automatically based on which
secrets are present:

1. Client-credentials (preferred): set ENDEAVOR_CLIENT_ID and
   ENDEAVOR_CLIENT_SECRET (an API key pair created in Quarterdeck's "API
   Keys" admin page at auth.qa.guidelight.dev/apikeys). The app exchanges
   these for a short-lived Quarterdeck JWT (via POST .../v1/authenticate -
   see the AUTH NOTE at the top of endeavor_client.py for how this
   endpoint was found) and refreshes it automatically. ENDEAVOR_TOKEN_URL
   and ENDEAVOR_AUDIENCE are optional overrides; the default token URL is
   correct for the qa.guidelight.dev instance.
2. Static token (fallback / quick local testing): set ENDEAVOR_TOKEN to
   a JWT you already have. Simpler, but it will expire and isn't the
   path Endeavor's docs recommend for service clients.
"""
from __future__ import annotations

import os
from dataclasses import dataclass


def _get(key: str, default: str | None = None) -> str | None:
    # Prefer Streamlit secrets when running inside a Streamlit app.
    try:
        import streamlit as st

        if key in st.secrets:
            return st.secrets[key]
    except Exception:
        pass
    return os.environ.get(key, default)


@dataclass(frozen=True)
class Settings:
    endeavor_base_url: str
    # Auth: exactly one of these two modes will be populated.
    endeavor_token: str | None            # static-token mode
    endeavor_client_id: str | None        # client-credentials mode
    endeavor_client_secret: str | None
    endeavor_token_url: str | None
    endeavor_audience: str | None
    agent_id: str
    task_generate_id: str
    task_compare_id: str
    task_refine_id: str
    task_validate_id: str
    database_url: str


def load_settings() -> Settings:
    base_url = _get("ENDEAVOR_BASE_URL", "https://qa.guidelight.dev")

    token = _get("ENDEAVOR_TOKEN")
    client_id = _get("ENDEAVOR_CLIENT_ID")
    client_secret = _get("ENDEAVOR_CLIENT_SECRET")
    token_url = _get("ENDEAVOR_TOKEN_URL", "https://auth.qa.guidelight.dev/v1/authenticate")
    audience = _get("ENDEAVOR_AUDIENCE")

    if not token and not (client_id and client_secret):
        raise RuntimeError(
            "No Endeavor credentials configured. Either set ENDEAVOR_TOKEN "
            "(a static JWT), or set ENDEAVOR_CLIENT_ID and ENDEAVOR_CLIENT_SECRET "
            "(client-credentials / Quarterdeck API key, preferred) in "
            ".streamlit/secrets.toml (local) or the app's Secrets panel "
            "(Streamlit Cloud)."
        )

    database_url = _get("DATABASE_URL")
    if not database_url:
        raise RuntimeError(
            "DATABASE_URL is not set. Add your Neon connection string to "
            ".streamlit/secrets.toml (local) or the app's Secrets panel."
        )

    return Settings(
        endeavor_base_url=base_url.rstrip("/"),
        endeavor_token=token,
        endeavor_client_id=client_id,
        endeavor_client_secret=client_secret,
        endeavor_token_url=token_url,
        endeavor_audience=audience,
        agent_id=_get("ENDEAVOR_AGENT_ID", "01M8AF75TT82ZQSTVHPJDWZGQT"),
        task_generate_id=_get("ENDEAVOR_TASK_GENERATE_ID", "01M8AF7Y91AFTQF23JCGDEK4KY"),
        task_compare_id=_get("ENDEAVOR_TASK_COMPARE_ID", "01M8F79X1FNB5Z16C7GXVQHMRS"),
        task_refine_id=_get("ENDEAVOR_TASK_REFINE_ID", "01M8AF7Y9KT1HHMASB7HKXW80V"),
        task_validate_id=_get("ENDEAVOR_TASK_VALIDATE_ID", "01M8F83371XPYQA6XCAQ8S5PV1"),
        database_url=database_url,
    )
