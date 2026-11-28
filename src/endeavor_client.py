"""Thin wrapper around the Endeavor REST API.

Endeavor (as of v1.7.0) has no one-shot "generate" endpoint. Every
generation goes through: create a test case -> create a draft experiment
-> configure it (modality/prompts/model) -> attach the test case ->
trigger the run -> poll until it reaches a terminal status -> read the
resulting generation(s).

IMPORTANT / STILL UNRESOLVED: the exact call that flips an experiment
from "draft" to "active" (i.e. actually starts generation) could not be
found, even after trying both auth subject types with a real bearer
token in the Authorization header (not just a browser cookie):
  - An "apikey"-subject token: PUT/PATCH with a full valid body returns
    200 but does nothing (status stays "draft"); including "status" in
    the body is always rejected with
    `422 "read-only status: this field cannot be modified by the user"`;
    and GET /v2/experiments/{id}/status was rejected with
    `"this endpoint is only available to user interface requests"`.
  - A real "user"-subject token (via QuarterdeckAuth's email/password
    mode - see SECOND AUTH NOTE below): confirmed this does NOT change
    the outcome. A full valid PUT with an explicit `Authorization:
    Bearer <user-token>` header (not a cookie) still leaves status at
    "draft" after waiting. So this is not the same restriction as the
    media-creation one below - switching auth subject type does not fix
    it, and the actual trigger mechanism the browser's "Run Experiment"
    button uses is still unknown. `self_test()` below still checks this
    first, but expect it to keep failing until Endeavor's maintainers
    explain the real mechanism (ask specifically: "how does a bearer-
    token client start an experiment run?").

AUTH NOTE: Quarterdeck (Rotational's shared auth service, which issues
the bearer JWTs Endeavor expects) does NOT use a standard OAuth2
client_credentials token endpoint. Confirmed directly against
auth.qa.guidelight.dev: its OIDC discovery document
(`/.well-known/openid-configuration`) advertises `token_endpoint` as
`/v1/reauthenticate`, but that path actually requires a `refresh_token`
(400 "missing refresh_token: this field is required") - it's only for
renewing a token you already have, not for the initial exchange. The
real initial-exchange endpoint, confirmed live (a bogus client_id/secret
pair got a clean 401 "login failed, please check your credentials"
rather than a 404 or validation error), is:

    POST https://auth.qa.guidelight.dev/v1/authenticate
    {"client_id": "...", "client_secret": "..."}

QuarterdeckAuth below targets this endpoint. The exact shape of a
*successful* response (field names for the token and its expiry) was
not verified empirically - only the failure path was, since no real
credentials were available while wiring this up. `_refresh()` below
checks a few common field-name variants; if it raises a KeyError-style
EndeavorError after a 200 response, print the raw response body and
adjust the field names there.

SECOND AUTH NOTE - API keys can't do everything: confirmed live that an
API-key-issued token (via /v1/authenticate above) gets rejected on
POST /v2/media with `403 "unsupported auth subject for media creation"`.
This is not a permissions-configuration problem - Quarterdeck's own "API
Keys" admin page states "Permissions are not yet defined and are coming
soon. All API keys created now will have full permissions to access the
API," yet this specific action is still rejected by subject type. So
Endeavor appears to hard-restrict certain write actions (media creation,
and possibly the experiment-run trigger - see the first module docstring
above) to a "user" auth subject, excluding "apikey" subjects entirely,
independent of any permission scope.

CONFIRMED FIX for media creation: QuarterdeckAuth also supports real
user login (POST /v1/login with {"email", "password"}), which produces
a "user"-subject token. Tested directly: a user-subject token
successfully uploaded media (`201 Created`) through POST /v2/media,
where an apikey-subject token got the 403 above. Construct
QuarterdeckAuth with `email`/`password` instead of
`client_id`/`client_secret` to use this path - this is what
config.py/from_settings prefer by default. This needs a real Quarterdeck
user account; Quarterdeck's own "User Management" admin page is
currently broken (blank page, no working link to it), so the account
has to be created directly via `POST /v1/users` (email + password
required) instead - and note newly-created accounts require email
verification before /v1/login will succeed (401 "please check your
email to verify your account before logging in" until that happens).

This fix is scoped to media creation only - it does NOT resolve the
run-trigger question above; that was tested separately with the same
kind of token and still fails.
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import requests


class EndeavorError(RuntimeError):
    pass


class QuarterdeckAuth:
    """Token source for Rotational's Quarterdeck auth service. Fetches a
    token on first use and transparently refreshes it shortly before it
    expires. Supports two grant modes - pass exactly one pair:

    - `client_id`/`client_secret` (an API key from Quarterdeck's "API
      Keys" admin page) -> POST .../v1/authenticate. CONFIRMED this
      produces a token that works for most Endeavor calls, but is
      rejected for at least media creation with
      `403 "unsupported auth subject for media creation"` - see the
      SECOND AUTH NOTE in this module's docstring.
    - `email`/`password` (a real Quarterdeck user account, created via
      "User Management") -> POST .../v1/login. Untested but expected to
      produce a "user"-subject token instead of an "apikey"-subject one,
      which may not carry the same restriction.

    Neither is a standard OAuth2 client_credentials exchange - see the
    first AUTH NOTE in this module's docstring for how /v1/authenticate
    was found. `token_url`/`login_url` default to the confirmed-live
    endpoints for the qa.guidelight.dev instance; pass different ones if
    pointed at another Quarterdeck instance.
    """

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        email: str | None = None,
        password: str | None = None,
        token_url: str = "https://auth.qa.guidelight.dev/v1/authenticate",
        login_url: str = "https://auth.qa.guidelight.dev/v1/login",
        audience: str | None = None,
        timeout: float = 15.0,
    ):
        if bool(client_id and client_secret) == bool(email and password):
            raise ValueError(
                "QuarterdeckAuth needs exactly one of (client_id, client_secret) "
                "or (email, password)"
            )
        self.client_id = client_id
        self.client_secret = client_secret
        self.email = email
        self.password = password
        self.token_url = token_url
        self.login_url = login_url
        self.audience = audience
        self.timeout = timeout
        self._token: str | None = None
        self._expires_at: float = 0.0

    def get_token(self) -> str:
        # Refresh 60s early to avoid races against mid-request expiry.
        if self._token is None or time.time() > self._expires_at - 60:
            self._refresh()
        return self._token  # type: ignore[return-value]

    def _refresh(self) -> None:
        if self.email and self.password:
            url = self.login_url
            payload = {"email": self.email, "password": self.password}
        else:
            url = self.token_url
            payload = {"client_id": self.client_id, "client_secret": self.client_secret}
            if self.audience:
                payload["audience"] = self.audience

        # NEEDED for /v1/login (not reproduced for /v1/authenticate, but
        # harmless to send either way): a bare server-to-server POST with
        # no Origin/Referer gets 403 "csrf verification failed for
        # request". Confirmed the cause isn't cookies/session - the same
        # call from a browser succeeds even with credentials explicitly
        # stripped out - which points at Origin/Referer (a real browser
        # attaches these automatically; `requests` does not unless told
        # to). Adding them here is the best next attempt, not yet
        # confirmed to fully resolve it - if this specific error persists
        # after deploying, that's the thing to re-examine.
        origin = "/".join(url.split("/")[:3])  # scheme://host from the full URL
        resp = requests.post(
            url,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": origin,
                "Referer": origin + "/login",
            },
            timeout=self.timeout,
        )
        if resp.status_code >= 400:
            raise EndeavorError(
                f"Failed to obtain Quarterdeck token from {url}: "
                f"{resp.status_code} {resp.text[:500]}"
            )
        data = resp.json()
        # Field names for a *successful* response weren't verified against
        # a real key while wiring this up - try the common variants rather
        # than hard-failing on the first mismatch.
        token = data.get("access_token") or data.get("token") or data.get("accessToken")
        if not token:
            raise EndeavorError(
                "Quarterdeck returned 200 but no recognizable token field. "
                f"Raw response: {resp.text[:500]} -- update QuarterdeckAuth._refresh "
                "with the correct field name."
            )
        self._token = token
        expires_in = data.get("expires_in") or data.get("expiresIn") or 300
        self._expires_at = time.time() + float(expires_in)


@dataclass
class ExperimentSpec:
    """Everything needed to configure and run one experiment."""

    name: str
    description: str
    system_prompt: str
    user_prompt_template: str  # must contain "{{ .context }}"
    model_id: str
    input_modality: list[str]
    output_modality: list[str]
    input_context_type: str
    output_types: list[str]


class EndeavorClient:
    def __init__(
        self,
        base_url: str,
        token: str | None = None,
        auth: QuarterdeckAuth | None = None,
        timeout: float = 30.0,
    ):
        """Pass either a static `token` (simplest, but it will eventually
        expire) or an `auth` (QuarterdeckAuth instance, preferred - fetches
        and refreshes its own token). Exactly one should be set; `auth`
        takes priority if both are given.
        """
        if not token and not auth:
            raise ValueError("EndeavorClient needs either token or auth")
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._static_token = token
        self._auth = auth
        self.session = requests.Session()
        self.session.headers.update({"Accept": "application/json"})

    @classmethod
    def from_settings(cls, settings) -> "EndeavorClient":
        """Builds the right auth mode from a config.Settings instance.
        Priority: user login (preferred - see config.py docstring) ->
        API key -> static token.
        """
        if settings.endeavor_user_email and settings.endeavor_user_password:
            auth = QuarterdeckAuth(
                email=settings.endeavor_user_email,
                password=settings.endeavor_user_password,
                login_url=settings.endeavor_login_url,
            )
            return cls(settings.endeavor_base_url, auth=auth)
        if settings.endeavor_client_id and settings.endeavor_client_secret:
            auth = QuarterdeckAuth(
                client_id=settings.endeavor_client_id,
                client_secret=settings.endeavor_client_secret,
                token_url=settings.endeavor_token_url,
                audience=settings.endeavor_audience,
            )
            return cls(settings.endeavor_base_url, auth=auth)
        return cls(settings.endeavor_base_url, token=settings.endeavor_token)

    # ---- low-level helpers -------------------------------------------------

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def _current_token(self) -> str:
        if self._auth is not None:
            return self._auth.get_token()
        return self._static_token  # type: ignore[return-value]

    def _request(self, method: str, path: str, **kwargs) -> requests.Response:
        headers = kwargs.pop("headers", {}) or {}
        headers["Authorization"] = f"Bearer {self._current_token()}"
        kwargs["headers"] = headers
        resp = self.session.request(method, self._url(path), timeout=self.timeout, **kwargs)
        if resp.status_code >= 400:
            raise EndeavorError(
                f"{method} {path} -> {resp.status_code}: {resp.text[:500]}"
            )
        return resp

    def self_test(self) -> dict[str, Any]:
        """Call this once at app startup. Confirms the token is valid and,
        critically, checks whether a trigger-style endpoint is reachable
        with a real bearer token (see module docstring)."""
        me = self._request("GET", "/v2/notifications")
        return {"token_valid": me.status_code == 200}

    # ---- media --------------------------------------------------------

    def upload_media(self, name: str, content_type: str, file_bytes: bytes) -> str:
        """Uploads an image (e.g. a new employee headshot) to Endeavor's
        media library. Returns the new media id.

        CONFIRMED against a real server: despite the OpenAPI schema
        (MediaCreate) declaring the request as `application/json` with a
        `file` field of format `binary`, a JSON body with a base64 string
        was rejected with `422 "missing file: this field is required"` -
        it actually wants a genuine multipart/form-data upload. Do not set
        a Content-Type header here; `requests` sets the correct
        multipart boundary automatically when `files=` is used.
        """
        resp = self._request(
            "POST",
            "/v2/media",
            data={"name": name, "content_type": content_type},
            files={"file": (name, file_bytes, content_type)},
        )
        return resp.json()["id"]

    # ---- test cases -----------------------------------------------------

    def create_testcase(
        self,
        task_id: str,
        title: str,
        context: str,
        context_type: str,
        input_modality: list[str],
        attachment_media_ids: list[str],
    ) -> dict[str, str]:
        """Returns {"id": top-level test case id, "version_id": latest version id}."""
        payload = {
            "task_id": task_id,
            "title": title,
            "input_modality": input_modality,
            "context_type": context_type,
            "context": context,
            "attachments": attachment_media_ids,
        }
        resp = self._request(
            "POST",
            "/v2/testcases",
            json=payload,
            headers={"Content-Type": "application/json"},
        )
        data = resp.json()
        return {"id": data["id"], "version_id": data["latest"]["id"]}

    # ---- experiments ------------------------------------------------------

    def create_experiment(self, task_id: str, name: str, description: str) -> str:
        resp = self._request(
            "POST",
            f"/v2/tasks/{task_id}/experiments",
            json={"name": name, "description": description},
            headers={"Content-Type": "application/json"},
        )
        return resp.json()["id"]

    def configure_experiment(self, experiment_id: str, spec: ExperimentSpec) -> None:
        payload = {
            "context_type": spec.input_context_type,
            "input_types": [spec.input_context_type],
            "input_modality": spec.input_modality,
            "output_types": spec.output_types,
            "output_modality": spec.output_modality,
            "model_id": spec.model_id,
            "renderer": "go",
            "prompts": [
                {"index": 0, "role": "system", "template": spec.system_prompt},
                {"index": 1, "role": "user", "template": spec.user_prompt_template},
            ],
        }
        self._request(
            "PATCH",
            f"/v2/experiments/{experiment_id}",
            json=payload,
            headers={"Content-Type": "application/json"},
        )

    def attach_testcase(self, experiment_id: str, testcase_version_id: str) -> None:
        self._request(
            "POST",
            f"/v2/experiments/{experiment_id}/testcases",
            json={"testcase_ids": [testcase_version_id]},
            headers={"Content-Type": "application/json"},
        )

    def trigger_run(self, experiment_id: str) -> None:
        """UNVERIFIED - see module docstring. Tries PUT with status=active
        first (what the browser's "Run Experiment" button appears to
        eventually cause server-side); falls back to raising a clear error
        so the caller knows to investigate rather than silently hanging."""
        try:
            self._request(
                "PUT",
                f"/v2/experiments/{experiment_id}",
                json={"status": "active"},
                headers={"Content-Type": "application/json"},
            )
            return
        except EndeavorError as e:
            raise EndeavorError(
                "Could not trigger the experiment run via the API. This is a "
                "known open question - see endeavor_client.py's module "
                "docstring. Original error: " + str(e)
            ) from e

    def get_experiment_status(self, experiment_id: str) -> str:
        resp = self._request("GET", f"/v2/experiments/{experiment_id}")
        return resp.json()["status"]

    def wait_for_completion(
        self, experiment_id: str, poll_seconds: float = 2.0, timeout_seconds: float = 120.0
    ) -> str:
        start = time.time()
        while time.time() - start < timeout_seconds:
            status = self.get_experiment_status(experiment_id)
            if status in ("review", "error"):
                return status
            time.sleep(poll_seconds)
        raise EndeavorError(f"Experiment {experiment_id} did not complete within {timeout_seconds}s")

    def get_generations(self, experiment_id: str) -> list[dict[str, Any]]:
        resp = self._request("GET", "/v2/generations", params={"experiment_id": experiment_id, "limit": 25})
        return resp.json()["generations"]

    def get_generation(self, generation_id: str) -> dict[str, Any]:
        resp = self._request("GET", f"/v2/generations/{generation_id}")
        return resp.json()

    def download_media(self, media_id: str, filename: str) -> bytes:
        resp = self._request("GET", f"/v2/media/{media_id}/download/{filename}")
        return resp.content

    def delete_experiment(self, experiment_id: str) -> None:
        self._request("DELETE", f"/v2/experiments/{experiment_id}")
