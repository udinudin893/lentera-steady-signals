"""Sandbox entrypoint for predicted-predictions-week-01.

Runs offline with the Python standard library only. It copies the
bind-by-receipt file PREDICTED.json (next to this file) into the
grading output directory, creating that directory when needed.
The live trading bot is bot.py and runs outside the sandbox.
"""

import os
import shutil
import sys


def main() -> int:
    here = os.path.dirname(os.path.abspath(__file__))
    source = os.path.join(here, "PREDICTED.json")
    if not os.path.isfile(source):
        print(f"PREDICTED.json not found next to main.py: {source}", file=sys.stderr)
        return 1
    out_dir = os.environ.get("OUTPUT_DIR", "/output")
    os.makedirs(out_dir, exist_ok=True)
    dest = os.path.join(out_dir, "PREDICTED.json")
    shutil.copyfile(source, dest)
    print(f"copied {source} -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
