#!/usr/bin/env python3
"""Application entry point.

    python main.py                              # interactive mission selector
    python main.py --boundary missions/input/survey.kml
    python main.py --simulate --boundary missions/input/survey.kml
    python main.py --headless --simulate --boundary missions/input/survey.kml
    python main.py --help

All CLI/orchestration logic lives in `usv.cli`; this file is a thin wrapper
so the repo root `python main.py` entry point works without installation.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from usv.cli import run_main

if __name__ == "__main__":
    raise SystemExit(run_main())
