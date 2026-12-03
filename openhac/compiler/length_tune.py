"""Length matching after routing: meanders on the shorter nets of each matched group.

FreeRouting does not length-match, so a declared pair (``declare_diff_pair(...,
length_match_mm=...)`` / ``declare_length_match_intent``) came out 4+ mm apart on the RP2040 USB
pair against a 0.5 mm limit, and nothing corrected it. This pass adds the missing length:

1. each net's routed length is the sum of its track segments (as KiCad's skew rule measures);
2. for a net shorter than the longest by more than the tolerance, the longest straight segment
   with free room on one side gets a meander: square bumps of height ``h`` on a pitch ``s``,
   each bump adding ``2 h``, centred in the segment;
3. every new segment must keep the clearance (plus half widths) from other nets' copper and stay
   inside the board, else the next window / smaller pitch / other side is tried;
4. KiCad DRC is the judge afterwards: a net that could not be tuned stays a reported error.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger("openhac.length_tune")

Pt = tuple[float, float]
Rect = tuple[float, float, float, float]


@dataclass(frozen=True)
class Seg:
    net: str
    layer: int
    a: Pt
    b: Pt
    width: float

    @property
    def length(self) -> float:
        return math.dist(self.a, self.b)


@dataclass(frozen=True)
class Obstacle:
    net: str
    layer: int | None  # None: every copper layer (through-hole pad, via)
    rect: Rect  # copper extent; segments use their own distance below
    seg: Seg | None = None


def _pt_seg(p: Pt, a: Pt, b: Pt) -> float:
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = dx * dx + dy * dy
    t = 0.0 if L == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _seg_seg(a: Pt, b: Pt, c: Pt, d: Pt) -> float:
    def ccw(p: Pt, q: Pt, r: Pt) -> float:
        return (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])

    d1, d2, d3, d4 = ccw(c, d, a), ccw(c, d, b), ccw(a, b, c), ccw(a, b, d)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)):
        return 0.0
    return min(_pt_seg(a, c, d), _pt_seg(b, c, d), _pt_seg(c, a, b), _pt_seg(d, a, b))


def _seg_rect(a: Pt, b: Pt, r: Rect) -> float:
    if r[0] <= a[0] <= r[2] and r[1] <= a[1] <= r[3]:
        return 0.0
    corners = [(r[0], r[1]), (r[2], r[1]), (r[2], r[3]), (r[0], r[3])]
    return min(_seg_seg(a, b, corners[i], corners[(i + 1) % 4]) for i in range(4))


def meander(seg: Seg, extra: float, *, height: float, pitch: float, side: int) -> list[tuple[Pt, Pt]] | None:
    """Segments replacing *seg* that add *extra* mm: square bumps centred in the segment."""
    bumps = max(1, math.ceil(extra / (2 * height)))
    h = extra / (2 * bumps)
    span = bumps * 2 * pitch
    if span > seg.length - 2 * pitch:
        return None
    ux, uy = (seg.b[0] - seg.a[0]) / seg.length, (seg.b[1] - seg.a[1]) / seg.length
    nx, ny = -uy * side, ux * side
    t0 = (seg.length - span) / 2
    pts: list[Pt] = [seg.a]

    def at(t: float, off: float) -> Pt:
        return (seg.a[0] + ux * t + nx * off, seg.a[1] + uy * t + ny * off)

    t = t0
    pts.append(at(t, 0.0))
    for _ in range(bumps):
        pts += [at(t, h), at(t + pitch, h), at(t + pitch, 0.0), at(t + 2 * pitch, 0.0)]
        t += 2 * pitch
    pts.append(seg.b)
    out = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1) if math.dist(pts[i], pts[i + 1]) > 1e-9]
    return out


def clear_of(path: list[tuple[Pt, Pt]], seg: Seg, obstacles: list[Obstacle], clearance: float,
             outline: Rect | None) -> bool:
    w2 = seg.width / 2
    for a, b in path:
        if outline is not None and not all(outline[0] + w2 <= p[0] <= outline[2] - w2
                                           and outline[1] + w2 <= p[1] <= outline[3] - w2 for p in (a, b)):
            return False
        for o in obstacles:
            if o.net == seg.net or (o.layer is not None and o.layer != seg.layer):
                continue
            if o.seg is not None:
                if _seg_seg(a, b, o.seg.a, o.seg.b) < clearance + w2 + o.seg.width / 2:
                    return False
            elif _seg_rect(a, b, o.rect) < clearance + w2:
                return False
    return True


def plan_tuning(segs: list[Seg], extra: float, obstacles: list[Obstacle], *, clearance: float,
                outline: Rect | None = None, max_height: float = 1.0) -> tuple[Seg, list[tuple[Pt, Pt]]] | None:
    """The first clear meander adding *extra* mm on one of *segs* (longest segment first)."""
    for seg in sorted(segs, key=lambda s: -s.length):
        pitch_min = seg.width + clearance
        for pitch in (max(pitch_min, 3 * seg.width), max(pitch_min, 2 * seg.width), pitch_min):
            for height in (max_height, max_height * 0.6, max_height * 0.35):
                if height < seg.width + clearance:
                    continue
                for side in (1, -1):
                    path = meander(seg, extra, height=height, pitch=pitch, side=side)
                    if path and clear_of(path, seg, obstacles, clearance, outline):
                        return seg, path
    return None


# -- pcbnew ------------------------------------------------------------------------------


def matched_groups(board: Any) -> list[tuple[str, list[str], float]]:
    """``(name, nets, tolerance_mm)`` for every declared length-matched group."""
    out: list[tuple[str, list[str], float]] = []
    for rec in list(getattr(board, "_length_match_intents", None) or []):
        nets = [str(n) for n in (rec.get("nets") or []) if str(n)]
        if len(nets) >= 2:
            out.append((str(rec.get("name") or "_".join(nets)), nets, float(rec.get("tolerance_mm") or 0.5)))
    for dp in list(getattr(board, "_diff_pairs", None) or []):  # declare_diff_pair(..., length_match_mm=)
        tol = dp.get("length_match_mm")
        p, n = str(dp.get("pos") or dp.get("a") or ""), str(dp.get("neg") or dp.get("b") or "")
        if tol and p and n and not any({p, n} <= set(g[1]) for g in out):
            out.append((str(dp.get("name") or f"{p}_{n}"), [p, n], float(tol)))
    return out


def _unconnected_nets(pcb_path: str) -> set[str] | None:
    """Nets KiCad's DRC reports with unconnected items (None when kicad-cli is unavailable)."""
    import json
    import re
    import subprocess
    import tempfile
    from pathlib import Path

    from openhac.compiler.board_metrics import _kicad_cli

    cli = _kicad_cli()
    if not cli:
        return None
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "drc.json"
        subprocess.run([cli, "pcb", "drc", "--format", "json", "-o", str(rep), str(pcb_path)],
                       capture_output=True, text=True, timeout=600)
        if not rep.is_file():
            return None
        data = json.loads(rep.read_text())
    nets: set[str] = set()
    for u in data.get("unconnected_items") or []:
        for item in u.get("items") or []:
            m = re.search(r"\[([^\]]+)\]", str(item.get("description") or ""))
            if m:
                nets.add(m.group(1))
    return nets


def tune_lengths(pcb_path: str, board: Any, *, clearance: float = 0.2) -> list[str]:
    """Meander the short nets of each matched group in *pcb_path*. Returns a line per action."""
    groups = matched_groups(board)
    if not groups:
        return []
    import pcbnew

    open_nets = _unconnected_nets(pcb_path) or set()

    pcb = pcbnew.LoadBoard(str(pcb_path))
    mm = pcbnew.ToMM
    tracks = [t for t in pcb.GetTracks() if t.GetClass() == "PCB_TRACK"]
    by_net: dict[str, list[Any]] = {}
    for t in tracks:
        by_net.setdefault(str(t.GetNetname()), []).append(t)
    obstacles: list[Obstacle] = []
    for t in tracks:
        s = Seg(str(t.GetNetname()), int(t.GetLayer()), (mm(t.GetStart().x), mm(t.GetStart().y)),
                (mm(t.GetEnd().x), mm(t.GetEnd().y)), mm(t.GetWidth()))
        obstacles.append(Obstacle(s.net, s.layer, (0, 0, 0, 0), s))
    for v in pcb.GetTracks():
        if v.GetClass() == "PCB_VIA":
            r = mm(v.GetWidth()) / 2
            x, y = mm(v.GetPosition().x), mm(v.GetPosition().y)
            obstacles.append(Obstacle(str(v.GetNetname()), None, (x - r, y - r, x + r, y + r)))
    for fp in pcb.GetFootprints():
        for pad in fp.Pads():
            bb = pad.GetBoundingBox()
            th = int(pad.GetAttribute()) != int(getattr(pcbnew, "PAD_ATTRIB_SMD", 1))
            layer = None if th else (int(pcbnew.F_Cu) if pad.IsOnLayer(pcbnew.F_Cu) else int(pcbnew.B_Cu))
            obstacles.append(Obstacle(str(pad.GetNetname()), layer,
                                      (mm(bb.GetLeft()), mm(bb.GetTop()), mm(bb.GetRight()), mm(bb.GetBottom()))))
    try:
        eb = pcb.GetBoardEdgesBoundingBox()
        outline: Rect | None = (mm(eb.GetLeft()) + 0.3, mm(eb.GetTop()) + 0.3, mm(eb.GetRight()) - 0.3, mm(eb.GetBottom()) - 0.3)
    except Exception:  # noqa: BLE001
        outline = None

    def length(net: str) -> float:
        return sum(mm(t.GetLength()) for t in by_net.get(net, []))

    actions: list[str] = []
    changed = False
    for name, nets, tol in groups:
        unrouted = [n for n in nets if not by_net.get(n) or n in open_nets]
        if unrouted:
            # A partly routed net has no meaningful length: matching waits for complete routing.
            actions.append(f"{name}: {', '.join(unrouted)} not completely routed; length matching skipped")
            continue
        lengths = {n: length(n) for n in nets}
        target = max(lengths.values())
        for net, L in sorted(lengths.items()):
            extra = target - L
            if extra <= tol * 0.5:
                continue  # inside the window already (aim for the middle of the tolerance)
            segs = [Seg(net, int(t.GetLayer()), (mm(t.GetStart().x), mm(t.GetStart().y)),
                        (mm(t.GetEnd().x), mm(t.GetEnd().y)), mm(t.GetWidth())) for t in by_net[net]]
            plan = plan_tuning(segs, extra, obstacles, clearance=clearance, outline=outline)
            if plan is None:
                actions.append(f"{name}: {net} is {extra:.2f} mm short; no clear room for a meander")
                continue
            seg, path = plan
            old = next(t for t in by_net[net] if (mm(t.GetStart().x), mm(t.GetStart().y)) == seg.a
                       and (mm(t.GetEnd().x), mm(t.GetEnd().y)) == seg.b)
            pcb.Remove(old)
            for a, b in path:
                t = pcbnew.PCB_TRACK(pcb)
                t.SetNetCode(old.GetNetCode())
                t.SetLayer(old.GetLayer())
                t.SetWidth(old.GetWidth())
                t.SetStart(pcbnew.VECTOR2I(int(pcbnew.FromMM(a[0])), int(pcbnew.FromMM(a[1]))))
                t.SetEnd(pcbnew.VECTOR2I(int(pcbnew.FromMM(b[0])), int(pcbnew.FromMM(b[1]))))
                pcb.Add(t)
                obstacles.append(Obstacle(net, seg.layer, (0, 0, 0, 0), Seg(net, seg.layer, a, b, seg.width)))
            changed = True
            actions.append(f"{name}: {net} lengthened by {extra:.2f} mm with a meander ({len(path)} segments)")
    if changed:
        pcbnew.SaveBoard(str(pcb_path), pcb)
        from openhac.compiler.fab_design_settings import fill_copper_zones_file

        fill_copper_zones_file(str(pcb_path))
    for a in actions:
        logger.info("Length tuning: %s", a)
    return actions


__all__ = ["Obstacle", "Seg", "clear_of", "matched_groups", "meander", "plan_tuning", "tune_lengths"]
