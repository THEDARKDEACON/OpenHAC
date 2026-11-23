"""Copy the capability table from docs/CAPABILITY_MATRIX.md into README.md (DOC-003).

The matrix is the single place capability claims are made; the README embeds it between
``<!-- capability-matrix:start -->`` and ``<!-- capability-matrix:end -->``.

    python scripts/sync_capability_matrix.py          # rewrite README.md
    python scripts/sync_capability_matrix.py --check  # exit 1 if README.md is stale (CI)
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MATRIX = ROOT / "docs" / "CAPABILITY_MATRIX.md"
README = ROOT / "README.md"
START, END = "<!-- capability-matrix:start -->", "<!-- capability-matrix:end -->"


def matrix_table(text: str) -> str:
    rows = [line for line in text.splitlines() if line.startswith("|")]
    if len(rows) < 3:
        raise SystemExit(f"no table found in {MATRIX}")
    return "\n".join(rows)


def render(readme: str, table: str) -> str:
    head, sep, rest = readme.partition(START)
    _, sep2, tail = rest.partition(END)
    if not sep or not sep2:
        raise SystemExit(f"{README.name} is missing the {START} / {END} markers")
    return f"{head}{START}\n{table}\n{END}{tail}"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="fail if README.md is out of date")
    args = ap.parse_args(argv)
    current = README.read_text(encoding="utf-8")
    updated = render(current, matrix_table(MATRIX.read_text(encoding="utf-8")))
    if args.check:
        if updated != current:
            print("README.md capability table is stale: run python scripts/sync_capability_matrix.py")
            return 1
        return 0
    README.write_text(updated, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
