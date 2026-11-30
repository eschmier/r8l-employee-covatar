"""Employee flow: upload headshot -> generate -> refine (N rounds, with a
gallery to look back at and reselect any earlier version) -> select
final -> auto compare+refine+validate -> submit to HR.

Every generation/refine/compare/validate call below goes through one of
the 5 deployed Endeavor task endpoints, chained together: the "Use this
as my final avatar" step explicitly re-runs Compare -> Refine -> Validate
using the CURRENT avatar as input, so each call's output attachment/text
feeds directly into the next call's input - see src/pipeline.py.

Session/cache rule for an IN-PROGRESS draft: the active generate/refine
loop below (prior rounds, prior prompts, the gallery) is still kept only
in `st.session_state`, scoped to one browser tab/session, and "start over
with a new headshot" still clears all of it. That's unrelated to - and
doesn't affect - the STATUS section above it, which is read straight from
the database every run (see db.get_live_avatar / get_latest_submission),
so an employee always sees their current live avatar and the status of
their most recent submission even after closing the tab and coming back,
or opening the app on a different device.

Employee identity is resolved via a pluggable `EmployeeAuthProvider` (see
src/auth.py) rather than hardcoded here - today that's a typed, UNVERIFIED
email (EmailOnlyAuthProvider); see auth.py's QuarterdeckAuthProvider for
the real-login alternative, not yet enabled.
"""
from __future__ import annotations

import streamlit as st

from src import db
from src.auth import get_employee_auth_provider
from src.config import load_settings
from src.endeavor_client import EndeavorClient, EndeavorError
from src.pipeline import AvatarPipeline, StepResult

# Used only if HR hasn't run Task 1 (Extract style parameters) yet - see
# pages/2_HR_Admin.py's "Refresh style book from library" action, which
# overwrites this with the real output of the deployed task.
FALLBACK_STYLE_BOOK = """1. Artistic Style: Painterly digital illustration, soft brush texture, not photorealistic.
2. Color Palette & Grading: Warm, slightly desaturated tones; avoid neon or oversaturated colors.
3. Lighting: Soft, diffused key light from the upper-left; no harsh shadows.
4. Composition & Framing: Head-and-shoulders portrait, subject centered, background visible but secondary.
5. Quality Benchmarks: Sharp facial detail, no artifacts, no warped features, consistent resolution."""

INSTRUCTIONS = """**Instructions**
- If you already have an approved avatar, you can refine it directly with a
  new prompt instead of starting over.
- Otherwise, upload a clear, recent headshot of yourself.
- Describe the custom background you'd like (e.g. "a cozy library with warm lighting").
- You can refine the result with follow-up prompts as many times as you like, and look back at any earlier version below the current one.
- **Restrictions:** no copyrighted characters, logos, mascots, or trademarked locations (e.g. no Disney characters or theme park landmarks) in the background, and nothing unsafe or inappropriate for a professional workplace photo. Every submission is automatically screened for this before it reaches HR.
- If you want to use a different headshot, you must start over - this clears your current draft entirely."""


def _image_extension(content_type: str) -> str:
    """Best-effort file extension for a download filename, derived from the
    image's content type rather than assumed - Endeavor's tasks can return
    png or jpeg depending on the model."""
    return {"image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/webp": "webp"}.get(
        content_type, "png"
    )


def reset_draft():
    for key in list(st.session_state.keys()):
        if key.startswith("draft_"):
            del st.session_state[key]


def start_draft_from_live_avatar(live_avatar: dict) -> None:
    """Seeds a brand-new draft straight from the employee's current
    approved avatar - the "Refine my current avatar" path - instead of a
    fresh headshot upload. Records a round 0 (the starting point, not a
    new generation) so the rest of the draft flow - gallery, compliance
    staleness tracking, submit - treats it exactly like any other round."""
    image_bytes = db.get_submission_image(settings.database_url, live_avatar["id"])
    if not image_bytes:
        st.error(
            "The image for your current approved avatar isn't available anymore - "
            "please start fresh with a new headshot instead."
        )
        return

    db.abandon_other_drafts(settings.database_url, email)
    background_prompt = live_avatar.get("background_prompt") or ""
    image_ct = live_avatar.get("image_content_type") or "image/png"
    draft_id = db.create_draft(
        settings.database_url, email, live_avatar["headshot_media_id"], background_prompt=background_prompt
    )
    round_id = db.add_generation_round(
        settings.database_url, draft_id, 0, "(resumed from your previously approved avatar)", None,
    )

    st.session_state.draft_id = draft_id
    st.session_state.draft_background_prompt = background_prompt
    st.session_state.draft_round_number = 0
    st.session_state.draft_current_round_id = round_id
    st.session_state.draft_current_image = image_bytes
    st.session_state.draft_current_image_ct = image_ct
    st.session_state.draft_history = [
        {
            "round": 0,
            "round_id": round_id,
            "prompt": "(your previously approved avatar)",
            "image": image_bytes,
            "ct": image_ct,
        }
    ]
    st.session_state.draft_refine_feedback = None
    st.rerun()


def record_round(prompt_text: str, result: StepResult) -> None:
    """Appends a successful generate/refine result to both the DB (a
    light audit trail) and this session's in-memory gallery, and makes
    it the current avatar."""
    st.session_state.draft_round_number += 1
    round_id = db.add_generation_round(
        settings.database_url, st.session_state.draft_id,
        st.session_state.draft_round_number, prompt_text, result.model,
    )
    st.session_state.draft_current_round_id = round_id
    st.session_state.draft_current_image = result.output_image
    st.session_state.draft_current_image_ct = result.output_image_content_type or "image/jpeg"
    st.session_state.draft_history.append(
        {
            "round": st.session_state.draft_round_number,
            "round_id": round_id,
            "prompt": prompt_text,
            "image": result.output_image,
            "ct": st.session_state.draft_current_image_ct,
        }
    )
    st.session_state.draft_refine_feedback = None


def describe_refine_failure(result: StepResult | None, error: Exception | None) -> str:
    """Turns a failed generate/refine attempt into something the employee
    can actually act on, instead of a bare outcome code or a raw HTTP
    error body. Endeavor's deployed tasks can decline a request (e.g. one
    that falls outside what the model/content policy allows) and still
    return 200 with explanatory text instead of an image - surface that
    text when present, since it's the most useful feedback available."""
    if result is not None:
        reason = (result.output_text or "").strip()
        if reason:
            return (
                "That request couldn't be completed - the model responded instead of "
                f"producing a new image:\n\n> {reason}"
            )
        return (
            f"That request couldn't be completed (outcome: {result.outcome}). This can "
            "happen if the request falls outside what's supported or permitted - try "
            "rephrasing it, or describing a different change."
        )
    if isinstance(error, EndeavorError):
        return (
            "That request couldn't be processed. This can happen if the request isn't "
            "supported or permitted (for example, asking for something outside the "
            "allowed content policy). Try rephrasing it."
        )
    return f"Unexpected error: {error}"


st.set_page_config(page_title="Employee Avatar Studio", page_icon="🙋")
st.title("Create your avatar")

settings = load_settings()
client = EndeavorClient.from_settings(settings)
pipeline = AvatarPipeline(client, settings)
style_book = db.get_style_book(settings.database_url) or FALLBACK_STYLE_BOOK

auth_provider = get_employee_auth_provider(settings)

if "employee_email" not in st.session_state:
    identity = auth_provider.render()
    if identity is None:
        st.stop()
    st.session_state.employee_email = identity.email
    st.session_state.employee_display_name = identity.display_name
    st.rerun()

email = st.session_state.employee_email

id_col, switch_col = st.columns([4, 1])
with id_col:
    st.caption(f"Signed in as **{st.session_state.employee_display_name or email}**")
with switch_col:
    if st.button("Not you?"):
        for key in ("employee_email", "employee_display_name"):
            st.session_state.pop(key, None)
        reset_draft()
        st.rerun()

with st.expander("Instructions & restrictions", expanded="draft_id" not in st.session_state):
    st.markdown(INSTRUCTIONS)

if "draft_id" not in st.session_state:
    # ---- status: always visible, read straight from the DB every run, so
    # it survives closing the tab or switching devices - independent of
    # the session-only draft/gallery state used while actively editing.
    live_avatar = db.get_live_avatar(settings.database_url, email)
    latest_submission = db.get_latest_submission(settings.database_url, email)

    if live_avatar or latest_submission:
        st.subheader("Your current status")

        if live_avatar:
            with st.container(border=True):
                st.image(
                    db.get_submission_image(settings.database_url, live_avatar["id"]),
                    width=220,
                )
                st.success(
                    f"✅ Currently live in the corporate directory "
                    f"(approved {live_avatar['decided_at']:%b %d, %Y})."
                )

        # Only show the "latest submission" card if it's telling you
        # something the live-avatar card above doesn't already cover.
        if latest_submission and (not live_avatar or latest_submission["id"] != live_avatar["id"]):
            with st.container(border=True):
                # A rejected submission's photo is cleared as soon as it's
                # decided (see decide_submission) - only the current
                # approved avatar's image is ever kept, so this one may
                # have no image left to show.
                submission_image = db.get_submission_image(
                    settings.database_url, latest_submission["id"]
                )
                if submission_image:
                    st.image(submission_image, width=220)
                status = latest_submission["hr_status"]
                if status == "pending":
                    st.info(
                        f"⏳ Pending HR review (submitted "
                        f"{latest_submission['submitted_at']:%b %d, %Y})."
                    )
                elif status == "rejected":
                    st.error(
                        f"❌ Rejected by HR ({latest_submission['decided_at']:%b %d, %Y})."
                    )
                    if latest_submission.get("hr_notes"):
                        with st.expander("HR's notes"):
                            st.text(latest_submission["hr_notes"])
                    elif latest_submission.get("validate_verdict") == "DO_NOT_PUBLISH":
                        with st.expander("Automated safety/IP review"):
                            st.text(latest_submission.get("validate_report_text") or "(none)")
        st.divider()

    show_new_headshot_form = st.session_state.get("draft_show_new_headshot_form", False)

    if live_avatar and not show_new_headshot_form:
        st.subheader("Change your avatar")
        st.caption(
            "Refine your current approved avatar with a new prompt, or start "
            "over completely with a different headshot."
        )
        choice_cols = st.columns(2)
        with choice_cols[0]:
            if st.button("Refine my current avatar", type="primary"):
                start_draft_from_live_avatar(live_avatar)
        with choice_cols[1]:
            if st.button("Start fresh with a new headshot"):
                st.session_state.draft_show_new_headshot_form = True
                st.rerun()
    else:
        if live_avatar and st.button("← Back"):
            st.session_state.draft_show_new_headshot_form = False
            st.rerun()

        st.subheader("1. Upload your headshot")
        st.caption(
            "Note: while you're drafting, every round you generate stays only in "
            "this browser session - none of them are saved. Once you submit a "
            "version and HR approves it, that one becomes your persisted avatar; "
            "every other round from this draft is discarded for good, whether or "
            "not you submit. If you want to keep a round you don't end up "
            "submitting, use its Download button to save it to your computer."
        )
        headshot_file = st.file_uploader("Headshot (JPG/PNG)", type=["jpg", "jpeg", "png"])
        background_prompt = st.text_area("Describe the custom background you'd like")

        if st.button("Start", type="primary", disabled=not (headshot_file and background_prompt)):
            result = None
            error = None
            try:
                headshot_bytes = headshot_file.getvalue()
                headshot_content_type = headshot_file.type or "image/jpeg"
                with st.spinner("Uploading headshot and generating your first avatar via Endeavor..."):
                    db.abandon_other_drafts(settings.database_url, email)
                    # Kept in Endeavor's media library for reference/audit only -
                    # NOT required for the pipeline call itself, which sends the
                    # headshot bytes inline.
                    media_id = client.upload_media(
                        name=f"headshot-{email}",
                        content_type=headshot_content_type,
                        file_bytes=headshot_bytes,
                    )
                    draft_id = db.create_draft(
                        settings.database_url, email, media_id, background_prompt=background_prompt
                    )
                    result = pipeline.generate(
                        headshot_bytes, headshot_content_type, background_prompt, style_book
                    )
            except Exception as e:  # noqa: BLE001 - surfaced to the user below
                error = e

            if error is not None or not result or not result.succeeded or not result.output_image:
                st.warning(describe_refine_failure(result, error))
                st.stop()

            st.session_state.draft_id = draft_id
            st.session_state.draft_background_prompt = background_prompt
            st.session_state.draft_round_number = 0
            st.session_state.draft_history = []
            st.session_state.draft_refine_feedback = None
            record_round(background_prompt, result)
            st.rerun()
else:
    st.subheader(f"Draft in progress - round {st.session_state.draft_round_number}")
    st.image(st.session_state.draft_current_image, caption="Current avatar", width=350)
    st.download_button(
        "Download this version",
        data=st.session_state.draft_current_image,
        file_name=f"avatar-round-{st.session_state.draft_round_number}."
        f"{_image_extension(st.session_state.draft_current_image_ct)}",
        mime=st.session_state.draft_current_image_ct,
        key=f"download_current_{st.session_state.draft_current_round_id}",
    )

    if st.session_state.get("draft_refine_feedback"):
        st.warning(st.session_state.draft_refine_feedback)

    refinement_note = st.text_input("Refine with another prompt")
    if st.button("Refine", disabled=not refinement_note):
        result = None
        error = None
        try:
            with st.spinner("Refining via Endeavor..."):
                result = pipeline.refine(
                    st.session_state.draft_current_image,
                    st.session_state.draft_current_image_ct,
                    style_book,
                    refinement_note,
                )
        except Exception as e:  # noqa: BLE001
            error = e

        if error is not None or not result or not result.succeeded or not result.output_image:
            # Feedback that survives the rerun, so it's still visible
            # after the page refreshes - mirrors the failed-check pattern
            # below.
            st.session_state.draft_refine_feedback = describe_refine_failure(result, error)
            st.rerun()

        record_round(refinement_note, result)
        st.rerun()

    st.divider()
    st.subheader("2. Check compliance, then submit")
    st.caption(
        "Checking is separate from submitting, so you can see exactly why "
        "something would or wouldn't pass before it goes anywhere near HR."
    )

    # A compliance check is tied to the exact round it was run against
    # (`round_id`) - any further refinement (or picking a different round
    # from the gallery below) moves draft_current_round_id away from that
    # id, which is what "is_stale" below detects. There's deliberately no
    # separate re-validate-at-submit-time step: submission is only ever
    # enabled when the check on file matches the avatar currently shown,
    # so staleness is structurally impossible rather than re-checked for.
    compliance = st.session_state.get("draft_compliance")
    is_current = bool(compliance) and compliance["round_id"] == st.session_state.draft_current_round_id

    check_col, submit_col = st.columns(2)
    with check_col:
        if st.button("Check compliance"):
            try:
                with st.spinner(
                    "Running style compliance check, one auto-refinement pass "
                    "addressing it, and a safety/IP review via Endeavor..."
                ):
                    # Chain: Compare -> Refine (addressing the comparison notes) ->
                    # Validate. Each step's output feeds the next one's input.
                    compare = pipeline.compare(
                        st.session_state.draft_current_image,
                        st.session_state.draft_current_image_ct,
                        style_book,
                        st.session_state.draft_background_prompt,
                    )
                    refine = pipeline.refine(
                        st.session_state.draft_current_image,
                        st.session_state.draft_current_image_ct,
                        style_book,
                        compare.output_text or "(no comparison notes produced)",
                    )
                    auto_refine_failed = not (refine.succeeded and refine.output_image)
                    final_image_ct = (
                        refine.output_image_content_type if not auto_refine_failed
                        else st.session_state.draft_current_image_ct
                    )
                    validate = pipeline.validate(
                        refine.output_image if not auto_refine_failed
                        else st.session_state.draft_current_image,
                        final_image_ct,
                        st.session_state.draft_background_prompt,
                    )
                    verdict_text = (validate.output_text or "").upper()
                    verdict = (
                        "PUBLISH"
                        if "PUBLISH" in verdict_text and "DO NOT PUBLISH" not in verdict_text
                        else "DO_NOT_PUBLISH"
                    )
                    # Make sure whatever's displayed/recorded matches exactly
                    # what was actually validated - whether or not the
                    # auto-refine pass produced a new image. This also
                    # advances draft_current_round_id to this round, which
                    # is what ties the check below to "the avatar currently
                    # shown" rather than to whatever was current before.
                    if not auto_refine_failed:
                        record_round("(automatic refinement pass for compliance check)", refine)
                    st.session_state.draft_compliance = {
                        "round_id": st.session_state.draft_current_round_id,
                        "compare_text": compare.output_text or "",
                        "validate_text": validate.output_text or "",
                        "verdict": verdict,
                    }
            except EndeavorError as e:
                st.error(f"Endeavor error: {e}")
                st.stop()
            except Exception as e:
                st.error(f"Unexpected error: {e}")
                st.stop()
            st.rerun()

    with submit_col:
        can_submit = is_current and compliance["verdict"] == "PUBLISH"
        if st.button("Submit to HR", type="primary", disabled=not can_submit):
            try:
                db.create_submission(
                    settings.database_url, st.session_state.draft_id,
                    st.session_state.draft_current_round_id,
                    st.session_state.draft_current_image,
                    st.session_state.draft_current_image_ct,
                    compliance["compare_text"],
                    compliance["validate_text"],
                    compliance["verdict"],
                    {"raw_report": compliance["validate_text"]},
                )
                st.session_state.draft_submitted = True
            except Exception as e:
                st.error(f"Unexpected error: {e}")
                st.stop()
            st.rerun()

    if compliance and is_current:
        if compliance["verdict"] == "PUBLISH":
            st.success("✅ Compliance check passed - ready to submit.")
        else:
            st.error(
                "❌ This avatar did not pass the automated safety/IP review and "
                "cannot be submitted. Refine it and check again, or start over "
                "with a different background idea."
            )
        with st.expander("Style compliance report"):
            st.text(compliance["compare_text"] or "(none)")
        with st.expander("Safety / IP review report"):
            st.text(compliance["validate_text"] or "(none)")
    elif compliance and not is_current:
        st.info(
            "You've changed the avatar since the last compliance check - run "
            "it again before submitting."
        )

    if st.session_state.get("draft_submitted"):
        st.success("Submitted to HR for approval. You'll be notified once it's reviewed.")

    # ---- previous generations gallery ---------------------------------
    # Filter by round_id, NOT by list position (history[:-1]) - "current"
    # can be an EARLIER round than the last one appended (whenever a round
    # is picked from this very gallery), so the most-recently-appended
    # entry is not reliably "the one already shown above" and must not be
    # excluded by assuming so.
    history = st.session_state.get("draft_history", [])
    other_entries = [e for e in history if e["round_id"] != st.session_state.draft_current_round_id]
    if other_entries:
        st.divider()
        st.subheader("Previous generations")
        st.caption(
            "Look back at earlier versions from this session and pick one to "
            "continue from, or download any of them to keep. These only "
            "exist in this browser session - closing the tab, refreshing "
            "after a long idle, or an app restart will lose anything you "
            "don't download or get approved."
        )
        # Most recent first, excluding the current one (already shown above).
        for entry in reversed(other_entries):
            with st.container(border=True):
                cols = st.columns([1, 2])
                with cols[0]:
                    st.image(entry["image"], width=160)
                with cols[1]:
                    st.caption(f"Round {entry['round']}")
                    st.write(entry["prompt"])
                    button_cols = st.columns(2)
                    with button_cols[0]:
                        if st.button("Use this version as current", key=f"select_round_{entry['round']}"):
                            st.session_state.draft_current_image = entry["image"]
                            st.session_state.draft_current_image_ct = entry["ct"]
                            st.session_state.draft_current_round_id = entry["round_id"]
                            st.session_state.draft_submitted = False
                            st.session_state.draft_refine_feedback = None
                            st.rerun()
                    with button_cols[1]:
                        st.download_button(
                            "Download",
                            data=entry["image"],
                            file_name=f"avatar-round-{entry['round']}.{_image_extension(entry['ct'])}",
                            mime=entry["ct"],
                            key=f"download_round_{entry['round_id']}",
                        )

    st.divider()
    if st.button("Start over with a new headshot"):
        reset_draft()
        st.rerun()
