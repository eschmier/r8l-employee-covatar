# Employee Avatar Studio

A Streamlit app that lets employees generate, refine, and submit a custom
avatar (from their real headshot) for HR approval. Every generate/
compare/refine/validate step runs through Rotational Endeavor
(`qa.guidelight.dev`), using the "Employee Avatar Generation Agent" built
there (slug `employee-avatar-generation-agent`).

## How it works - chained deployed-task endpoints (confirmed working)

Endeavor has a "deploy once, invoke repeatedly" mechanism: each of the
agent's 5 tasks has been deployed as a release, which exposes it at a
stable, stateless endpoint:

```
POST https://qa.guidelight.dev/api/{agent_slug}/{task_slug}
```

Each call executes the latest deployed release in one HTTP round trip -
no experiment creation, no draft/active status flip, no polling for a
generation. `src/endeavor_client.py`'s `EndeavorClient.invoke_task()`
wraps this, and `src/pipeline.py`'s `AvatarPipeline` chains the 5 tasks
together so each step's output (image or text) becomes the next step's
input:

| Step | Task slug | Input | Output |
|---|---|---|---|
| T1 Extract style | `extract-style-parameters-from-the-current-employee-library` | library photos (image only) | style book (text) |
| T2 Generate | `generate-initial-employee-avatar` | headshot + text (prompt + style book) | avatar (image) |
| T3 Compare | `compare-avatar-against-library-standards` | avatar + text (style book) | comparison notes (text) |
| T4 Refine | `refine-avatar-for-final-output` | avatar + text (style book + notes) | refined avatar (image) |
| T5 Validate | `validate-avatar-for-safe-and-appropriate-use` | avatar + text | PUBLISH / DO NOT PUBLISH verdict (text) |

App flow:

1. An employee with no current approved avatar goes straight to uploading a
   headshot + a background prompt -> **T2 Generate** produces the first
   avatar. An employee who already has a live, approved avatar instead
   sees a choice: **"Refine my current avatar"** (seeds a new draft
   directly from that avatar and its original background prompt, no
   re-upload needed - `db.get_live_avatar` / `start_draft_from_live_avatar`
   in `pages/1_Employee.py`) or **"Start fresh with a new headshot"** (the
   upload flow above).
2. Employee can **refine** any number of times (**T4 Refine**), always
   against the same headshot/avatar. Uploading a *new* headshot clears the
   entire draft and starts over - enforced in the UI.
3. When happy, the employee clicks **"Check compliance"** - separate from
   submitting, so they can see exactly why something would or wouldn't
   pass before it goes anywhere near HR. This chains three more calls,
   each one's output feeding the next: **T3 Compare** (style-compliance
   notes) -> **T4 Refine** (one more pass addressing those notes) ->
   **T5 Validate** (a hard safety/IP gate: workplace-appropriate, no
   identity distortion/artifacts, no copyrighted IP). Both reports are
   shown either way, pass or fail.
4. **"Submit to HR"** is a distinct button, only enabled once a compliance
   check on file matches the avatar currently shown AND passed. A check
   is tied to the exact round it ran against (`draft_compliance.round_id`
   in `pages/1_Employee.py`) - any further refinement invalidates it and
   Submit disables again until it's re-checked. This makes staleness
   structurally impossible rather than something re-verified at submit
   time (no second, redundant Validate call).
5. A passing, submitted avatar is stored as a **submission** and shows up in the
   **HR Admin** queue, where a small fixed team of HR reviewers (username
   + password) approves or rejects it, with full visibility into both
   the compare and validate reports. Every decision is kept permanently
   in a **Decision history** section below the queue (status, reviewer,
   notes, timestamps) - but the photo itself is only ever kept for
   whichever submission is the employee's current live, approved avatar:
   approving one clears the image off every other submission from that
   employee, and rejecting one clears its own image immediately. The
   history entry still shows up either way, just without a photo once
   it's been pruned.
6. **T1 Extract style** is *not* run per employee request - it processes
   the whole photo library in one call, so it's expensive/slow and only
   needs re-running when the library changes. HR Admin has a "Refresh
   style book from library" control that runs it on demand and caches
   the result (`style_book_cache` table); T2/T3/T4 all read that cached
   value as part of their input.
7. An employee's **status is read from the database on every page load**,
   not from `st.session_state` - so closing the tab, coming back later, or
   opening the app on a different device still shows their current live
   (approved) avatar and the status of their most recent submission
   (pending / approved / rejected, with HR's notes if rejected). Only the
   *active* generate/refine loop for a draft that hasn't been submitted
   yet is session-only (see `pages/1_Employee.py`'s module docstring).
   Resubmitting never silently replaces a live avatar - every new
   submission goes through HR approval before it can become the live one.

## Employee identity (pluggable - see src/auth.py)

Employees are identified via an `EmployeeAuthProvider` interface, not a
hardcoded text box, so swapping the auth mechanism later doesn't require
touching `pages/1_Employee.py`:

- **`EmailOnlyAuthProvider`** (default, `EMPLOYEE_AUTH_MODE=email_only`) -
  today's behavior: a typed email, **not verified at all**. It's enough to
  scope drafts/history to "whatever string was typed," but anyone who
  knows (or guesses) a colleague's email can see and act on their drafts
  and submission status. Treat this as an internal-tool tradeoff, not a
  real security boundary.
- **`QuarterdeckAuthProvider`** (`EMPLOYEE_AUTH_MODE=quarterdeck`) - a real
  login via Quarterdeck's `POST /v1/login`, built but **not safe to turn
  on yet**. Before enabling it:
  1. Point `QUARTERDECK_EMPLOYEE_LOGIN_URL` at a **production** Quarterdeck
     instance - `auth.qa.guidelight.dev` is QA, and every account on it so
     far was hand-provisioned via the raw API because the admin UI for
     creating users is broken. Don't put real employee logins on a QA
     service.
  2. Confirm with Rotational that Quarterdeck can actually onboard an
     arbitrary company's whole employee population - self-service signup,
     or (better) SSO/OIDC federation to your real IdP - rather than
     one-by-one admin-provisioned accounts, which is all that's been
     confirmed to work so far.
  3. Decide, deliberately, whether it's acceptable for employee identity to
     live in Rotational's auth system rather than this app's own database.

  This provider only authenticates the *employee* - it's unrelated to and
  doesn't touch the *service* credential this app already uses to call
  Endeavor on everyone's behalf (`ENDEAVOR_USER_EMAIL`/`_PASSWORD` etc. in
  config.py). Those stay as they are no matter which employee-auth mode is
  active.

## Request/response shape (confirmed empirically against qa.guidelight.dev)

Request body:
```json
{
  "context": "free text - OMIT this key entirely for an image-only task",
  "attachments": [
    {"content_type": "image/png", "data": "<base64-encoded bytes>"}
  ]
}
```
Including `"context"` (even as `""`) on a task whose input is Image-only
makes Endeavor infer a Text input and reject the call with `"input
modality Text is not supported by the task"` - so `invoke_task()` only
adds the key when `context` is truthy.

Response is **either**:
- plain JSON (`Content-Type: application/json`) when the task's output is
  text only - top-level keys include `usage`, `model`, `output` (the
  text), `outcome`, etc.
- `multipart/form-data` when the output includes an image - exactly two
  parts: `output` (the same JSON, minus a top-level text `output` field)
  and `image` (raw binary bytes, `Content-Type: application/octet-stream`
  regardless of the real format - the actual mime type has to be read out
  of the JSON part's action trace; empirically it's always `image/jpeg`
  even when the *input* was `image/png`, since Endeavor's image model
  re-encodes). `endeavor_client._parse_multipart_response` handles this
  with the stdlib `email` parser.

Auth is the same `bearerAuth` scheme as every other Endeavor v2 endpoint
(confirmed against the OpenAPI spec) - see the auth section below.

## Auth: how Quarterdeck tokens are obtained

Endeavor expects a Quarterdeck bearer JWT. This is **not** a standard
OAuth2 `client_credentials` exchange - Quarterdeck's OIDC discovery
document advertises `/v1/reauthenticate` as the token endpoint, but that
path actually requires a `refresh_token` (it's for renewing a token you
already have, not the initial exchange). The real initial-exchange
endpoints, both confirmed live:

```
POST https://auth.qa.guidelight.dev/v1/authenticate   {"client_id", "client_secret"}
POST https://auth.qa.guidelight.dev/v1/login          {"email", "password"}
```

`src/endeavor_client.py`'s `QuarterdeckAuth` supports both.

## Use a real user login, not an API key (CONFIRMED FIX)

An API-key-issued token (`/v1/authenticate`) works for most calls but is
**rejected for media creation** with `403 "unsupported auth subject for
media creation"` - Endeavor hard-restricts some actions to a `user` auth
subject, independent of any permission scope (confirmed: Quarterdeck's
own "API Keys" page says all keys get full permissions, yet this is still
rejected by subject type).

**Fix, confirmed working**: use a real Quarterdeck user account instead -
set `ENDEAVOR_USER_EMAIL`/`ENDEAVOR_USER_PASSWORD`.
`EndeavorClient.from_settings` prefers this mode automatically (see
`src/config.py`). A user-subject token (via `POST /v1/login`) uploads
media successfully (`201 Created`) where an API-key token gets the 403
above, and the same mode is used for the task-execution calls throughout
this app.

Two things to know about creating that account:
- Quarterdeck's "User Management" admin page can be broken in some
  instances (blank page) - if so, create the account directly via the
  API instead: `POST /v1/users` with `{"email", "password", "name"}`.
- A newly-created account needs **email verification** before
  `/v1/login` will work.
- `/v1/login` additionally requires `Origin`/`Referer` headers (a CSRF/
  trusted-origin check) that a bare server-to-server POST doesn't send
  automatically - `QuarterdeckAuth._refresh` adds them explicitly.

## Setup

1. **Python deps**: `pip install -r requirements.txt`
2. **Database**: create a Neon Postgres database, then run all three
   migrations in order:
   ```
   psql "$DATABASE_URL" -f migrations/001_init.sql
   psql "$DATABASE_URL" -f migrations/002_deployed_task_pipeline.sql
   psql "$DATABASE_URL" -f migrations/003_prune_decided_images.sql
   psql "$DATABASE_URL" -f migrations/004_resume_from_approved_avatar.sql
   ```
3. **Secrets**: copy `.streamlit/secrets.toml.example` to
   `.streamlit/secrets.toml` and fill in:
   - `ENDEAVOR_USER_EMAIL` / `ENDEAVOR_USER_PASSWORD` (preferred - see
     above), OR `ENDEAVOR_CLIENT_ID` / `ENDEAVOR_CLIENT_SECRET`, OR
     `ENDEAVOR_TOKEN`
   - `DATABASE_URL` - your Neon connection string
   - the `ENDEAVOR_AGENT_SLUG` / `ENDEAVOR_TASK_*_SLUG` values already
     default to this app's deployed agent/tasks - only set them if the
     Endeavor-side tasks are rebuilt under different slugs
4. **Seed an HR admin account** (one-time, per reviewer) - or just open
   the HR Admin page once deployed, which offers a one-time self-service
   setup form if no admin account exists yet:
   ```
   python -c "from src.auth import seed_hr_admin; seed_hr_admin('<DATABASE_URL>', '<username>', '<temp-password>', '<Display Name>')"
   ```
5. **Smoke test**: `python -m scripts.smoke_test` - confirms auth works
   and that the deployed Generate task can actually be invoked end to end.
6. **Run locally**: `streamlit run app.py`
7. **Seed the style book** (HR Admin page -> "Refresh style book from
   library", upload the employee photo library) before the first real
   employee request - otherwise Generate/Compare/Refine fall back to a
   generic built-in style book baked into `pages/1_Employee.py`.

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
app.py                                   entry point / landing page
pages/1_Employee.py                      employee generate/refine/submit flow
pages/2_HR_Admin.py                      HR review queue + style book refresh
src/config.py                            reads secrets/env vars
src/endeavor_client.py                   Endeavor REST API wrapper (invoke_task = the whole pipeline mechanism)
src/pipeline.py                          chains the 5 deployed tasks together
src/db.py                                Neon/Postgres access
src/auth.py                              employee email validation + HR bcrypt auth
migrations/001_init.sql                  Postgres schema
migrations/002_deployed_task_pipeline.sql  schema changes for the deployed-task architecture
migrations/003_prune_decided_images.sql  lets image_bytes be NULL (only the live approved avatar's photo is kept)
migrations/004_resume_from_approved_avatar.sql  persists background_prompt + image_content_type, for resuming from a live avatar
```
