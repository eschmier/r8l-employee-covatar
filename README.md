# Employee Avatar Studio

A Streamlit app that lets employees generate, refine, and submit a custom
avatar (from their real headshot) for HR approval, with every
generate/compare/refine/validate step run through Rotational Endeavor
(`qa.guidelight.dev`), using the "Employee Avatar Generation Agent" built
there (agent id `01M8AF75TT82ZQSTVHPJDWZGQT`).

## How it works

1. **Employee** uploads a headshot + a background prompt -> Endeavor
   Task 2 ("Generate") produces the first avatar.
2. Employee can **refine** any number of times (Task 4 "Refine"), always
   against the same headshot. Uploading a *new* headshot clears the
   entire draft and starts over - this is enforced in the UI, not just a
   suggestion.
3. When happy, the employee clicks **"Use this as my final avatar"**,
   which runs two more Endeavor steps automatically:
   - Task 3 **"Compare"** - a style-compliance report (informational).
   - Task 5 **"Validate"** - a hard safety/IP gate (workplace-appropriate,
     no identity distortion/artifacts, no copyrighted IP). If this fails,
     the submission is blocked in the UI and the employee must refine or
     restart - it never reaches HR.
4. A passing avatar is stored as a **submission** and shows up in the
   **HR Admin** queue, where a small fixed team of HR reviewers (username
   + password) approves or rejects it, with full visibility into both
   the compare and validate reports.

## Auth: how Quarterdeck tokens are obtained

Endeavor expects a Quarterdeck bearer JWT, and Quarterdeck issues those
from an API key (a `client_id`/`client_secret` pair, created at
`auth.qa.guidelight.dev/apikeys` -> "Create API Key"). This is **not** a
standard OAuth2 `client_credentials` exchange:

- Quarterdeck's own OIDC discovery document
  (`/.well-known/openid-configuration`) advertises `token_endpoint` as
  `/v1/reauthenticate` - but that path actually requires a
  `refresh_token` (confirmed: `400 "missing refresh_token: this field is
  required"`). It's only for renewing a token you already have.
- The real initial-exchange endpoint, confirmed live (a bogus
  `client_id`/`client_secret` pair got a clean `401 "login failed, please
  check your credentials"` rather than a 404 or validation error), is:
  ```
  POST https://auth.qa.guidelight.dev/v1/authenticate
  {"client_id": "...", "client_secret": "..."}
  ```
  `src/endeavor_client.py`'s `QuarterdeckAuth` already targets this and
  is the default when `ENDEAVOR_CLIENT_ID`/`ENDEAVOR_CLIENT_SECRET` are
  set.
- **Still unverified**: the exact field names in a *successful* response
  (what the token and its expiry are called) - only the failure path was
  confirmed, since no real key was available while wiring this up.
  `QuarterdeckAuth._refresh` tries a few common field-name variants; if
  `scripts/smoke_test.py` fails with "no recognizable token field", print
  the raw response and adjust the field names there.

## API keys can't do everything - use a real user login instead (CONFIRMED FIX)

Confirmed live: an API-key-issued token works for creating test cases,
experiments, etc., but is **rejected for media creation** (i.e.
uploading an employee's headshot) with:
```
403 {"success":false,"error":"unsupported auth subject for media creation"}
```
This isn't a permissions setting to fix - Quarterdeck's own "API Keys"
admin page states "Permissions are not yet defined and are coming soon.
All API keys created now will have full permissions to access the API,"
yet the request is still rejected by auth *subject type* (`apikey` vs
`user`).

**Fix, confirmed working**: use a real Quarterdeck user account instead
of an API key - set `ENDEAVOR_USER_EMAIL`/`ENDEAVOR_USER_PASSWORD`.
`EndeavorClient.from_settings` prefers this mode automatically when both
are set (see `src/config.py`). Tested directly: a user-subject token
(obtained via `POST /v1/login`) successfully uploaded media
(`201 Created`), where the same call with an API-key token got the 403
above.

Two things to know about creating that account:
- Quarterdeck's "User Management" admin page is currently **broken**
  (blank page, no working destination) - create the account directly
  via the API instead: `POST /v1/users` with `{"email", "password",
  "name"}` (email + password required).
- A newly-created account needs **email verification** before
  `/v1/login` will work - until then you'll get `401 "please check your
  email to verify your account before logging in"`.

## Known open question (NOT fixed by the user-login workaround above)

`src/endeavor_client.py`'s `trigger_run()` is still unresolved - and
this is a *separate* problem from the media-creation one above, already
ruled out as having the same cause. Every attempt to flip an
experiment's status from `draft` to `active` via the documented
`PATCH`/`PUT` endpoints was rejected as read-only
(`422 "read-only status: this field cannot be modified by the user"`),
and the one endpoint that looked like a plausible trigger (`GET
/v2/experiments/{id}/status`) was rejected with `"this endpoint is only
available to user interface requests."` This was tested with **both**
auth subject types, including a real user-subject bearer token sent via
an explicit `Authorization` header (not a browser cookie) - status
stayed `"draft"` either way. So switching auth type, which fixed media
creation, does **not** fix this. The real trigger mechanism the
browser's "Run Experiment" button uses is still unknown. **The very
first thing to do once you have working credentials is run
`python -m scripts.smoke_test`** (see below) and watch whether
`trigger_run` succeeds - but expect it to keep failing until whoever
administers your Endeavor instance can explain the actual mechanism
(ask specifically: "how does a bearer-token client start an experiment
run programmatically?").

## Setup

1. **Python deps**: `pip install -r requirements.txt`
2. **Database**: create a Neon Postgres database, then run the migration:
   ```
   psql "$DATABASE_URL" -f migrations/001_init.sql
   ```
3. **Secrets**: copy `.streamlit/secrets.toml.example` to
   `.streamlit/secrets.toml` and fill in:
   - `ENDEAVOR_CLIENT_ID` / `ENDEAVOR_CLIENT_SECRET` - from an API key
     created at `auth.qa.guidelight.dev/apikeys` (preferred), OR
     `ENDEAVOR_TOKEN` - a static bearer token (simpler, expires)
   - `DATABASE_URL` - your Neon connection string
   - (the `ENDEAVOR_*_ID` values are already filled in with this app's
     agent/task ids - only change them if the Endeavor-side tasks are
     rebuilt under different ids)
4. **Seed an HR admin account** (one-time, per reviewer):
   ```
   python -c "from src.auth import seed_hr_admin; seed_hr_admin('<DATABASE_URL>', '<username>', '<temp-password>', '<Display Name>')"
   ```
5. **Smoke test**: `python -m scripts.smoke_test` - confirms auth works
   and checks the run-trigger open question above.
6. **Run locally**: `streamlit run app.py`

## Deploying on Streamlit Community Cloud

1. Push this repo to GitHub.
2. In Streamlit Community Cloud, create a new app pointing at `app.py` on
   your default branch.
3. In the app's **Settings -> Secrets**, paste the same keys from
   `.streamlit/secrets.toml.example` with real values (do **not** commit
   a real `secrets.toml` - it's gitignored).
4. Deploy. Share the employee-facing URL with staff and keep the HR
   admin credentials limited to the reviewer team.

## Repo layout

```
app.py                     entry point / landing page
pages/1_Employee.py        employee generate/refine/submit flow
pages/2_HR_Admin.py        HR review queue
src/config.py              reads secrets/env vars
src/endeavor_client.py      Endeavor REST API wrapper
src/pipeline.py            the 4 validated prompts/models, wired to Endeavor tasks
src/db.py                   Neon/Postgres access
src/auth.py                 employee email validation + HR bcrypt auth
migrations/001_init.sql     Postgres schema
```
