"""HR admin review queue. Username/password login (small fixed team)."""
from __future__ import annotations

import streamlit as st

from src import db
from src.auth import verify_hr_login
from src.config import load_settings

st.set_page_config(page_title="HR Review", page_icon="🗂️")
st.title("HR review queue")

settings = load_settings()

if "hr_user" not in st.session_state:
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
