#!/usr/bin/env python3
"""Re-vendor the shared wire protocol into the screen_pi bundle.

The screen Pi must run on its own Pi with no dependency on the boat's
source tree, so ``screen_pi/gslink/protocol.py`` is a copy of
``boat_pi/src/usv/link/protocol.py``. Copies rot, so this script makes the
refresh a one-liner and a parity test enforces it in CI.

    python screen_pi/sync_protocol.py           # copy + report
    python screen_pi/sync_protocol.py --check    # exit 1 if out of sync
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SOURCE = REPO / "boat_pi" / "src" / "usv" / "link" / "protocol.py"
TARGET = HERE / "gslink" / "protocol.py"

BANNER = (
    "# AUTO-GENERATED — byte-identical copy of boat_pi/src/usv/link/protocol.py\n"
    "# Do not edit. Run: python screen_pi/sync_protocol.py\n"
)


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check() -> bool:
    if not SOURCE.is_file():
        print(f"FAIL: source protocol not found at {SOURCE}")
        return False
    if not TARGET.is_file():
        print(f"FAIL: vendored protocol missing at {TARGET}")
        return False
    if _sha(SOURCE) != _sha(TARGET):
        print("FAIL: gslink/protocol.py has drifted from boat_pi/src/usv/link/protocol.py")
        print(f"  source sha256: {_sha(SOURCE)}")
        print(f"  vendored sha256: {_sha(TARGET)}")
        print("  fix: python screen_pi/sync_protocol.py")
        return False
    return True


def sync() -> int:
    if not SOURCE.is_file():
        print(f"error: source protocol not found at {SOURCE}")
        return 1
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(SOURCE, TARGET)
    print(f"synced {SOURCE.relative_to(REPO)} -> {TARGET.relative_to(REPO)}")
    print(f"  sha256: {_sha(TARGET)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the copy is current instead of rewriting it",
    )
    args = parser.parse_args(argv)
    if args.check:
        ok = check()
        print("protocol copies are in sync" if ok else "protocol copies differ")
        return 0 if ok else 1
    return sync()


if __name__ == "__main__":
    raise SystemExit(main())