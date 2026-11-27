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

## Known open question

`src/endeavor_client.py`'s `trigger_run()` is the one piece that is
**unverified against a real bearer token**. While building this, every
attempt to flip an experiment's status from `draft` to `active` via the
documented `PATCH`/`PUT` endpoints was rejected as read-only, and the one
endpoint that looked like a plausible trigger (`GET
/v2/experiments/{id}/status`) explicitly rejected browser-session-cookie
calls with `"this endpoint is only available to user interface
requests."` Endeavor's own OpenAPI spec says bearer-token requests are
exempt from that specific check (it's aimed at browser-origin
verification, not API clients) - so this may simply work once a real
`ENDEAVOR_TOKEN` is plugged in. **The very first thing to do once you have
a token is run `python -m scripts.smoke_test` (see below) and watch
whether `trigger_run` succeeds.** If it still fails with the same "UI
only" message even with a real bearer token, that's a question for
whoever administers your Endeavor instance: "how does a service-account /
bearer-token client start an experiment run programmatically?"

## Setup

1. **Python deps**: `pip install -r requirements.txt`
2. **Database**: create a Neon Postgres database, then run the migration:
   ```
   psql "$DATABASE_URL" -f migrations/001_init.sql
   ```
3. **Secrets**: copy `.streamlit/secrets.toml.example` to
   `.streamlit/secrets.toml` and fill in:
   - `ENDEAVOR_TOKEN` - a bearer token for `qa.guidelight.dev`
   - `DATABASE_URL` - your Neon connection string
   - (the `ENDEAVOR_*_ID` values are already filled in with this app's
     agent/task ids - only change them if the Endeavor-side tasks are
     rebuilt under different ids)
4. **Seed an HR admin account** (one-time, per reviewer):
   ```
   python -c "from src.auth import seed_hr_admin; seed_hr_admin('<DATABASE_URL>', '<username>', '<temp-password>', '<Display Name>')"
   ```
5. **Run locally**: `streamlit run app.py`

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
