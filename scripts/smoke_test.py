"""Run this the moment you have real Endeavor credentials in
.streamlit/secrets.toml, before trusting the app end-to-end:

    python -m scripts.smoke_test

It does three things, in order, and tells you plainly where it got to:
1. Confirms auth works at all (token obtained, or static token accepted).
2. Confirms the test-case/experiment-creation calls work (the part that
   was fully verified during development).
3. The important one: tries to actually trigger a run and waits for it
   to complete - this is the open question noted in endeavor_client.py
   and the README. If step 3 fails, everything else in this app will
   still create experiments correctly, they just won't execute - that
   is the one thing to go chase down with whoever administers Endeavor.
"""
from __future__ import annotations

import sys

from src.config import load_settings
from src.endeavor_client import EndeavorClient, EndeavorError, ExperimentSpec


def main() -> int:
    settings = load_settings()
    client = EndeavorClient.from_settings(settings)

    print("[1/3] Checking auth...")
    try:
        client._request("GET", "/v2/notifications")
        print("      OK - credentials are accepted.")
    except EndeavorError as e:
        print(f"      FAILED - {e}")
        return 1

    print("[2/3] Creating a throwaway test case + draft experiment...")
    try:
        tc = client.create_testcase(
            task_id=settings.task_generate_id,
            title="smoke-test - delete me",
            context="Smoke test context.",
            context_type="text/plain",
            input_modality=["Text"],
            attachment_media_ids=[],
        )
        experiment_id = client.create_experiment(
            settings.task_generate_id, "smoke-test - delete me", "Created by scripts/smoke_test.py"
        )
        client.configure_experiment(
            experiment_id,
            ExperimentSpec(
                name="smoke-test",
                description="smoke-test",
                system_prompt="You are a test.",
                user_prompt_template="{{ .context }}",
                model_id="01M5KEYQP967CXXY9KR3NK9Z3G",
                input_modality=["Text"],
                output_modality=["Text"],
                input_context_type="text/plain",
                output_types=["text/plain"],
            ),
        )
        client.attach_testcase(experiment_id, tc["version_id"])
        print(f"      OK - experiment {experiment_id} created and configured.")
    except EndeavorError as e:
        print(f"      FAILED - {e}")
        return 1

    print("[3/3] Attempting to trigger the run (the open question)...")
    try:
        client.trigger_run(experiment_id)
        status = client.wait_for_completion(experiment_id, timeout_seconds=90)
        print(f"      OK - experiment reached status: {status}")
        print("\nAll good - the run-trigger question from the README is resolved.")
        client.delete_experiment(experiment_id)
        return 0
    except EndeavorError as e:
        print(f"      FAILED - {e}")
        print(
            "\nThis is the known open question (see README.md and "
            "src/endeavor_client.py). Experiment creation/configuration "
            "works, but nothing can actually start a run from a bearer-"
            "token client yet. Leave the throwaway experiment "
            f"{experiment_id} for inspection, or delete it manually in "
            "the Endeavor UI."
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
