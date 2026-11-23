"""Readability metrics for a generated ``.kicad_sch`` (and its hierarchical sheets).

KiCad ERC answers "is it electrically consistent"; these metrics answer "can a person read
it": overlapping text, overlapping symbols, text drawn over other symbols, items outside the
sheet frame or inside the title block, wires crossing each other or symbol bodies, and how
much of the connectivity is drawn as wires versus labels.

Geometry is approximate (text width from character count), which is enough to rank layouts
and to gate obvious defects (overlaps should be zero).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path

from openhac.util.sexpr import child, children, parse, walk, xy

# Paper sizes (landscape, mm) and the KiCad default worksheet geometry.
_PAPER = {"A5": (210, 148), "A4": (297, 210), "A3": (420, 297), "A2": (594, 420), "A1": (841, 594),
          "A0": (1189, 841), "A": (279.4, 215.9), "B": (431.8, 279.4), "C": (558.8, 431.8),
          "D": (863.6, 558.8), "E": (1117.6, 863.6)}
_FRAME_MARGIN = 10.0
_TITLE_BLOCK = (110.0, 32.0)
_CHAR_W = 1.0  # stroke-font advance per character / text height (kicad-cli 10 SVG: ~0.9-1.07)

Box = tuple[float, float, float, float]  # x0, y0, x1, y1


@dataclass
class SchematicQuality:
    sheets: int = 0
    symbols: int = 0
    power_symbols: int = 0
    wires: int = 0
    labels: int = 0
    text_overlaps: int = 0
    symbol_overlaps: int = 0
    text_over_symbols: int = 0
    outside_frame: int = 0
    in_title_block: int = 0
    wire_crossings: int = 0
    wires_through_symbols: int = 0
    wire_overlaps: int = 0  # collinear overlapping segments: joins nets that should be separate
    details: list[str] = field(default_factory=list)

    @property
    def defects(self) -> int:
        """Problems a reviewer would flag immediately; the gate target is 0."""
        return (self.text_overlaps + self.symbol_overlaps + self.text_over_symbols
                + self.outside_frame + self.in_title_block + self.wires_through_symbols
                + self.wire_overlaps)

    def as_dict(self) -> dict:
        d = asdict(self)
        d["defects"] = self.defects
        d["details"] = self.details[:50]
        return d


def _overlap(a: Box, b: Box, pad: float = 0.0) -> bool:
    return a[0] < b[2] - pad and b[0] < a[2] - pad and a[1] < b[3] - pad and b[1] < a[3] - pad


def _box(points) -> Box | None:
    pts = list(points)
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def _lib_body_boxes(lib_symbols) -> dict[str, Box]:
    """Body extents per lib_id in symbol coordinates (Y up), excluding pins."""
    out: dict[str, Box] = {}
    if lib_symbols is None:
        return out
    for sym in children(lib_symbols, "symbol"):
        name = sym[1]
        pts: list[tuple[float, float]] = []
        for kind in ("rectangle", "polyline", "arc", "circle", "bezier"):
            for g in walk(sym, kind):
                if kind == "rectangle":
                    pts += [xy(child(g, "start"))[:2], xy(child(g, "end"))[:2]]
                elif kind == "circle":
                    cx, cy = xy(child(g, "center"))[:2]
                    r = float((child(g, "radius") or [0, 0])[1])
                    pts += [(cx - r, cy - r), (cx + r, cy + r)]
                elif kind == "arc":
                    pts += [xy(child(g, k))[:2] for k in ("start", "mid", "end") if child(g, k)]
                else:
                    p = child(g, "pts")
                    pts += [xy(q)[:2] for q in children(p, "xy")] if p else []
        if not pts:  # pin-only symbols: use pin anchors
            pts = [xy(child(p, "at"))[:2] for p in walk(sym, "pin")]
        b = _box(pts)
        if b:
            out[name] = b
    return out


def _lib_pins(lib_symbols) -> dict[str, list[tuple[float, float, float]]]:
    """Pin connection points per lib_id: (x, y, angle toward the body), symbol coordinates."""
    out: dict[str, list[tuple[float, float, float]]] = {}
    if lib_symbols is None:
        return out
    for sym in children(lib_symbols, "symbol"):
        pins = []
        for p in walk(sym, "pin"):
            at = xy(child(p, "at"))
            if len(at) >= 2:
                pins.append((at[0], at[1], at[2] if len(at) > 2 else 0.0))
        out[sym[1]] = pins
    return out


def _sheet_point(x: float, y: float, at: tuple[float, ...], mirror: str | None) -> tuple[float, float]:
    if mirror == "x":
        y = -y
    elif mirror == "y":
        x = -x
    rot = math.radians(at[2] if len(at) > 2 else 0.0)
    xr = x * math.cos(rot) - y * math.sin(rot)
    yr = x * math.sin(rot) + y * math.cos(rot)
    return (at[0] + xr, at[1] - yr)


def _pin_exits(pins, at: tuple[float, ...], mirror: str | None) -> list[tuple[tuple[float, float], tuple[float, float]]]:
    """Sheet (connection point, outward direction) for each pin of a placed symbol."""
    out = []
    for px, py, ang in pins:
        cx, cy = _sheet_point(px, py, at, mirror)
        r = math.radians(ang)
        bx, by = _sheet_point(px + math.cos(r), py + math.sin(r), at, mirror)  # one step toward the body
        out.append(((cx, cy), (cx - bx, cy - by)))
    return out


def _leaves_pin(wire, exits) -> bool:
    """True when the wire starts at one of the symbol's pins and heads away from its body."""
    for end, other in ((wire[0], wire[1]), (wire[1], wire[0])):
        for (cx, cy), (dx, dy) in exits:
            if abs(end[0] - cx) < 0.01 and abs(end[1] - cy) < 0.01:
                if (other[0] - end[0]) * dx + (other[1] - end[1]) * dy > 0:
                    return True
    return False


def _place(box: Box, at: tuple[float, ...], mirror: str | None) -> Box:
    """Symbol-space box → sheet box (symbol Y is up, sheet Y is down)."""
    x0, y0, x1, y1 = box
    corners = [(x0, y0), (x1, y0), (x0, y1), (x1, y1)]
    ax, ay = at[0], at[1]
    rot = math.radians(at[2] if len(at) > 2 else 0.0)
    out = []
    for x, y in corners:
        if mirror == "x":
            y = -y
        elif mirror == "y":
            x = -x
        xr = x * math.cos(rot) - y * math.sin(rot)
        yr = x * math.sin(rot) + y * math.cos(rot)
        out.append((ax + xr, ay - yr))
    return _box(out)  # type: ignore[return-value]


def _text_box(text: str, at: tuple[float, ...], size: float, justify: set[str]) -> Box:
    w, h = max(1, len(text)) * size * _CHAR_W, size
    rot = int(round(at[2])) % 180 if len(at) > 2 else 0
    x, y = at[0], at[1]
    if rot == 90:  # vertical text: left-justified runs up, right-justified runs down
        if "left" in justify:
            return (x - h / 2, y - w, x + h / 2, y)
        if "right" in justify:
            return (x - h / 2, y, x + h / 2, y + w)
        return (x - h / 2, y - w / 2, x + h / 2, y + w / 2)
    x0 = x if "left" in justify else (x - w if "right" in justify else x - w / 2)
    y0 = y - h / 2
    return (x0, y0, x0 + w, y0 + h)


def _drawn_orientation(field_angle: float, sym_rot: float, justify: set[str]) -> tuple[float, set[str]]:
    """How KiCad draws a symbol field: its angle composes with the symbol rotation, and
    left/right justification mirrors when the combined angle is 180 or 270."""
    total = int(round(field_angle + sym_rot)) % 360
    if total in (180, 270):
        justify = {{"left": "right", "right": "left"}.get(j, j) for j in justify}
    return float(total % 180), justify


def _effects(node) -> tuple[float, set[str], bool]:
    eff = child(node, "effects")
    size, just, hidden = 1.27, set(), False
    if eff is not None:
        font = child(eff, "font")
        sz = child(font, "size") if font else None
        if sz:
            size = float(sz[1])
        j = child(eff, "justify")
        just = set(j[1:]) if j else set()
        hide = child(eff, "hide")
        hidden = hide is not None and (len(hide) == 1 or hide[1] == "yes")
        hidden = hidden or "hide" in eff
    hide = child(node, "hide")
    if hide is not None and (len(hide) == 1 or hide[1] == "yes"):
        hidden = True
    return size, just, hidden


def _segments_cross(a, b) -> bool:
    """Proper orthogonal crossing (not touching at endpoints)."""
    (ax0, ay0), (ax1, ay1) = a
    (bx0, by0), (bx1, by1) = b
    a_h, b_h = abs(ay0 - ay1) < 1e-6, abs(by0 - by1) < 1e-6
    if a_h == b_h:
        return False
    h, v = (a, b) if a_h else (b, a)
    (hx0, hy), (hx1, _) = h
    (vx, vy0), (_, vy1) = v
    return (min(hx0, hx1) + 1e-3 < vx < max(hx0, hx1) - 1e-3) and (min(vy0, vy1) + 1e-3 < hy < max(vy0, vy1) - 1e-3)


def _collinear_overlap(a, b) -> bool:
    """Two segments on the same line sharing more than an endpoint."""
    (ax0, ay0), (ax1, ay1) = a
    (bx0, by0), (bx1, by1) = b
    if abs(ay0 - ay1) < 1e-6 and abs(by0 - by1) < 1e-6 and abs(ay0 - by0) < 1e-6:
        lo, hi = max(min(ax0, ax1), min(bx0, bx1)), min(max(ax0, ax1), max(bx0, bx1))
        return hi - lo > 1e-3
    if abs(ax0 - ax1) < 1e-6 and abs(bx0 - bx1) < 1e-6 and abs(ax0 - bx0) < 1e-6:
        lo, hi = max(min(ay0, ay1), min(by0, by1)), min(max(ay0, ay1), max(by0, by1))
        return hi - lo > 1e-3
    return False


def _assess_sheet(path: Path, q: SchematicQuality, seen: set[Path]) -> None:
    if path in seen or not path.is_file():
        return
    seen.add(path)
    q.sheets += 1
    root = parse(path.read_text(encoding="utf-8", errors="replace"))
    paper = child(root, "paper")
    pw, ph = _PAPER.get(str(paper[1]) if paper else "A4", _PAPER["A4"])
    if paper and len(paper) > 2 and paper[1] == "User":
        pw, ph = float(paper[2]), float(paper[3])
    frame = (_FRAME_MARGIN, _FRAME_MARGIN, pw - _FRAME_MARGIN, ph - _FRAME_MARGIN)
    title = (frame[2] - _TITLE_BLOCK[0], frame[3] - _TITLE_BLOCK[1], frame[2], frame[3])
    bodies_lib = _lib_body_boxes(child(root, "lib_symbols"))
    pins_lib = _lib_pins(child(root, "lib_symbols"))
    exits: dict[str, list] = {}

    bodies: list[tuple[str, Box]] = []
    texts: list[tuple[str, str, Box]] = []  # (owner ref, text, box)
    for sym in children(root, "symbol"):
        lib = str((child(sym, "lib_id") or [None, ""])[1])
        at = xy(child(sym, "at"))
        mirror_n = child(sym, "mirror")
        ref = next((str(p[2]) for p in children(sym, "property") if p[1] == "Reference"), "?")
        is_power = lib.startswith("power:")
        q.power_symbols += is_power
        q.symbols += not is_power
        lb = bodies_lib.get(lib)
        if lb:
            bodies.append((ref, _place(lb, at, mirror_n[1] if mirror_n else None)))
            exits[ref] = _pin_exits(pins_lib.get(lib, []), at, mirror_n[1] if mirror_n else None)
        for prop in children(sym, "property"):
            if prop[1] not in ("Reference", "Value") or not str(prop[2]).strip():
                continue
            size, just, hidden = _effects(prop)
            if hidden:
                continue
            pat = xy(child(prop, "at"))
            angle, just = _drawn_orientation(pat[2] if len(pat) > 2 else 0.0, at[2] if len(at) > 2 else 0.0, just)
            texts.append((ref, str(prop[2]), _text_box(str(prop[2]), (pat[0], pat[1], angle), size, just)))
    for kind in ("label", "global_label", "hierarchical_label"):
        for lab in children(root, kind):
            q.labels += 1
            size, just, _ = _effects(lab)
            pad = size * 1.5 if kind != "label" else 0.0
            x0, y0, x1, y1 = _text_box(str(lab[1]), xy(child(lab, "at")), size, just or {"left"})
            # The flag sits at the connection point and the text runs away from it: pad the
            # far end fully and the anchor end by half. A right-justified (left-facing)
            # label was padded toward its pin, onto the part it connects to.
            if "right" in (just or set()):
                texts.append((f"{kind}:{lab[1]}", str(lab[1]), (x0 - pad, y0, x1 + pad / 2, y1)))
            else:
                texts.append((f"{kind}:{lab[1]}", str(lab[1]), (x0 - pad / 2, y0, x1 + pad, y1)))
    wires = []
    for w in children(root, "wire"):
        pts = [xy(p)[:2] for p in children(child(w, "pts"), "xy")]
        if len(pts) == 2:
            wires.append((pts[0], pts[1]))
    q.wires += len(wires)

    for i in range(len(texts)):
        for j in range(i + 1, len(texts)):
            if _overlap(texts[i][2], texts[j][2], pad=0.05):
                q.text_overlaps += 1
                q.details.append(f"{path.name}: text {texts[i][1]!r} overlaps {texts[j][1]!r}")
    for i in range(len(bodies)):
        for j in range(i + 1, len(bodies)):
            if _overlap(bodies[i][1], bodies[j][1], pad=0.1):
                q.symbol_overlaps += 1
                q.details.append(f"{path.name}: symbol {bodies[i][0]} overlaps {bodies[j][0]}")
    for owner, text, tb in texts:
        for ref, bb in bodies:
            if ref != owner and _overlap(tb, bb, pad=0.1):
                q.text_over_symbols += 1
                q.details.append(f"{path.name}: text {text!r} ({owner}) over symbol {ref}")
    for ref, bb in bodies:
        if not (frame[0] <= bb[0] and bb[2] <= frame[2] and frame[1] <= bb[1] and bb[3] <= frame[3]):
            q.outside_frame += 1
            q.details.append(f"{path.name}: symbol {ref} outside the sheet frame")
        elif _overlap(bb, title):
            q.in_title_block += 1
            q.details.append(f"{path.name}: symbol {ref} inside the title block")
    for i in range(len(wires)):
        for j in range(i + 1, len(wires)):
            if _segments_cross(wires[i], wires[j]):
                q.wire_crossings += 1
            elif _collinear_overlap(wires[i], wires[j]):
                q.wire_overlaps += 1
                q.details.append(f"{path.name}: overlapping wires at {wires[i][0]}")
        (x0, y0), (x1, y1) = wires[i]
        seg = (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))
        for ref, bb in bodies:
            # Decorations (e.g. LED arrows) can extend past a pin; a stub leaving that pin is fine.
            if _leaves_pin(wires[i], exits.get(ref, ())):
                continue
            if _overlap(seg if seg[0] != seg[2] and seg[1] != seg[3] else
                        (seg[0] - 0.01, seg[1] - 0.01, seg[2] + 0.01, seg[3] + 0.01), bb, pad=0.3):
                q.wires_through_symbols += 1
                q.details.append(f"{path.name}: wire {wires[i][0]}->{wires[i][1]} crosses symbol {ref}")
                break

    for sheet in children(root, "sheet"):
        fname = next((str(p[2]) for p in children(sheet, "property") if p[1] in ("Sheetfile", "Sheet file")), None)
        if fname:
            _assess_sheet(path.parent / fname, q, seen)


def assess_schematic(path: str | Path) -> SchematicQuality:
    q = SchematicQuality()
    _assess_sheet(Path(path), q, set())
    return q


if __name__ == "__main__":  # pragma: no cover
    import json
    import sys

    print(json.dumps(assess_schematic(sys.argv[1]).as_dict(), indent=2))
