"""Re-measure declared placement constraints on the delivered board (L4-VER-006).

KiCad's rule language cannot express module placement intent (``constrain_edge``,
``constrain_distance_min`` / ``_max``, ``constrain_exact_center``), so the delivered rules file
used to carry them as ``# Note: Unhandled constraint kind`` comments and nothing checked them.
Here every such constraint is resolved to reference designators at compile time
(``<project>.openhac-constraints.json``) and re-measured from the delivered ``.kicad_pcb``
alone: footprint bodies are rebuilt from the file's pads and graphics, without pcbnew and
without the placement code that produced them.

Measures (the placer's own definitions):

* ``distance_min``: smallest edge-to-edge gap between the two groups' footprint bodies.
* ``distance_max``: distance between the centres of the two groups' bounding boxes.
* ``edge``: the group's body reaches within ``EDGE_TOL_MM`` of that board edge.
* ``exact_center``: the group's centre lies within ``CENTER_TOL_MM`` of the board's centre.
"""

from __future__ import annotations

import json
import logging
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger("openhac.constraint_verify")

PLACEMENT_KINDS = ("edge", "distance_min", "distance_max", "exact_center")
EDGE_TOL_MM = 1.5  # body within this of the edge (the layout keeps a 0.5 mm margin)
CENTER_TOL_MM = 1.0
PLUG_RULE = "PLA-002"  # L4-PLA-002; lifted with Board.waive
PLUG_LOPSIDED = 0.15  # pads this far off centre (share of the depth) mark a side-entry connector
Box = tuple[float, float, float, float]


class UnhandledConstraintError(ValueError):
    """A declared constraint kind that nothing translates or re-measures."""


@dataclass
class ConstraintCheck:
    kind: str
    label: str
    required: str
    measured: str
    state: str  # pass | fail | not_run
    reason: str = ""


# -- compile side: resolve constraints to reference designators ---------------------------


def _refs(item: Any) -> list[str]:
    from openhac.compiler.global_place import _module_refs
    from openhac.core.module import Module

    if isinstance(item, Module):
        return sorted(_module_refs(item))
    part = getattr(item, "part", None) or item
    ref = str(getattr(part, "ref", "") or getattr(part, "refdes", "") or "")
    return [ref] if ref else []


def _name(item: Any) -> str:
    return str(getattr(item, "name", None) or getattr(getattr(item, "part", None), "ref", None) or item)


def resolve_constraints(board: Any) -> list[dict]:
    """Placement constraints as plain records with reference designators."""
    out: list[dict] = []
    for c in list(getattr(board, "constraints", None) or []):
        if not isinstance(c, dict):
            continue
        kind = str(c.get("type") or "").lower()
        args = tuple(c.get("args") or ())
        if kind not in PLACEMENT_KINDS:
            continue
        if kind == "edge" and len(args) >= 2:
            out.append({"kind": kind, "label": f"{_name(args[0])} on {str(args[1]).upper()}",
                        "a": _refs(args[0]), "edge": str(args[1]).upper()})
        elif kind in ("distance_min", "distance_max") and len(args) >= 3:
            out.append({"kind": kind, "label": f"{_name(args[0])} / {_name(args[1])}",
                        "a": _refs(args[0]), "b": _refs(args[1]), "value_mm": float(args[2])})
        elif kind == "exact_center" and args:
            out.append({"kind": kind, "label": _name(args[0]), "a": _refs(args[0])})
    return out + [{"kind": "plug_access", "label": r, "a": [r]} for r in _connector_refs(board)]


def _connector_refs(board: Any) -> list[str]:
    from openhac.compiler.global_place import plan_from_board

    return sorted(plan_from_board(board).connectors) if hasattr(board, "_get_all_modules") else []


def write_constraints(board: Any, path: str | Path) -> list[dict]:
    recs = resolve_constraints(board)
    Path(path).write_text(json.dumps({"constraints": recs}, indent=2) + "\n", encoding="utf-8")
    return recs


# -- delivered side: footprint bodies from the .kicad_pcb ---------------------------------


def _num(node: Any, i: int, default: float = 0.0) -> float:
    try:
        return float(node[i])
    except (IndexError, TypeError, ValueError):
        return default


def _child(node: list, tag: str) -> list | None:
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == tag:
            return c
    return None


def _children(node: list, tag: str) -> list[list]:
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == tag]


def _local_points(fp: list, fp_rot: float = 0.0) -> list[tuple[float, float]]:
    """Footprint-local points outlining its body: pads (as rectangles) and graphics.
    A pad's angle in the file is absolute (it includes the footprint's rotation)."""
    pts: list[tuple[float, float]] = []
    for pad in _children(fp, "pad"):
        at, size = _child(pad, "at"), _child(pad, "size")
        if at is None:
            continue
        px, py, prot = _num(at, 1), _num(at, 2), _num(at, 3)
        sw, sh = (_num(size, 1), _num(size, 2)) if size is not None else (0.0, 0.0)
        r = math.radians(prot - fp_rot)
        for dx, dy in ((-sw / 2, -sh / 2), (sw / 2, -sh / 2), (sw / 2, sh / 2), (-sw / 2, sh / 2)):
            pts.append((px + dx * math.cos(r) + dy * math.sin(r), py - dx * math.sin(r) + dy * math.cos(r)))
    for tag in ("fp_line", "fp_rect", "fp_arc", "fp_poly", "fp_circle"):
        for g in _children(fp, tag):
            layer = _child(g, "layer")
            if layer is not None and str(layer[1]).endswith(("SilkS", "Fab", "User", "Comments")):
                continue  # body = copper + courtyard; silk / fab text varies by library
            for key in ("start", "end", "mid", "center"):
                p = _child(g, key)
                if p is not None:
                    pts.append((_num(p, 1), _num(p, 2)))
            if tag == "fp_circle":
                c, e = _child(g, "center"), _child(g, "end")
                if c is not None and e is not None:
                    rad = math.hypot(_num(e, 1) - _num(c, 1), _num(e, 2) - _num(c, 2))
                    pts += [(_num(c, 1) - rad, _num(c, 2) - rad), (_num(c, 1) + rad, _num(c, 2) + rad)]
            ptsn = _child(g, "pts")
            if ptsn is not None:
                pts += [(_num(xy, 1), _num(xy, 2)) for xy in _children(ptsn, "xy")]
    return pts


def footprint_boxes(pcb_text: str) -> tuple[dict[str, Box], Box | None]:
    """``ref -> body box`` (board mm) for every footprint, and the Edge.Cuts box."""
    from openhac.util.sexpr import parse

    root = parse(pcb_text)
    boxes: dict[str, Box] = {}
    for fp in _children(root, "footprint"):
        at = _child(fp, "at")
        if at is None:
            continue
        x, y, rot = _num(at, 1), _num(at, 2), _num(at, 3)
        ref = ""
        for prop in _children(fp, "property"):
            if len(prop) > 2 and prop[1] == "Reference":
                ref = str(prop[2])
        if not ref:
            for t in _children(fp, "fp_text"):
                if len(t) > 2 and t[1] == "reference":
                    ref = str(t[2])
        pts = _local_points(fp, rot)
        if not ref or not pts:
            continue
        r = math.radians(rot)
        world = [(x + px * math.cos(r) + py * math.sin(r), y - px * math.sin(r) + py * math.cos(r)) for px, py in pts]
        boxes[ref] = (min(p[0] for p in world), min(p[1] for p in world),
                      max(p[0] for p in world), max(p[1] for p in world))
    edge_pts: list[tuple[float, float]] = []
    for tag in ("gr_line", "gr_rect", "gr_arc", "gr_poly", "gr_circle"):
        for g in _children(root, tag):
            layer = _child(g, "layer")
            if layer is None or str(layer[1]) != "Edge.Cuts":
                continue
            for key in ("start", "end", "mid", "center"):
                p = _child(g, key)
                if p is not None:
                    edge_pts.append((_num(p, 1), _num(p, 2)))
            ptsn = _child(g, "pts")
            if ptsn is not None:
                edge_pts += [(_num(xy, 1), _num(xy, 2)) for xy in _children(ptsn, "xy")]
    edge = ((min(p[0] for p in edge_pts), min(p[1] for p in edge_pts),
             max(p[0] for p in edge_pts), max(p[1] for p in edge_pts)) if edge_pts else None)
    return boxes, edge


def pad_centres(pcb_text: str) -> dict[str, tuple[float, float]]:
    """``ref -> mean pad position`` (board mm)."""
    from openhac.util.sexpr import parse

    out: dict[str, tuple[float, float]] = {}
    for fp in _children(parse(pcb_text), "footprint"):
        at = _child(fp, "at")
        ref = next((str(p[2]) for p in _children(fp, "property") if len(p) > 2 and p[1] == "Reference"), "")
        pads = [a for p in _children(fp, "pad") if len(p) > 1 and p[1] and (a := _child(p, "at")) is not None]
        if at is None or not ref or not pads:
            continue
        mx, my = sum(_num(p, 1) for p in pads) / len(pads), sum(_num(p, 2) for p in pads) / len(pads)
        r = math.radians(_num(at, 3))
        out[ref] = (_num(at, 1) + mx * math.cos(r) + my * math.sin(r), _num(at, 2) - mx * math.sin(r) + my * math.cos(r))
    return out


def check_plug_access(refs: list[str], boxes: dict[str, Box], centres: dict[str, tuple[float, float]],
                      edge: Box | None) -> list[ConstraintCheck]:
    """A connector plugged in from the side must have its open side at the board edge.

    Its pads sit towards one end and the plug enters at the other (USB, barrel jack, right-angle
    header). Connectors with evenly spread pads take the plug from above and need no edge."""
    out: list[ConstraintCheck] = []
    for ref in refs:
        if ref not in boxes or ref not in centres or edge is None:
            continue  # a part that is not on the board is the parity check's finding
        x0, y0, x1, y1 = boxes[ref]
        cx, cy = centres[ref]
        fx, fy = (cx - (x0 + x1) / 2) / ((x1 - x0) or 1.0), (cy - (y0 + y1) / 2) / ((y1 - y0) or 1.0)
        if max(abs(fx), abs(fy)) <= PLUG_LOPSIDED:
            continue
        if abs(fx) > abs(fy):
            side, dist = ("LEFT", x0 - edge[0]) if fx > 0 else ("RIGHT", edge[2] - x1)
        else:
            side, dist = ("TOP", y0 - edge[1]) if fy > 0 else ("BOTTOM", edge[3] - y1)
        out.append(ConstraintCheck("plug_access", f"{ref} opens to {side}", f"within {EDGE_TOL_MM:g} mm of the board edge",
                                   f"{dist:.2f} mm", "pass" if dist <= EDGE_TOL_MM + 1e-3 else "fail"))
    return out


def _union(boxes: list[Box]) -> Box:
    return (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


def _gap(a: Box, b: Box) -> float:
    dx = max(0.0, max(a[0], b[0]) - min(a[2], b[2]))
    dy = max(0.0, max(a[1], b[1]) - min(a[3], b[3]))
    return math.hypot(dx, dy)


def check(records: list[dict], boxes: dict[str, Box], edge: Box | None) -> list[ConstraintCheck]:
    out: list[ConstraintCheck] = []
    for rec in records:
        kind, label = rec["kind"], rec.get("label", "")
        a = [boxes[r] for r in rec.get("a", []) if r in boxes]
        b = [boxes[r] for r in rec.get("b", []) if r in boxes]
        missing = [r for r in rec.get("a", []) + rec.get("b", []) if r not in boxes]
        if not a or (kind.startswith("distance") and not b) or (kind in ("edge", "exact_center") and edge is None):
            out.append(ConstraintCheck(kind, label, "", "", "not_run",
                                       f"not on the board: {', '.join(missing) or 'no footprints / outline'}"))
            continue
        if kind == "distance_min":
            gap = min(_gap(x, y) for x in a for y in b)
            ok = gap >= rec["value_mm"] - 1e-3
            out.append(ConstraintCheck(kind, label, f">= {rec['value_mm']:g} mm edge to edge", f"{gap:.2f} mm",
                                       "pass" if ok else "fail"))
        elif kind == "distance_max":
            ua, ub = _union(a), _union(b)
            d = math.hypot((ua[0] + ua[2] - ub[0] - ub[2]) / 2, (ua[1] + ua[3] - ub[1] - ub[3]) / 2)
            ok = d <= rec["value_mm"] + 1e-3
            out.append(ConstraintCheck(kind, label, f"<= {rec['value_mm']:g} mm centre to centre", f"{d:.2f} mm",
                                       "pass" if ok else "fail"))
        elif kind == "edge":
            assert edge is not None
            u = _union(a)
            side = rec["edge"]
            dist = {"LEFT": u[0] - edge[0], "RIGHT": edge[2] - u[2], "TOP": u[1] - edge[1],
                    "BOTTOM": edge[3] - u[3]}.get(side)
            if dist is None:
                out.append(ConstraintCheck(kind, label, side, "", "not_run", f"unknown edge {side!r}"))
                continue
            out.append(ConstraintCheck(kind, label, f"within {EDGE_TOL_MM:g} mm of {side}", f"{dist:.2f} mm",
                                       "pass" if dist <= EDGE_TOL_MM + 1e-3 else "fail"))
        elif kind == "exact_center":
            assert edge is not None
            u = _union(a)
            d = math.hypot((u[0] + u[2] - edge[0] - edge[2]) / 2, (u[1] + u[3] - edge[1] - edge[3]) / 2)
            out.append(ConstraintCheck(kind, label, f"centre within {CENTER_TOL_MM:g} mm", f"{d:.2f} mm off",
                                       "pass" if d <= CENTER_TOL_MM + 1e-3 else "fail"))
    return out


def verify_constraints(pcb_path: str | Path, constraints_path: str | Path) -> list[ConstraintCheck]:
    """Re-measure every recorded constraint on the delivered board."""
    recs = json.loads(Path(constraints_path).read_text(encoding="utf-8")).get("constraints") or []
    text = Path(pcb_path).read_text(encoding="utf-8")
    boxes, edge = footprint_boxes(text)
    plugs = [r for rec in recs if rec.get("kind") == "plug_access" for r in rec.get("a", [])]
    return (check([r for r in recs if r.get("kind") != "plug_access"], boxes, edge)
            + check_plug_access(plugs, boxes, pad_centres(text), edge))


def write_report(results: list[ConstraintCheck], path: str | Path) -> None:
    Path(path).write_text(json.dumps({"checks": [asdict(r) for r in results]}, indent=2) + "\n", encoding="utf-8")


__all__ = [
    "PLACEMENT_KINDS", "ConstraintCheck", "UnhandledConstraintError", "check", "check_plug_access", "footprint_boxes", "pad_centres",
    "resolve_constraints", "verify_constraints", "write_constraints", "write_report",
]
