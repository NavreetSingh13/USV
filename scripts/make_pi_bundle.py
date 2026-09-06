#!/usr/bin/env python3
"""Build the self-contained Raspberry Pi deployment folder: ``pi/``.

The repository is deliberately packaging-free, so the Pi runs the exact
same files used for simulation/testing. This script assembles a clean,
self-contained folder that contains everything the boat needs (and nothing
it does not): the package, config, scripts, services, mission KMLs, tests,
and on-boat docs. The repo stays the single source of truth; ``pi/`` is
always a fresh copy.

Usage:
    python scripts/make_pi_bundle.py        # (re)build ./pi
    python scripts/make_pi_bundle.py -o boat    # build somewhere else

Then copy the folder to the Raspberry Pi and run from inside it:
    python3 main.py --no-simulate --hardware-test
    python3 main.py --no-simulate --headless --auto-start \
        --boundary missions/input/survey.kml
"""

from __future__ import annotations

import argparse
import shutil
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Sub-folders/files copied verbatim into the bundle.
_COPY_DIRS = [
    "src",  # the usv package (sim + real HAL)
    "config",  # deployment configuration (default + hardware.yaml)
    "scripts",  # run_survey.py, load_mission.py, setup_pi.sh
    "services",  # systemd unit template
    "missions",  # missions/input/*.kml (planned/ is excluded below)
    "tests",  # verification suite (run on the Pi with pytest)
    "docs",  # on-boat reference docs (hardware, troubleshooting)
]
_COPY_FILES = [
    "main.py",
    "conftest.py",
    "pytest.ini",
    "requirements.txt",
    "README.md",
]

# Always-ignore patterns: caches, generated artifacts, VCS.
_IGNORES: dict[str, list[str]] = {
    "*": [
        "__pycache__",
        "*.pyc",
        ".git",
        ".venv",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".coverage",
    ],
    "missions": ["planned", "completed", "archived", "output"],
    "docs": ["DESIGN_SPEC.md", "MISSION_PLANNING.md"],
}


# IGNORED pattern helper for shutil.copytree.
def _ignore_for(name: str) -> Callable[[str, list[str]], set[str]]:
    to_ignore = _IGNORES["*"]
    to_ignore += _IGNORES.get(name, [])
    return lambda _dir, names: set(to_ignore)


def build_bundle(dest: Path) -> None:
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)

    for name in _COPY_FILES:
        src = ROOT / name
        if src.is_file():
            shutil.copy2(src, dest / name)
        else:
            print(f"  !! missing {src}", file=sys.stderr)

    for name in _COPY_DIRS:
        src = ROOT / name
        if not src.is_dir():
            print(f"  !! missing {src}", file=sys.stderr)
            continue
        shutil.copytree(src, dest / name, ignore=_ignore_for(name))

    print(f"Raspberry Pi bundle assembled: {dest}")
    print("Deploy with:")
    print(f"    scp -r {dest} pi@<host>:~/usv")
    print("Then on the Pi (see TRANSFER_TO_PI.md for the full sequence):")
    print("    cd ~/usv && sudo bash scripts/setup_pi.sh && reboot")
    print("    python3 main.py --no-simulate --hardware-test")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "-o", "--out", default="pi", help="Output folder name (default: pi)"
    )
    args = parser.parse_args(argv)
    if not (ROOT / ".git").is_dir():
        print(
            "This looks like a deployed bundle, not the repository root — run "
            "make_pi_bundle.py from the repo (the folder that contains .git).",
            file=sys.stderr,
        )
        return 1
    build_bundle(ROOT / args.out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
