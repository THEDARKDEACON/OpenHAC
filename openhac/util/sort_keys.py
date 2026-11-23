from __future__ import annotations

import re

_SPLIT_NUM_RE = re.compile(r"(\d+)")


def natural_key(s: str) -> tuple:
    """Case-insensitive 'natural' sort key (numbers sort numerically).

    Example: R2 < R10, U9 < U12.

    Each chunk is tagged so a number and a word in the same position still compare
    (``3V3`` vs ``VBUS_5V``); numbers sort before words, as digits do in ASCII. Untagged
    keys raised ``TypeError`` there, which crashed SPICE generation for any board with
    both kinds of rail name.
    """
    raw = (s or "").strip()
    out: list[tuple[int, int, str]] = []
    for p in _SPLIT_NUM_RE.split(raw):
        if not p:
            continue
        out.append((0, int(p), "") if p.isdigit() else (1, 0, p.upper()))
    return tuple(out)

