"""Employee flow: upload headshot -> generate -> refine (N rounds) ->
select final -> auto compare+refine+validate -> submit to HR.

Every generation/refine/compare/validate call below goes through one of
the 5 deployed Endeavor task endpoints, chained together: the "Use this
as my final avatar" step explicitly re-runs Compare -> Refine -> Validate
using the CURRENT avatar as input, so each call's output attachment/text
feeds directly into the next call's input - see src/pipeline.py.

Session/cache rule (per the product requirement): everything below is
keyed off `st.session_state`, scoped to one browser tab/session. The
"start over with a new headshot clears everything" requirement is
implemented literally: uploading a new headshot resets every piece of
state tied to the previous draft (prior rounds, prior prompts, selected
avatar) rather than layering a new draft alongside the old one.
"""
from __future__ import annotations

import streamlit as st

from src import db
from src.auth import is_valid_email
from src.config import load_settings
from src.endeavor_client import EndeavorClient, EndeavorError
from src.pipeline import AvatarPipeline

# Used only if HR hasn't run Task 1 (Extract style parameters) yet - see
# pages/2_HR_Admin.py's "Refresh style book from library" action, which
# overwrites this with the real output of the deployed task.
FALLBACK_STYLE_BOOK = """1. Artistic Style: Painterly digital illustration, soft brush texture, not photorealistic.
2. Color Palette & Grading: Warm, slightly desaturated tones; avoid neon or oversaturated colors.
3. Lighting: Soft, diffused key light from the upper-left; no harsh shadows.
4. Composition & Framing: Head-and-shoulders portrait, subject centered, background visible but secondary.
5. Quality Benchmarks: Sharp facial detail, no artifacts, no warped features, consistent resolution."""

INSTRUCTIONS = """**Instructions**
- Upload a clear, recent headshot of yourself.
- Describe the custom background you'd like (e.g. "a cozy library with warm lighting").
- You can refine the result with follow-up prompts as many times as you like.
- **Restrictions:** no copyrighted characters, logos, mascots, or trademarked locations (e.g. no Disney characters or theme park landmarks) in the background, and nothing unsafe or inappropriate for a professional workplace photo. Every submission is automatically screened for this before it reaches HR.
- If you want to use a different headshot, you must start over - this clears your current draft entirely."""


def reset_draft():
    for key in list(st.session_state.keys()):
        if key.startswith("draft_"):
            del st.session_state[key]


st.set_page_config(page_title="Employee Avatar Studio", page_icon="🙋")
st.title("Create your avatar")

settings = load_settings()
client = EndeavorClient.from_settings(settings)
pipeline = AvatarPipeline(client, settings)
style_book = db.get_style_book(settings.database_url) or FALLBACK_STYLE_BOOK

with st.expander("Instructions & restrictions", expanded="draft_id" not in st.session_state):
    st.markdown(INSTRUCTIONS)

email = st.text_input("Your work email", value=st.session_state.get("draft_email", ""))

if "draft_id" not in st.session_state:
    st.subheader("1. Upload your headshot")
    headshot_file = st.file_uploader("Headshot (JPG/PNG)", type=["jpg", "jpeg", "png"])
    background_prompt = st.text_area("Describe the custom background you'd like")

    if st.button("Start", type="primary", disabled=not (headshot_file and background_prompt and email)):
        if not is_valid_email(email):
            st.error("Please enter a valid work email.")
        else:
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
                    draft_id = db.create_draft(settings.database_url, email, media_id)
                    result = pipeline.generate(
                        headshot_bytes, headshot_content_type, background_prompt, style_book
                    )
                    if not result.succeeded or not result.output_image:
                        st.error(f"Avatar generation did not succeed (outcome: {result.outcome}).")
                        st.stop()
                    round_id = db.add_generation_round(
                        settings.database_url, draft_id, 1, background_prompt, result.model,
                    )
                    st.session_state.draft_id = draft_id
                    st.session_state.draft_email = email
                    st.session_state.draft_background_prompt = background_prompt
                    st.session_state.draft_round_number = 1
                    st.session_state.draft_current_round_id = round_id
                    st.session_state.draft_current_image = result.output_image
                    st.session_state.draft_current_image_ct = (
                        result.output_image_content_type or "image/jpeg"
                    )
            except EndeavorError as e:
                st.error(f"Endeavor error: {e}")
                st.stop()
            except Exception as e:
                st.error(f"Unexpected error: {e}")
                st.stop()
            st.rerun()
else:
    st.subheader(f"Draft in progress - round {st.session_state.draft_round_number}")
    st.image(st.session_state.draft_current_image, caption="Current avatar", width=350)

    refine_col, select_col = st.columns(2)
    with refine_col:
        refinement_note = st.text_input("Refine with another prompt")
        if st.button("Refine", disabled=not refinement_note):
            try:
                with st.spinner("Refining via Endeavor..."):
                    result = pipeline.refine(
                        st.session_state.draft_current_image,
                        st.session_state.draft_current_image_ct,
                        style_book,
                        refinement_note,
                    )
                    if not result.succeeded or not result.output_image:
                        st.error(f"Refinement did not succeed (outcome: {result.outcome}).")
                        st.stop()
                    st.session_state.draft_round_number += 1
                    round_id = db.add_generation_round(
                        settings.database_url, st.session_state.draft_id,
                        st.session_state.draft_round_number, refinement_note, result.model,
                    )
                    st.session_state.draft_current_round_id = round_id
                    st.session_state.draft_current_image = result.output_image
                    st.session_state.draft_current_image_ct = (
                        result.output_image_content_type or "image/jpeg"
                    )
            except EndeavorError as e:
                st.error(f"Endeavor error: {e}")
                st.stop()
            except Exception as e:
                st.error(f"Unexpected error: {e}")
                st.stop()
            st.rerun()

    with select_col:
        if st.button("Use this as my final avatar", type="primary"):
            try:
                with st.spinner(
                    "Running style compliance check, auto-refinement, and safety/IP "
                    "review via Endeavor..."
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
                    final_image = (
                        refine.output_image
                        if refine.succeeded and refine.output_image
                        else st.session_state.draft_current_image
                    )
                    final_image_ct = (
                        refine.output_image_content_type
                        if refine.succeeded and refine.output_image
                        else st.session_state.draft_current_image_ct
                    )
                    validate = pipeline.validate(
                        final_image, final_image_ct, st.session_state.draft_background_prompt,
                    )
                    verdict_text = (validate.output_text or "").upper()
                    verdict = (
                        "PUBLISH"
                        if "PUBLISH" in verdict_text and "DO NOT PUBLISH" not in verdict_text
                        else "DO_NOT_PUBLISH"
                    )
                    checks = {"raw_report": validate.output_text}

                    if verdict == "DO_NOT_PUBLISH":
                        st.session_state.draft_blocked_report = validate.output_text
                    else:
                        db.create_submission(
                            settings.database_url, st.session_state.draft_id,
                            st.session_state.draft_current_round_id,
                            final_image,
                            compare.output_text or "",
                            validate.output_text or "",
                            verdict, checks,
                        )
                        st.session_state.draft_submitted = True
            except EndeavorError as e:
                st.error(f"Endeavor error: {e}")
                st.stop()
            except Exception as e:
                st.error(f"Unexpected error: {e}")
                st.stop()
            st.rerun()

    if st.session_state.get("draft_blocked_report"):
        st.error(
            "This avatar did not pass the automated safety/IP review and "
            "cannot be submitted. Try refining it, or start over with a "
            "different background idea."
        )
        with st.expander("Review details"):
            st.text(st.session_state.draft_blocked_report)

    if st.session_state.get("draft_submitted"):
        st.success("Submitted to HR for approval. You'll be notified once it's reviewed.")

    st.divider()
    if st.button("Start over with a new headshot"):
        reset_draft()
        st.rerun()
