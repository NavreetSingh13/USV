"""Console-script wrapper (`usv-run`) around the same entry point as the
repo-root `main.py`, for use after `pip install -e .`.
"""
from pathlib import Path
import sys

# Re-use the root main.py's argument parsing / orchestration logic.
_ROOT = Path(__file__).resolve().parents[2]


def main() -> int:
    sys.path.insert(0, str(_ROOT))
    import main as root_main  # the repo-root main.py

    return root_main.main()


if __name__ == "__main__":
    raise SystemExit(main())
