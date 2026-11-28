"""Run this the moment you have real Endeavor credentials in
.streamlit/secrets.toml, before trusting the app end-to-end:

    python -m scripts.smoke_test

Confirms, in order:
1. Auth works at all (a bearer token was obtained and accepted).
2. The deployed Task 2 (Generate) endpoint can actually be invoked end
   to end - POST /api/{agent}/{task} with a tiny synthetic 1x1 PNG
   "headshot" and a throwaway background prompt, confirming both the
   request shape (inline base64 attachments, no "context" key needed
   when it's empty - though here we DO send one, since Generate expects
   Text+Image) and the response parsing (multipart/form-data with an
   "output" JSON part and an "image" binary part) work against your
   actual Endeavor instance and credentials.

This replaced the old create-testcase/create-experiment/configure/
attach/trigger-run/poll smoke test - see src/pipeline.py and
src/endeavor_client.py for why: every task is already deployed, so a
single invoke_task() call is the whole story now.
"""
from __future__ import annotations

import base64
import sys

from src.config import load_settings
from src.endeavor_client import Attachment, EndeavorClient, EndeavorError

# A minimal valid 1x1 transparent PNG - good enough to exercise the
# round trip without needing a real headshot on hand.
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY"
    "42YAAAAASUVORK5CYII="
)


def main() -> int:
    settings = load_settings()
    client = EndeavorClient.from_settings(settings)

    print("[1/2] Checking auth...")
    try:
        client._request("GET", "/v2/notifications")
        print("      OK - credentials are accepted.")
    except EndeavorError as e:
        print(f"      FAILED - {e}")
        return 1

    print(f"[2/2] Invoking the deployed '{settings.task_generate_slug}' task...")
    try:
        result = client.invoke_task(
            settings.agent_slug,
            settings.task_generate_slug,
            context="User Prompt for Background: 'a plain white studio backdrop, smoke test only'",
            attachments=[Attachment(data=_TINY_PNG, content_type="image/png")],
            timeout=90.0,
        )
        print(f"      outcome: {result.outcome}")
        print(f"      model:   {result.model}")
        if result.output_image:
            print(f"      OK - got back a generated image ({len(result.output_image)} bytes, "
                  f"{result.output_image_content_type}).")
        else:
            print("      WARNING - call succeeded but no image came back. Raw output_text:")
            print(f"      {result.output_text!r}")
            return 2
    except EndeavorError as e:
        print(f"      FAILED - {e}")
        return 1

    print("\nAll good - the deployed-task pipeline is reachable end to end.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
