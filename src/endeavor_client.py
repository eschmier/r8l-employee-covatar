"""Thin wrapper around the Endeavor REST API.

CONFIRMED, WORKING ARCHITECTURE (replaces the old experiment/testcase/
trigger-run/poll approach entirely): every task in the
"Employee Avatar Generation Agent" has been deployed once as a release,
which exposes it at a stable "task execution" endpoint:

    POST https://{base_url}/api/{agent_slug}/{task_slug}

This "executes the latest deployed release" directly - one HTTP call in,
one result out. No experiment creation, no draft/active status flip, no
polling for a generation. This is what `invoke_task()` below calls, and
`pipeline.py` chains five of these calls together (the output image or
text of one step becomes the input of the next), per the project's
instruction to "chain together deployed task API endpoints."

Request shape (confirmed empirically against qa.guidelight.dev):

    {
      "context": "<free text>",       # OMIT this key entirely for a
                                        # task whose input_modality is
                                        # Image-only - including it (even
                                        # as "") makes Endeavor infer a
                                        # Text input and fail with
                                        # "input modality Text is not
                                        # supported by the task".
      "attachments": [
        {"content_type": "image/png", "data": "<base64-encoded bytes>"}
      ]
    }

Response shape - TWO possible forms depending on whether the task
produces an image:

  - Plain JSON (Content-Type: application/json) when the task's output
    is text only (e.g. the style-extraction and compare/validate tasks).
    Top-level keys include: usage, model, output (the text), mime_type,
    capabilities, actions, started, finished, outcome, Attachments.

  - multipart/form-data (Content-Type: multipart/form-data; boundary=...)
    when the task's output includes an image (generate/refine). Exactly
    two parts:
      - part name="output": the same JSON object as above, minus a
        top-level "output" text field (mime_type is "").
      - part name="image": raw binary image bytes, Content-Type
        application/octet-stream (NOT the real image mime type - that
        has to be read out of the "output" part's trace instead; see
        `_guess_output_image_content_type`). Empirically this is
        image/jpeg even when the *input* headshot was image/png -
        Endeavor's image model re-encodes to JPEG.

Auth: this endpoint uses the same `bearerAuth` scheme as every other
Endeavor v2 endpoint (confirmed against the OpenAPI spec), so the
existing QuarterdeckAuth / Authorization: Bearer flow below is reused
as-is. As with media creation, use the user-login auth mode (not an
API-key token) - that was the confirmed fix for a similar auth-subject
restriction elsewhere in this API, and the user-login mode is already
the default in config.py/from_settings.

AUTH NOTE: Quarterdeck (Rotational's shared auth service, which issues
the bearer JWTs Endeavor expects) does NOT use a standard OAuth2
client_credentials token endpoint. Confirmed directly against
auth.qa.guidelight.dev: its OIDC discovery document
(`/.well-known/openid-configuration`) advertises `token_endpoint` as
`/v1/reauthenticate`, but that path actually requires a `refresh_token`
- it's only for renewing a token you already have, not for the initial
exchange. The real initial-exchange endpoints are:

    POST https://auth.qa.guidelight.dev/v1/authenticate   (client_id/secret)
    POST https://auth.qa.guidelight.dev/v1/login           (email/password)

QuarterdeckAuth below supports both; `/v1/login` additionally requires
Origin/Referer headers (a CSRF/trusted-origin check) that a bare
server-to-server POST doesn't send automatically - `_refresh()` adds
them explicitly.
"""
from __future__ import annotations

import base64
import email
import email.policy
import json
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
      `403 "unsupported auth subject for media creation"`.
    - `email`/`password` (a real Quarterdeck user account) ->
      POST .../v1/login. CONFIRMED this produces a "user"-subject token
      that is not subject to the apikey restriction above, and is the
      preferred mode (see config.py).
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

        # CONFIRMED NEEDED for /v1/login: a bare server-to-server POST with
        # no Origin/Referer gets 403 "csrf verification failed for
        # request". A real browser attaches these automatically; `requests`
        # does not unless told to.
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
class Attachment:
    """One binary attachment to send to, or received from, a deployed
    task endpoint."""

    data: bytes
    content_type: str


@dataclass
class TaskExecutionResult:
    """Normalized result of invoking one deployed task endpoint."""

    outcome: str | None
    output_text: str | None
    output_image: bytes | None
    output_image_content_type: str | None
    usage: dict[str, Any] | None
    model: str | None
    raw: dict[str, Any]

    @property
    def succeeded(self) -> bool:
        return self.outcome == "succeeded"


def _guess_output_image_content_type(meta: dict[str, Any]) -> str:
    """The "image" multipart part always comes back as
    Content-Type: application/octet-stream, which doesn't tell us the
    real image format. The real mime type IS present, though, buried in
    the action trace's `generation_response` event. Falls back to
    image/jpeg (what every generate/refine call has produced so far)
    if that can't be found."""
    for action in meta.get("actions") or []:
        if action.get("type") != "generation_response":
            continue
        for att in action.get("attachments") or []:
            ct = att.get("content_type")
            if ct and ct.startswith("image/"):
                return ct
    return "image/jpeg"


def _parse_multipart_response(content_type: str, body: bytes) -> dict[str, bytes]:
    """Parses a multipart/form-data HTTP response body into
    {part_name: raw_bytes}, using the stdlib email parser (a standard
    trick: MIME multipart is MIME multipart whether it came from SMTP or
    HTTP - constructing a fake message with the right Content-Type
    header lets `email` do the boundary-splitting for us)."""
    header_bytes = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode()
    msg = email.message_from_bytes(header_bytes + body, policy=email.policy.default)
    parts: dict[str, bytes] = {}
    for part in msg.iter_parts():
        name = part.get_param("name", header="Content-Disposition")
        if name is None:
            continue
        payload = part.get_payload(decode=True)
        parts[name] = payload if payload is not None else b""
    return parts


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
        timeout = kwargs.pop("timeout", None) or self.timeout
        resp = self.session.request(method, self._url(path), timeout=timeout, **kwargs)
        if resp.status_code >= 400:
            raise EndeavorError(
                f"{method} {path} -> {resp.status_code}: {resp.text[:500]}"
            )
        return resp

    def self_test(self) -> dict[str, Any]:
        """Call this once at app startup to confirm the token is valid."""
        me = self._request("GET", "/v2/notifications")
        return {"token_valid": me.status_code == 200}

    # ---- deployed task execution (the whole pipeline runs through this) ---

    def invoke_task(
        self,
        agent_slug: str,
        task_slug: str,
        *,
        context: str | None = None,
        attachments: list[Attachment] | None = None,
        timeout: float | None = None,
    ) -> TaskExecutionResult:
        """Executes the latest deployed release of one task, in one HTTP
        call. This is the confirmed replacement for the old
        create-testcase/create-experiment/configure/attach/trigger/poll
        sequence - every task in this agent is already deployed, so this
        is all that's needed.

        `context` is free text (e.g. the background prompt, or a style
        book reference, or both concatenated). Pass None (not "") for a
        task whose input is image-only - CONFIRMED that even an empty
        string makes Endeavor infer a Text input and reject the call
        with "input modality Text is not supported by the task".
        """
        payload: dict[str, Any] = {}
        if context:
            payload["context"] = context
        if attachments:
            payload["attachments"] = [
                {
                    "content_type": att.content_type,
                    "data": base64.b64encode(att.data).decode("ascii"),
                }
                for att in attachments
            ]

        resp = self._request(
            "POST",
            f"/api/{agent_slug}/{task_slug}",
            json=payload,
            headers={"Content-Type": "application/json"},
            timeout=timeout or self.timeout,
        )

        content_type = resp.headers.get("Content-Type", "")
        if content_type.startswith("multipart/"):
            parts = _parse_multipart_response(content_type, resp.content)
            if "output" not in parts:
                raise EndeavorError(
                    f"POST /api/{agent_slug}/{task_slug} returned multipart data "
                    f"with no 'output' part (parts found: {list(parts)})"
                )
            meta = json.loads(parts["output"])
            image_bytes = parts.get("image")
            image_content_type = (
                _guess_output_image_content_type(meta) if image_bytes else None
            )
            return TaskExecutionResult(
                outcome=meta.get("outcome"),
                output_text=meta.get("output"),
                output_image=image_bytes,
                output_image_content_type=image_content_type,
                usage=meta.get("usage"),
                model=(meta.get("model") or {}).get("slug"),
                raw=meta,
            )

        meta = resp.json()
        return TaskExecutionResult(
            outcome=meta.get("outcome"),
            output_text=meta.get("output"),
            output_image=None,
            output_image_content_type=None,
            usage=meta.get("usage"),
            model=(meta.get("model") or {}).get("slug"),
            raw=meta,
        )

    # ---- media (still useful for permanently storing library reference
    # images / final published avatars - NOT needed for the per-request
    # attachments above, which are sent inline as base64) --------------

    def upload_media(self, name: str, content_type: str, file_bytes: bytes) -> str:
        """Uploads an image to Endeavor's media library. Returns the new
        media id. CONFIRMED this needs true multipart/form-data (not a
        JSON body with base64), and needs a user-subject bearer token
        (an apikey-subject token is rejected with
        `403 "unsupported auth subject for media creation"`)."""
        resp = self._request(
            "POST",
            "/v2/media",
            data={"name": name, "content_type": content_type},
            files={"file": (name, file_bytes, content_type)},
        )
        return resp.json()["id"]

    def download_media(self, media_id: str, filename: str) -> bytes:
        resp = self._request("GET", f"/v2/media/{media_id}/download/{filename}")
        return resp.content
