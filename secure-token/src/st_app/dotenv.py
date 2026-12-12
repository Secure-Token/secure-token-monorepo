"""Load the repository's .env into os.environ for local runs (stdlib only).

Values already in the environment win, so Compose/CI/shell settings are never overridden. Skipped under pytest so
tests never pick up a developer's real API keys, and when ST_SKIP_DOTENV is set.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


def load(path: Path = ENV_FILE) -> None:
    if "pytest" in sys.modules or os.getenv("ST_SKIP_DOTENV") or not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.removeprefix("export ").split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        else:  # unquoted: an inline comment is not part of the value ("KEY=   # note" means unset)
            value = value.split(" #", 1)[0].split("\t#", 1)[0].strip()
            if value.startswith("#"):
                value = ""
        if key.strip() and value:
            os.environ.setdefault(key.strip(), value)
