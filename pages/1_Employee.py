"""Employee flow: upload headshot -> generate -> refine (N rounds) ->
select final -> compare + validate -> submit to HR.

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

STYLE_BOOK = """1. Artistic Style: Painterly digital illustration, soft brush texture, not photorealistic.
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
                with st.spinner("Uploading headshot and generating your first avatar via Endeavor..."):
                    db.abandon_other_drafts(settings.database_url, email)
                    media_id = client.upload_media(
                        name=f"headshot-{email}",
                        content_type=headshot_file.type or "image/jpeg",
                        file_bytes=headshot_file.getvalue(),
                    )
                    draft_id = db.create_draft(settings.database_url, email, media_id)
                    result = pipeline.generate(media_id, background_prompt, round_label="round-1")
                    image_bytes = client.download_media(result.output_media_id, "avatar.png")
                    round_id = db.add_generation_round(
                        settings.database_url, draft_id, 1, background_prompt,
                        None, result.experiment_id, result.generation_id, result.output_media_id,
                    )
                    st.session_state.draft_id = draft_id
                    st.session_state.draft_email = email
                    st.session_state.draft_background_prompt = background_prompt
                    st.session_state.draft_round_number = 1
                    st.session_state.draft_current_round_id = round_id
                    st.session_state.draft_current_image = image_bytes
                    st.session_state.draft_current_media_id = result.output_media_id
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
                        st.session_state.draft_current_media_id,
                        STYLE_BOOK,
                        refinement_note,
                        round_label=f"round-{st.session_state.draft_round_number + 1}",
                    )
                    image_bytes = client.download_media(result.output_media_id, "avatar.png")
                    st.session_state.draft_round_number += 1
                    round_id = db.add_generation_round(
                        settings.database_url, st.session_state.draft_id,
                        st.session_state.draft_round_number, refinement_note,
                        None, result.experiment_id, result.generation_id, result.output_media_id,
                    )
                    st.session_state.draft_current_round_id = round_id
                    st.session_state.draft_current_image = image_bytes
                    st.session_state.draft_current_media_id = result.output_media_id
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
                with st.spinner("Running style compliance check and safety/IP review via Endeavor..."):
                    compare = pipeline.compare(
                        st.session_state.draft_current_media_id, STYLE_BOOK,
                        st.session_state.draft_background_prompt, "final",
                    )
                    validate = pipeline.validate(
                        st.session_state.draft_current_media_id,
                        st.session_state.draft_background_prompt, "final",
                    )
                    verdict_text = (validate.output_text or "").upper()
                    verdict = "PUBLISH" if "PUBLISH" in verdict_text and "DO NOT PUBLISH" not in verdict_text else "DO_NOT_PUBLISH"
                    checks = {"raw_report": validate.output_text}

                    if verdict == "DO_NOT_PUBLISH":
                        st.session_state.draft_blocked_report = validate.output_text
                    else:
                        db.create_submission(
                            settings.database_url, st.session_state.draft_id,
                            st.session_state.draft_current_round_id,
                            st.session_state.draft_current_image,
                            compare.output_text or "", compare.experiment_id,
                            validate.output_text or "", validate.experiment_id,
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
