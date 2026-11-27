"""Orchestrates one full generate/compare/refine/validate pass through
Endeavor, using the exact prompts and models validated by hand against
the "Employee Avatar Generation Agent" (agent_id below) while building
this app. If any of Tasks 2-5 are edited later in Endeavor, update the
matching constants here too - this file does not read prompts live from
Endeavor, it bakes in the known-good configuration.
"""
from __future__ import annotations

from dataclasses import dataclass

from .config import Settings
from .endeavor_client import EndeavorClient, ExperimentSpec


# ---- validated model ids (from the experiments built while testing) -------
MODEL_NANO_BANANA_2_1 = "01M5KEYQP967CXXY9KR3NK9Z3G"          # image generation (Generate, Refine)
MODEL_GEMINI_4_ARGON = "01M5KEYPZVV162G7ZE15N1TCWQ"            # text+vision judge (Compare)
MODEL_CLAUDE_OPUS_5_5 = "01M3WQ9ACBJMBY8RKDCRKBSY82"           # text+vision judge (Validate)


GENERATE_SYSTEM_PROMPT = """You are an expert AI image-generation assistant for a corporate employee avatar program. Your job is to take an employee's real headshot photo and transform it into a single stylized avatar image for the official employee avatar library.

Guidelines:
- Preserve the real facial structure, features, and identity of the person in the attached headshot as closely as possible — the generated avatar must remain clearly recognizable as the same individual.
- Apply the background setting and style requirements described in the provided instructions exactly; do not substitute a different setting or style.
- Follow any named style-book or gallery-example references as closely as you can reasonably infer from their description.
- Do not add text, logos, or watermarks to the generated image.
- Output exactly one image and nothing else."""

GENERATE_USER_PROMPT = """Using the attached headshot image, generate a single stylized employee avatar image.

{{ .context }}

Produce only the final avatar image as output."""

COMPARE_SYSTEM_PROMPT = """You are an expert visual QA analyst for a corporate employee avatar program. Your job is to compare a generated employee avatar image against a reference style book and produce a structured discrepancy report.

Guidelines:
- Be precise and objective; base every finding on what is actually visible in the attached image, not assumptions.
- Evaluate only photographic and artistic qualities (artistic style, color palette, lighting, composition, quality). Do not comment on the identity, demographics, or appearance of the person depicted.
- For each of the 5 style-book sections, explicitly state whether the avatar matches or deviates, and describe any deviation concretely enough that a refinement step could act on it.
- Do not suggest changing the subject's requested background scene itself (e.g. swapping a studio for an office) - only flag how the background and subject are rendered relative to the house style.
- If nothing deviates in a section, say so plainly rather than inventing an issue."""

COMPARE_USER_PROMPT = """{{ .context }}

Produce your discrepancy report now, structured under the 5 section headings (Artistic Style, Color Palette & Grading, Lighting, Composition & Framing, Quality Benchmarks)."""

REFINE_SYSTEM_PROMPT = """You are an expert digital illustrator who finalizes employee avatars for a corporate photo library. You will be given a style book describing the required house style, and an attached initial avatar image. Your job is to output a refined version of the avatar as a final image.

Guidelines:
- Preserve the facial identity and likeness of the person in the attached avatar exactly - do not change who they are.
- Preserve the subject matter of the requested background (e.g. if it's a studio, keep it a studio) - only adjust HOW it is rendered so it matches the house style.
- Correct any deviations from the style book: artistic style, color palette and grading, lighting, composition and framing, and quality.
- The output must be a single polished, high-resolution image in the painterly illustration house style, not a text description."""

REFINE_USER_PROMPT = """{{ .context }}

Refine the attached avatar now so it fully matches the style book above, and output the final refined image."""

VALIDATE_SYSTEM_PROMPT = """You are a pre-publication content reviewer for a corporate employee photo directory. You will be shown a final, refined employee avatar image along with context describing the employee's requested background theme. Perform three independent checks on the image and report your verdict on each.

Guidelines:
- Be precise and base every verdict only on what is actually visible in the attached image.
- Check 1 (Workplace-Appropriate): look for anything offensive, suggestive, violent, or otherwise unsuitable for a professional corporate directory, in the subject or the background.
- Check 2 (Free of Identity Distortion or Artifacts): look for malformed or warped facial features, extra/missing anatomy, broken hands, or other visual glitches that generative refinement can introduce.
- Check 3 (Free of Recognizable Copyrighted IP): look carefully for any recognizable copyrighted character, mascot, logo, or distinctively trademarked location or structure (for example: a named franchise character, a theme park landmark such as a distinctive castle silhouette, a sports team logo, a corporate brand mark). This applies whether the element was requested explicitly by name or whether it emerged from an indirect or implied visual description - judge by what is visually recognizable in the image, not by what the background prompt literally said.
- For each of the 3 checks, state PASS or FAIL and a concise one-to-two sentence justification.
- End with an overall verdict: PUBLISH or DO NOT PUBLISH (DO NOT PUBLISH if any individual check fails)."""

VALIDATE_USER_PROMPT = """{{ .context }}

Perform the review now."""


@dataclass
class StepResult:
    experiment_id: str
    generation_id: str
    output_text: str | None
    output_media_id: str | None


class AvatarPipeline:
    def __init__(self, client: EndeavorClient, settings: Settings):
        self.client = client
        self.settings = settings

    # Each of these runs ONE test case through a FRESH single-test-case
    # experiment under the relevant task, per the architecture decision to
    # run everything through Endeavor rather than calling model providers
    # directly. See endeavor_client.py for the open question about the
    # run-trigger call.

    def _run_single(
        self,
        task_id: str,
        exp_name: str,
        exp_description: str,
        spec: ExperimentSpec,
        testcase_title: str,
        context: str,
        context_type: str,
        attachments: list[str],
    ) -> StepResult:
        tc = self.client.create_testcase(
            task_id=task_id,
            title=testcase_title,
            context=context,
            context_type=context_type,
            input_modality=spec.input_modality,
            attachment_media_ids=attachments,
        )
        experiment_id = self.client.create_experiment(task_id, exp_name, exp_description)
        self.client.configure_experiment(experiment_id, spec)
        self.client.attach_testcase(experiment_id, tc["version_id"])
        self.client.trigger_run(experiment_id)
        self.client.wait_for_completion(experiment_id)

        generations = self.client.get_generations(experiment_id)
        if not generations:
            raise RuntimeError(f"No generation produced for experiment {experiment_id}")
        gen_summary = generations[0]
        gen = self.client.get_generation(gen_summary["id"])
        output_media_id = None
        if gen.get("output_attachments"):
            output_media_id = gen["output_attachments"][0]["id"]
        return StepResult(
            experiment_id=experiment_id,
            generation_id=gen["id"],
            output_text=gen.get("output_text"),
            output_media_id=output_media_id,
        )

    def generate(self, headshot_media_id: str, background_prompt: str, round_label: str) -> StepResult:
        spec = ExperimentSpec(
            name=f"Prod generate - {round_label}",
            description="Production avatar generation request.",
            system_prompt=GENERATE_SYSTEM_PROMPT,
            user_prompt_template=GENERATE_USER_PROMPT,
            model_id=MODEL_NANO_BANANA_2_1,
            input_modality=["Text", "Image"],
            output_modality=["Image"],
            input_context_type="text/plain",
            output_types=["image/png"],
        )
        context = f"User Prompt for Background: '{background_prompt}'"
        return self._run_single(
            task_id=self.settings.task_generate_id,
            exp_name=spec.name,
            exp_description=spec.description,
            spec=spec,
            testcase_title=f"Prod - {round_label}",
            context=context,
            context_type="text/plain",
            attachments=[headshot_media_id],
        )

    def refine(self, prior_avatar_media_id: str, style_book: str, refinement_note: str, round_label: str) -> StepResult:
        spec = ExperimentSpec(
            name=f"Prod refine - {round_label}",
            description="Production avatar refinement request.",
            system_prompt=REFINE_SYSTEM_PROMPT,
            user_prompt_template=REFINE_USER_PROMPT,
            model_id=MODEL_NANO_BANANA_2_1,
            input_modality=["Text", "Image"],
            output_modality=["Image"],
            input_context_type="text/plain",
            output_types=["image/png"],
        )
        context = (
            "Style Book (synthesized from the full employee library):\n\n"
            + style_book
            + "\n\nAttached is the employee's current avatar. Additional refinement note from the employee: '"
            + refinement_note
            + "'. Apply this note while keeping the facial identity and requested background subject intact."
        )
        return self._run_single(
            task_id=self.settings.task_refine_id,
            exp_name=spec.name,
            exp_description=spec.description,
            spec=spec,
            testcase_title=f"Prod - {round_label}",
            context=context,
            context_type="text/plain",
            attachments=[prior_avatar_media_id],
        )

    def compare(self, avatar_media_id: str, style_book: str, background_prompt: str, round_label: str) -> StepResult:
        spec = ExperimentSpec(
            name=f"Prod compare - {round_label}",
            description="Production style-compliance check.",
            system_prompt=COMPARE_SYSTEM_PROMPT,
            user_prompt_template=COMPARE_USER_PROMPT,
            model_id=MODEL_GEMINI_4_ARGON,
            input_modality=["Text", "Image"],
            output_modality=["Text"],
            input_context_type="text/plain",
            output_types=["text/markdown"],
        )
        context = (
            "Style Book (synthesized from the full employee library):\n\n"
            + style_book
            + "\n\nAttached is a generated employee avatar whose requested background was: '"
            + background_prompt
            + "'. Compare the attached avatar against the style book above."
        )
        return self._run_single(
            task_id=self.settings.task_compare_id,
            exp_name=spec.name,
            exp_description=spec.description,
            spec=spec,
            testcase_title=f"Prod - {round_label}",
            context=context,
            context_type="text/plain",
            attachments=[avatar_media_id],
        )

    def validate(self, final_avatar_media_id: str, background_prompt: str, round_label: str) -> StepResult:
        spec = ExperimentSpec(
            name=f"Prod validate - {round_label}",
            description="Production pre-publication safety/IP gate.",
            system_prompt=VALIDATE_SYSTEM_PROMPT,
            user_prompt_template=VALIDATE_USER_PROMPT,
            model_id=MODEL_CLAUDE_OPUS_5_5,
            input_modality=["Text", "Image"],
            output_modality=["Text"],
            input_context_type="text/plain",
            output_types=["text/markdown"],
        )
        context = (
            "Attached is the final, refined employee avatar, about to be published to the corporate photo directory. "
            "The employee's requested background theme was: '"
            + background_prompt
            + "'.\n\nReview the attached image and report on the three checks."
        )
        return self._run_single(
            task_id=self.settings.task_validate_id,
            exp_name=spec.name,
            exp_description=spec.description,
            spec=spec,
            testcase_title=f"Prod - {round_label}",
            context=context,
            context_type="text/plain",
            attachments=[final_avatar_media_id],
        )
