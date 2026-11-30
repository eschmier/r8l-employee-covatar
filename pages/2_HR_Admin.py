"""HR admin review queue. Username/password login (small fixed team).

First run: if the hr_admins table is empty, this page shows a one-time
"set up the first HR admin" form instead of a login form, so the very
first account can be created straight from the deployed app - no local
scripts, no hand-hashing a password, nothing to paste into Neon directly.
Once at least one account exists, this form never shows again; add
further reviewers the same way as that first one (log in, ask the first
admin to add you - see the note below the login form), or by rerunning
seed_hr_admin locally if you prefer.
"""
from __future__ import annotations

import streamlit as st

from src import db
from src.auth import hash_password, is_valid_email, verify_hr_login
from src.config import load_settings
from src.endeavor_client import EndeavorClient, EndeavorError
from src.pipeline import AvatarPipeline

st.set_page_config(page_title="HR Review", page_icon="🗂️")
st.title("HR review queue")

settings = load_settings()

if "hr_user" not in st.session_state:
    if db.count_hr_admins(settings.database_url) == 0:
        st.info("No HR admin accounts exist yet. Set up the first one below.")
        with st.form("first_admin_setup"):
            new_username = st.text_input("Choose a username")
            new_display_name = st.text_input("Your name")
            new_password = st.text_input("Choose a password", type="password")
            new_password_confirm = st.text_input("Confirm password", type="password")
            setup_submitted = st.form_submit_button("Create my HR admin account")
        if setup_submitted:
            if not new_username or not new_display_name or not new_password:
                st.error("All fields are required.")
            elif new_password != new_password_confirm:
                st.error("Passwords don't match.")
            elif len(new_password) < 8:
                st.error("Password should be at least 8 characters.")
            else:
                db.create_hr_admin(
                    settings.database_url, new_username.strip(), hash_password(new_password), new_display_name.strip()
                )
                st.success("Account created. Log in below.")
                st.rerun()
        st.stop()

    with st.form("login"):
        username = st.text_input("Username")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Log in")
    if submitted:
        admin = verify_hr_login(settings.database_url, username, password)
        if admin:
            st.session_state.hr_user = admin["username"]
            st.session_state.hr_display_name = admin["display_name"]
            st.rerun()
        else:
            st.error("Invalid username or password.")
    st.stop()

st.write(f"Logged in as **{st.session_state.hr_display_name}**")
if st.button("Log out"):
    del st.session_state["hr_user"]
    st.rerun()

with st.expander("Add another HR reviewer"):
    with st.form("add_admin"):
        add_username = st.text_input("Username")
        add_display_name = st.text_input("Name")
        add_password = st.text_input("Temporary password", type="password")
        add_submitted = st.form_submit_button("Add reviewer")
    if add_submitted:
        if not add_username or not add_display_name or not add_password:
            st.error("All fields are required.")
        elif len(add_password) < 8:
            st.error("Password should be at least 8 characters.")
        else:
            db.create_hr_admin(
                settings.database_url, add_username.strip(), hash_password(add_password), add_display_name.strip()
            )
            st.success(f"Added {add_display_name} ({add_username}). Share the temporary password with them directly.")

with st.expander("Refresh style book from library (Task 1)"):
    st.markdown(
        "Runs Task 1 (Extract style parameters) against every photo you "
        "upload here, and caches the result. Tasks 2-5 (generate/compare/"
        "refine/validate) read this cached style book for every employee "
        "request, so re-run this whenever the reference library changes."
    )
    current = db.get_style_book(settings.database_url)
    if current:
        with st.expander("Current cached style book"):
            st.text(current)
    else:
        st.info("No style book cached yet - employee requests are using a built-in fallback.")

    library_files = st.file_uploader(
        "Employee library photos (select all of them)",
        type=["jpg", "jpeg", "png"],
        accept_multiple_files=True,
        key="library_files",
    )
    if st.button("Refresh style book", disabled=not library_files):
        try:
            with st.spinner(f"Analyzing {len(library_files)} images via Endeavor..."):
                client = EndeavorClient.from_settings(settings)
                pipeline = AvatarPipeline(client, settings)
                images = [(f.getvalue(), f.type or "image/jpeg") for f in library_files]
                result = pipeline.extract_style_book(images)
                if not result.succeeded or not result.output_text:
                    st.error(f"Style extraction did not succeed (outcome: {result.outcome}).")
                else:
                    db.set_style_book(settings.database_url, result.output_text)
                    st.success("Style book refreshed and cached.")
                    st.rerun()
        except EndeavorError as e:
            st.error(f"Endeavor error: {e}")
        except Exception as e:
            st.error(f"Unexpected error: {e}")

st.divider()

pending = db.list_pending_submissions(settings.database_url)
if not pending:
    st.info("No pending submissions.")

for sub in pending:
    with st.container(border=True):
        st.subheader(f"{sub['employee_email']}  -  submission #{sub['id']}")
        image_bytes = db.get_submission_image(settings.database_url, sub["id"])
        st.image(image_bytes, width=300)

        verdict = sub["validate_verdict"]
        if verdict == "PUBLISH":
            st.success("Automated safety/IP check: PASS")
        else:
            st.warning("Automated safety/IP check: FAILED (this should not normally reach the queue)")

        with st.expander("Style compliance report"):
            st.text(sub["compare_report_text"] or "(none)")
        with st.expander("Safety / IP review report"):
            st.text(sub["validate_report_text"] or "(none)")

        notes = st.text_input("Notes (optional)", key=f"notes_{sub['id']}")
        c1, c2 = st.columns(2)
        with c1:
            if st.button("Approve", key=f"approve_{sub['id']}", type="primary"):
                db.decide_submission(settings.database_url, sub["id"], st.session_state.hr_user, True, notes)
                st.rerun()
        with c2:
            if st.button("Reject", key=f"reject_{sub['id']}"):
                db.decide_submission(settings.database_url, sub["id"], st.session_state.hr_user, False, notes)
                st.rerun()

st.divider()

# A permanent record of every decision ever made - status, reviewer, notes
# and timestamps are kept forever. The photo itself is only ever kept for
# whichever submission is the employee's current approved avatar (see
# decide_submission's pruning); a decided entry with no image left just
# shows the report instead, so this stays a complete history even though
# it isn't a complete photo archive.
st.subheader("Decision history")
decided = db.list_decided_submissions(settings.database_url)
if not decided:
    st.caption("No decisions recorded yet.")
for sub in decided:
    with st.container(border=True):
        header_cols = st.columns([3, 1])
        with header_cols[0]:
            st.write(f"**{sub['employee_email']}**  -  submission #{sub['id']}")
        with header_cols[1]:
            if sub["hr_status"] == "approved":
                st.success("Approved")
            else:
                st.error("Rejected")
        st.caption(
            f"Submitted {sub['submitted_at']:%b %d, %Y} - "
            f"decided {sub['decided_at']:%b %d, %Y} by {sub['hr_reviewer'] or '(unknown)'}"
        )
        if sub["has_image"]:
            st.image(db.get_submission_image(settings.database_url, sub["id"]), width=200)
        else:
            st.caption(
                "(photo no longer stored - this wasn't kept because it's "
                "not the employee's current approved avatar)"
            )
        if sub.get("hr_notes"):
            st.text(f"Notes: {sub['hr_notes']}")
