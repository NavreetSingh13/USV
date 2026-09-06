"""Pytest bootstrapping.

The project is deliberately packaging-free: ``main.py`` inserts ``src/`` on
``sys.path`` itself, and this file does the same for the test suite so the
tests run from a fresh checkout without an editable install or ``PYTHONPATH``.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
