"""What KiCad's DRC says about the board a compile delivers, in words.

A handoff compile writes its files whatever state the board is in, and used to end with
"Compilation complete" either way: the microgrid controller had a short and 18 missing
connections, and neither the log's last line nor the post-report said so. This reads DRC's report
on the final board, under the final rules, and sorts it into what matters first: nets shorted
together, connections not made, then everything else by type.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

_NET = re.compile(r"\[([^\]]*)\]")
_REF = re.compile(r"\bof (\S+)")
# DRC reports a track running over a net tie's bar as a clearance error with no gap at all.
_TOUCHING = re.compile(r"actual 0(?:\.0+)? mm")
_SHORT_TYPES = frozenset({"shorting_items", "tracks_crossing"})


def _label(item: dict[str, Any]) -> str:
    """The net of a DRC item, or what it is when it has none."""
    text = str(item.get("description") or "")
    m = _NET.search(text)
    if m and m.group(1) and m.group(1) != "<no net>":
        return m.group(1)
    ref = _REF.search(text)
    return f"copper of {ref.group(1)}" if ref else "copper with no net"


def is_short(violation: dict[str, Any]) -> bool:
    kind = violation.get("type")
    if kind in _SHORT_TYPES:
        return True
    return kind == "clearance" and bool(_TOUCHING.search(str(violation.get("description") or "")))


def summarise(drc: dict[str, Any]) -> dict[str, Any]:
    """``{"shorts": [{"between", "errors", "at_mm"}], "unconnected": {net: n}, "other_errors": {type: n}, "warnings"}``."""
    shorts: dict[tuple[str, ...], dict[str, Any]] = {}
    other: Counter[str] = Counter()
    warnings = 0
    for v in drc.get("violations") or []:
        if v.get("severity", "error") != "error":
            warnings += 1
            continue
        if not is_short(v):
            other[str(v.get("type") or "?")] += 1
            continue
        items = v.get("items") or []
        key = tuple(sorted({_label(i) for i in items}))
        pos = (items[-1].get("pos") or {}) if items else {}
        rec = shorts.setdefault(key, {"between": list(key), "errors": 0,
                                      "at_mm": [pos.get("x"), pos.get("y")] if pos else None})
        rec["errors"] += 1
    open_nets: Counter[str] = Counter()
    for u in drc.get("unconnected_items") or []:
        open_nets[_label((u.get("items") or [{}])[0])] += 1
    return {
        "checked": True,
        "shorts": [shorts[k] for k in sorted(shorts)],
        "unconnected": dict(sorted(open_nets.items(), key=lambda kv: (-kv[1], kv[0]))),
        "other_errors": dict(other.most_common()),
        "warnings": warnings,
    }


def check_board(pcb_path: str | Path, report: str | Path | None = None) -> dict[str, Any]:
    """DRC *pcb_path* and summarise it; the raw report is saved to *report*."""
    from openhac.compiler.length_tune import _drc_json

    drc = _drc_json(str(pcb_path))
    if drc is None:
        return {"checked": False, "why": "kicad-cli did not produce a DRC report"}
    if report is not None:
        Path(report).write_text(json.dumps(drc, indent=2) + "\n", encoding="utf-8")
    return {**summarise(drc), "report": Path(report).name if report else None}


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def problems(check: dict[str, Any], *, routed: bool = True, missing_parts: int = 0) -> list[str]:
    """One phrase per kind of problem, worst first; empty when the board passed."""
    out = []
    if missing_parts:
        out.append(f"{_count(missing_parts, 'part')} not placed")
    if check.get("shorts"):
        out.append(_count(len(check["shorts"]), "short"))
    n_open = sum((check.get("unconnected") or {}).values())
    if n_open:
        out.append(_count(n_open, "missing connection") if routed else "not routed")
    n_other = sum((check.get("other_errors") or {}).values())
    if n_other:
        out.append(_count(n_other, "other DRC error"))
    return out


def detail_lines(check: dict[str, Any], *, routed: bool = True, limit: int = 12) -> list[str]:
    """The shorts and the nets with missing connections, one per line."""
    out = []
    for s in check.get("shorts") or []:
        at = s.get("at_mm")
        where = f" near ({at[0]:.1f}, {at[1]:.1f}) mm" if at and None not in at else ""
        names = s["between"] if len(s["between"]) > 1 else [*s["between"], "other copper"]
        out.append(f"short: {' and '.join(names)}{where}")
    nets = list((check.get("unconnected") or {}).items())
    if nets and routed:
        shown = ", ".join(f"{n} ({k})" if k > 1 else n for n, k in nets[:limit])
        out.append(f"missing connections: {shown}" + (f" and {_count(len(nets) - limit, 'more net')}" if len(nets) > limit else ""))
    if check.get("other_errors"):
        out.append("other DRC errors: " + ", ".join(f"{k} {n}" for k, n in check["other_errors"].items()))
    return out


def closing_message(check: dict[str, Any] | None, *, routed: bool = True, missing_parts: int = 0) -> tuple[bool, str]:
    """``(board is clean, last line of the compile)``."""
    if check is None:  # no board in this compile (schematic or preview profile)
        return True, "Compilation complete."
    if not check.get("checked"):
        return False, f"Files written, but the board was NOT checked: {check.get('why') or 'DRC did not run'}."
    found = problems(check, routed=routed, missing_parts=missing_parts)
    if not found:
        return True, "Compilation complete: KiCad DRC found no errors and every net is connected."
    report = f" Full list: {check['report']}" if check.get("report") else ""
    return False, f"Files written, but the board is NOT ready to make: {', '.join(found)}.{report}"


__all__ = ["check_board", "closing_message", "detail_lines", "is_short", "problems", "summarise"]
