"""Put the console's packages on ``sys.path`` so a checkout runs as-is.

This exists because the kiosk deliberately reuses ``screen_pi/gs`` rather
than forking it, and in a checkout those two live in sibling directories with
no installed package connecting them. In the deployed bundle the same problem
is solved by the layout instead, and this module finds nothing to do.

Imported for its side effect by :mod:`kiosk.main`, and it has to happen before
any ``from gs...`` import. Keeping it in one obvious place is better than
sprinkling ``sys.path`` edits through the modules that need them, or silently
depending on the current working directory.
"""

from __future__ import annotations

import sys
from pathlib import Path

#: screen_pi/
SCREEN_PI = Path(__file__).resolve().parent.parent
REPO = SCREEN_PI.parent

_SEARCH = (
    SCREEN_PI,                       # screen_pi/ (kiosk, gs, gslink)
    REPO / "boat_pi" / "src",        # boat_pi src for shared protocol
)


def ensure_importable() -> tuple[Path, ...]:
    """Make ``gs`` and the boat's ``usv`` importable. Returns what was added."""
    added: list[Path] = []
    for candidate in _SEARCH:
        if candidate.is_dir() and str(candidate) not in sys.path:
            sys.path.insert(0, str(candidate))
            added.append(candidate)
    return tuple(added)