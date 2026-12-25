"""Dashboard journeys in a real browser. Needs the console_flow stack plus Node with Playwright and Chromium.

Set NODE_PATH if Playwright is installed globally, and ST_TEST_SHOTS to a folder to keep screenshots.
"""
import json
from pathlib import Path
import subprocess

from console_flow import run


def journey(base, owner_key, _other, upstream, _sql):
    # The disposable key goes over stdin, so it does not appear in the process list.
    subprocess.run(["node", str(Path(__file__).with_name("browser_flow.cjs"))], check=True, text=True,
                   input=json.dumps({"base": base, "key": owner_key, "upstream": upstream}))


if __name__ == "__main__":
    run(journey)
