"""Console-script wrapper (`usv-run`) that shares the same CLI as main.py.

After a successful `pip install -e .`, the `usv-run` command is available
and runs the same argument parsing / orchestration as `python main.py`.
"""

from __future__ import annotations


def main() -> None:
    from usv.cli import run_main

    raise SystemExit(run_main())
