"""Pytest bootstrapping.

The project is deliberately packaging-free: ``main.py`` inserts ``src/`` on
``sys.path`` itself, and this file does the same for the test suite so the
tests run from a fresh checkout without an editable install or ``PYTHONPATH``.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))


@pytest.fixture(autouse=True)
def _release_log_file_handles():
    """Close any logger a test forgot to shut down.

    Windows refuses to delete a temporary directory while a log/CSV file is
    still open, so a missing ``Application.shutdown()`` in a test must not
    leak into an unrelated later test's teardown. Production code closes its
    own loggers; this is the test-harness backstop.
    """
    yield
    from usv.logging import ControlLoopLogger, StructuredLogger

    StructuredLogger.close_all()
    ControlLoopLogger.close_all()

