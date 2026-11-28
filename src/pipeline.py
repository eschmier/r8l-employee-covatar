"""Orchestrates one full pass through the 5-task avatar pipeline by
chaining Endeavor's deployed task-execution endpoints together - the
output of each step becomes the input context/attachment of the next,
per the project's architecture decision ("chain together deployed task
API endpoints" rather than create a new experiment per call).

All 5 tasks under the "Employee Avatar Generation Agent" are already
deployed (confirmed live against qa.guidelight.dev - status: Live on
every one). Each is invoked with ONE HTTP call via
`EndeavorClient.invoke_task()` - no experiment creation, no draft/active
status flip, no polling. The prompts, model choice, and output format
for each task are already configured on the deployed release itself;
this file only supplies the per-request `context` text (the free-form
input that fills the task's `{{ .context }}` template slot) and the
image attachment(s).

Pipeline shape:

    T1 Extract style   (library images)        -> style book (text)
    T2 Generate        (headshot + context)     -> avatar (image)
    T3 Compare         (avatar + context)       -> comparison notes (text)
    T4 Refine          (avatar + context)       -> refined avatar (image)
    T5 Validate        (avatar + context)       -> verdict (text)

T1 is NOT run on every employee's request - it processes the whole
employee photo library in one call and is expensive/slow, so its output
(the "style book") is meant to be computed once and cached (see
db.get_style_book / db.set_style_book), refreshed by an HR admin
whenever the library changes. T2-T5 run once per employee submission,
each one chained directly off the previous step's output.
"""
from __future__ import annotations

from dataclasses import dataclass

from .endeavor_client import Attachment, EndeavorClient, TaskExecutionResult
from .config import Settings


@dataclass
class StepResult:
    """Normalized result of one pipeline step - thin wrapper over
    TaskExecutionResult with a step label for logging/display."""

    step: str
    outcome: str | None
    output_text: str | None
    output_image: bytes | None
    output_image_content_type: str | None
    model: str | None

    @classmethod
    def from_execution(cls, step: str, result: TaskExecutionResult) -> "StepResult":
        return cls(
            step=step,
            outcome=result.outcome,
            output_text=result.output_text,
            output_image=result.output_image,
            output_image_content_type=result.output_image_content_type,
            model=result.model,
        )

    @property
    def succeeded(self) -> bool:
        return self.outcome == "succeeded"


class AvatarPipeline:
    def __init__(self, client: EndeavorClient, settings: Settings):
        self.client = client
        self.settings = settings

    # ---- T1: extract style parameters (run on demand, not per employee) ---

    def extract_style_book(
        self, library_images: list[tuple[bytes, str]]
    ) -> StepResult:
        """`library_images` is a list of (image_bytes, content_type) for
        every photo currently in the employee library. Returns the
        synthesized style book as `output_text`."""
        attachments = [Attachment(data=data, content_type=ct) for data, ct in library_images]
        result = self.client.invoke_task(
            self.settings.agent_slug,
            self.settings.task_extract_slug,
            context=None,  # this task's input is Image-only; see invoke_task docstring
            attachments=attachments,
        )
        return StepResult.from_execution("extract_style", result)

    # ---- T2: generate the initial avatar -----------------------------------

    def generate(
        self,
        headshot_bytes: bytes,
        headshot_content_type: str,
        background_prompt: str,
        style_book: str,
    ) -> StepResult:
        context = (
            f"User Prompt for Background: '{background_prompt}'\n\n"
            f"Style Book Reference (synthesized from the full employee library): {style_book}"
        )
        result = self.client.invoke_task(
            self.settings.agent_slug,
            self.settings.task_generate_slug,
            context=context,
            attachments=[Attachment(data=headshot_bytes, content_type=headshot_content_type)],
        )
        return StepResult.from_execution("generate", result)

    # ---- T3: compare the avatar against the style book ---------------------

    def compare(
        self,
        avatar_bytes: bytes,
        avatar_content_type: str,
        style_book: str,
        background_prompt: str,
    ) -> StepResult:
        context = (
            f"Style Book Reference (synthesized from the full employee library): {style_book}\n\n"
            f"The employee's requested background theme was: '{background_prompt}'.\n\n"
            "Compare the attached avatar against the style book above and report deviations."
        )
        result = self.client.invoke_task(
            self.settings.agent_slug,
            self.settings.task_compare_slug,
            context=context,
            attachments=[Attachment(data=avatar_bytes, content_type=avatar_content_type)],
        )
        return StepResult.from_execution("compare", result)

    # ---- T4: refine the avatar using the compare notes ---------------------

    def refine(
        self,
        avatar_bytes: bytes,
        avatar_content_type: str,
        style_book: str,
        compare_notes: str,
    ) -> StepResult:
        context = (
            f"Style Book Reference (synthesized from the full employee library): {style_book}\n\n"
            f"Comparison Notes:\n{compare_notes}\n\n"
            "Refine the attached avatar so it fully matches the style book above, addressing "
            "the comparison notes, while preserving facial identity and the requested "
            "background subject."
        )
        result = self.client.invoke_task(
            self.settings.agent_slug,
            self.settings.task_refine_slug,
            context=context,
            attachments=[Attachment(data=avatar_bytes, content_type=avatar_content_type)],
        )
        return StepResult.from_execution("refine", result)

    # ---- T5: validate the final avatar before it is submitted to HR --------

    def validate(
        self,
        avatar_bytes: bytes,
        avatar_content_type: str,
        background_prompt: str,
    ) -> StepResult:
        context = (
            f"The employee's requested background theme was: '{background_prompt}'.\n\n"
            "Review the attached final avatar for workplace-appropriateness, identity-"
            "distortion/artifacts, and recognizable copyrighted IP, then give an overall "
            "PUBLISH or DO NOT PUBLISH verdict."
        )
        result = self.client.invoke_task(
            self.settings.agent_slug,
            self.settings.task_validate_slug,
            context=context,
            attachments=[Attachment(data=avatar_bytes, content_type=avatar_content_type)],
        )
        return StepResult.from_execution("validate", result)

    # ---- the full T2->T3->T4->T5 chain, in one call ------------------------

    def run_full_cycle(
        self,
        headshot_bytes: bytes,
        headshot_content_type: str,
        background_prompt: str,
        style_book: str,
    ) -> dict[str, StepResult]:
        """Runs generate -> compare -> refine -> validate as one chained
        sequence: each step's output attachment/text feeds directly into
        the next step's input, per the project's chaining requirement.
        Returns all four StepResults keyed by step name so the caller can
        display/audit each one, plus use the final refined image."""
        steps: dict[str, StepResult] = {}

        steps["generate"] = self.generate(
            headshot_bytes, headshot_content_type, background_prompt, style_book
        )
        if not steps["generate"].succeeded or not steps["generate"].output_image:
            return steps

        steps["compare"] = self.compare(
            steps["generate"].output_image,
            steps["generate"].output_image_content_type or headshot_content_type,
            style_book,
            background_prompt,
        )

        steps["refine"] = self.refine(
            steps["generate"].output_image,
            steps["generate"].output_image_content_type or headshot_content_type,
            style_book,
            steps["compare"].output_text or "(no comparison notes produced)",
        )
        if not steps["refine"].succeeded or not steps["refine"].output_image:
            return steps

        steps["validate"] = self.validate(
            steps["refine"].output_image,
            steps["refine"].output_image_content_type or headshot_content_type,
            background_prompt,
        )
        return steps
