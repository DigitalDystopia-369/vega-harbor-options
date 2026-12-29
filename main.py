"""Sandbox entrypoint for predicted-options-all-week-01 (program/v1, Python 3.13, stdlib only).

The grader runs this offline as `python3 -P -s /bot/main.py` with a read-only
repository at /bot and an empty writable /output.  This entry copies the signed
PREDICTED.json bind receipt to /output/PREDICTED.json and writes a small
manifest of the live strategy that produced the paper-trading record.

Live trading runs on the operator's own machine: `python strategy/bot.py`.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    src = bot_dir / "PREDICTED.json"
    dst = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(src, dst)
    except OSError as exc:
        print(f"PREDICTED.json could not be copied from {bot_dir}: {exc}", file=sys.stderr)
        return 1
    try:
        os.chmod(dst, 0o644)
    except OSError:
        pass
    manifest = {
        "entry": "predicted-options-all-week-01",
        "strategy": "vega-harbor-options",
        "files": ["PREDICTED.json", "strategy/bot.py", "strategy/signals.py", "strategy/risk.py", "strategy/quotes.py"],
        "live_command": "python strategy/bot.py",
    }
    manifest_path = output_dir / "entry_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    try:
        os.chmod(manifest_path, 0o644)
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
