"""Structured schematic placement (SSO-040): real geometry, anchors and satellites, no overlaps.

Each symbol's footprint on the sheet ("envelope") is computed from its library geometry plus
everything drawn around it: reference/value text, pin stubs, power symbols and labels. Then:

1. Parts are grouped by module (one block per module, ordered in signal-flow columns).
2. Inside a block, multi-pin parts are anchors; each two-pin part that shares a net with an
   anchor pin becomes a satellite of that pin. It is rotated so its connecting pin faces the
   anchor pin, aligned with it (so the connection is one straight wire), and pushed outward
   until its envelope clears everything already placed.
3. Clusters (anchor + satellites) are shelf-packed into the block; blocks are stacked by
   flow column. Envelopes never intersect, so symbols, text and attachments cannot overlap.

The same field and attachment rules are used by ``build_ir`` so what is reserved here is what
gets drawn.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from openhac.schematic.decoupling import Decap, assign_decoupling, capacitance
from openhac.schematic.geometry import Box, symbol_geometry, to_world, world_dir
from openhac.schematic.util import (
    is_gnd_net_name,
    is_nc_net,
    iter_pins,
    module_field,
    net_name,
    net_openhac_type,
    part_ref,
    part_rotation_deg,
    sheet_field,
    snap,
)

STUB = 2.54
TEXT_H = 1.27
CHAR_W = TEXT_H * 1.0  # KiCad stroke font advance is ~0.9-1.07 x height
CLEAR = 1.27  # minimum clearance between envelopes
GRID = 2.54
#: Content starts below the power-flag row that build_ir draws at FLAG_ROW_Y_MM.
FLAG_ROW_Y_MM = 20.32
CONTENT_TOP_MM = 33.02

_SIDE = {(-1, 0): "left", (1, 0): "right", (0, -1): "top", (0, 1): "bottom"}


def text_w(text: str) -> float:
    return max(1, len(str(text))) * CHAR_W


def text_box(text: str, x: float, y: float, just: str = "center", vertical: bool = False) -> Box:
    w, h = text_w(text), TEXT_H
    if vertical:
        return (x - h / 2, y - w, x + h / 2, y) if just != "right" else (x - h / 2, y, x + h / 2, y + w)
    x0 = x if just == "left" else (x - w if just == "right" else x - w / 2)
    return (x0, y - h / 2, x0 + w, y + h / 2)


def union(boxes) -> Box | None:
    bs = [b for b in boxes if b]
    if not bs:
        return None
    return (min(b[0] for b in bs), min(b[1] for b in bs), max(b[2] for b in bs), max(b[3] for b in bs))


def grow(b: Box, d: float) -> Box:
    return (b[0] - d, b[1] - d, b[2] + d, b[3] + d)


def shift(b: Box, dx: float, dy: float) -> Box:
    return (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy)


def overlaps(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# ---------------------------------------------------------------------------------------
# Fields (Reference / Value)
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class FieldPos:
    x: float
    y: float
    just: str  # left | right | center


def field_layout(body: Box, pin_sides: set[str], ref: str, value: str) -> tuple[FieldPos, FieldPos]:
    """Reference and Value on a side of the body that has no pins."""
    x0, y0, x1, y1 = body
    cy = (y0 + y1) / 2
    cx = (x0 + x1) / 2
    gap = 1.27
    if "top" not in pin_sides and "bottom" not in pin_sides and ("left" in pin_sides or "right" in pin_sides):
        return FieldPos(cx, y0 - gap - TEXT_H / 2, "center"), FieldPos(cx, y1 + gap + TEXT_H / 2, "center")
    if "right" not in pin_sides:
        return FieldPos(x1 + gap, cy - TEXT_H * 0.75, "left"), FieldPos(x1 + gap, cy + TEXT_H * 0.75, "left")
    if "left" not in pin_sides:
        return FieldPos(x0 - gap, cy - TEXT_H * 0.75, "right"), FieldPos(x0 - gap, cy + TEXT_H * 0.75, "right")
    if "top" not in pin_sides:
        return FieldPos(cx, y0 - gap - TEXT_H * 2, "center"), FieldPos(cx, y0 - gap - TEXT_H / 2, "center")
    if "bottom" not in pin_sides:
        return FieldPos(cx, y1 + gap + TEXT_H / 2, "center"), FieldPos(cx, y1 + gap + TEXT_H * 2, "center")
    # Pins on every side: the body's upper-left corner, outside both pin rows.
    return FieldPos(x0 - gap, y0 - TEXT_H * 1.75, "right"), FieldPos(x0 - gap, y0 - TEXT_H * 0.25, "right")


def field_boxes(fr: FieldPos, fv: FieldPos, ref: str, value: str) -> list[Box]:
    return [text_box(ref, fr.x, fr.y, fr.just), text_box(value, fv.x, fv.y, fv.just)]


# ---------------------------------------------------------------------------------------
# Pin attachments (stubs, power symbols, labels)
# ---------------------------------------------------------------------------------------


def pin_kind(pin) -> tuple[str, str]:
    """('nc'|'power'|'label', text) for what will be drawn at this pin."""
    net = getattr(pin, "net", None)
    if net is None or is_nc_net(net):
        return "nc", ""
    nn = net_name(net)
    if net_openhac_type(net) in ("power", "gnd"):
        return "power", nn
    return "label", nn


def attachment_box(px: float, py: float, d: tuple[float, float], kind: str, text: str) -> Box:
    dx, dy = d
    ex, ey = px + dx * STUB, py + dy * STUB
    stub = union([(min(px, ex) - 0.3, min(py, ey) - 0.3, max(px, ex) + 0.3, max(py, ey) + 0.3)])
    if kind == "nc":
        return union([stub, (px - 1.0, py - 1.0, px + 1.0, py + 1.0)])  # type: ignore[return-value]
    tw = text_w(text)
    if kind == "power":
        tip_x, tip_y = ex + dx * 2.54, ey + dy * 2.54
        if dy != 0:  # vertical symbol, horizontal text centred past the tip
            ty = tip_y + dy * (TEXT_H * 0.9)
            sym = (ex - 1.5, min(ey, tip_y), ex + 1.5, max(ey, tip_y))
            return union([stub, sym, text_box(text, ex, ty)])  # type: ignore[return-value]
        tx = tip_x + dx * 0.6
        sym = (min(ex, tip_x), ey - 1.5, max(ex, tip_x), ey + 1.5)
        return union([stub, sym, text_box(text, tx, ey, "left" if dx > 0 else "right")])  # type: ignore[return-value]
    # label: text runs away from the pin
    if dy != 0:
        lab = (ex - TEXT_H / 2 - 0.3, min(ey, ey + dy * (tw + 0.6)), ex + TEXT_H / 2 + 0.3, max(ey, ey + dy * (tw + 0.6)))
    else:
        lab = (min(ex, ex + dx * (tw + 0.6)), ey - TEXT_H / 2 - 0.3, max(ex, ex + dx * (tw + 0.6)), ey + TEXT_H / 2 + 0.3)
    return union([stub, lab])  # type: ignore[return-value]


# ---------------------------------------------------------------------------------------
# Per-part geometry
# ---------------------------------------------------------------------------------------


@dataclass
class PartGeom:
    part: object
    body_local: Box  # symbol-local, Y up
    pins: list[tuple[object, float, float, tuple[float, float]]]  # (pin, lx, ly, outward_local)
    ref: str
    value: str

    def world(self, at: tuple[float, float], rot: float):
        body = _wbox(self.body_local, at, rot)
        pins = []
        for pin, lx, ly, od in self.pins:
            wx, wy = to_world((lx, ly), at, rot)
            pins.append((pin, wx, wy, world_dir(od, rot)))
        return body, pins

    def envelope(self, at: tuple[float, float], rot: float) -> Box:
        body, pins = self.world(at, rot)
        sides = {_SIDE.get(d, "right") for _p, _x, _y, d in pins}
        fr, fv = field_layout(body, sides, self.ref, self.value)
        boxes = [body, *field_boxes(fr, fv, self.ref, self.value)]
        for pin, wx, wy, d in pins:
            kind, text = pin_kind(pin)
            boxes.append(attachment_box(wx, wy, d, kind, text))
        return union(boxes)  # type: ignore[return-value]


def _wbox(local: Box, at, rot) -> Box:
    x0, y0, x1, y1 = local
    pts = [to_world(p, at, rot) for p in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
    return (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))


_LIB_DIR = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}


def part_geometry(part, resolver) -> PartGeom:
    from openhac.schematic.resolve import pin_offset, resolve_part_symbol

    lib_id = resolve_part_symbol(part).lib_id
    explicit = dict(getattr(resolver, "_explicit_libs", {}) or {})
    geom = symbol_geometry(lib_id, explicit) if lib_id else None
    pins = []
    for pin in iter_pins(part):
        lx, ly, prot = pin_offset(resolver, part, pin, symbol_name=lib_id)
        toward_body = _LIB_DIR.get(int(round(prot)) % 360, (1.0, 0.0))
        pins.append((pin, lx, ly, (-toward_body[0], -toward_body[1])))
    if geom is not None:
        body = geom.body
    else:  # no library geometry: the pin anchors' inner box
        xs = [p[1] for p in pins] or [-2.54, 2.54]
        ys = [p[2] for p in pins] or [-2.54, 2.54]
        body = (min(xs) + 2.54, min(ys), max(xs) - 2.54, max(ys))
        if body[0] >= body[2]:
            body = (min(xs) - 1.27, body[1], max(xs) + 1.27, body[3])
    from openhac.schematic.values import display_value

    return PartGeom(part, body, pins, part_ref(part), display_value(part) or part_ref(part))


# ---------------------------------------------------------------------------------------
# Placement
# ---------------------------------------------------------------------------------------


@dataclass
class Cluster:
    items: dict = field(default_factory=dict)  # part -> (x, y, rot), cluster-local
    boxes: list = field(default_factory=list)  # occupied boxes, cluster-local

    @property
    def env(self) -> Box:
        return union(self.boxes)  # type: ignore[return-value]


def _fits(box: Box, obstacles: list[Box]) -> bool:
    g = grow(box, CLEAR)
    return not any(overlaps(g, o) for o in obstacles)


def _rot_facing(geom: PartGeom, pin, want: tuple[float, float], prefer: float) -> float | None:
    local = next((od for p, _x, _y, od in geom.pins if p is pin), None)
    if local is None:
        return None
    for r in [prefer, *[a for a in (0.0, 90.0, 180.0, 270.0) if a != prefer]]:
        if world_dir(local, r) == want:
            return r
    return None


def _net_key(net) -> int:
    return id(net)


def _build_clusters(mod_parts: list, geoms: dict, rots: dict, decaps: dict | None = None) -> list[Cluster]:
    decaps = decaps or {}
    anchors = sorted([p for p in mod_parts if len(geoms[p].pins) > 2],
                     key=lambda p: (-len(geoms[p].pins), part_ref(p)))
    in_rows = {d.cap for a in anchors for d in decaps.get(a, [])}
    sats = [p for p in mod_parts if len(geoms[p].pins) <= 2 and p not in in_rows]
    anchor_pins: dict[int, list] = {}
    for a in anchors:
        for pin, *_rest in geoms[a].pins:
            net = getattr(pin, "net", None)
            if net is not None and not is_nc_net(net):
                anchor_pins.setdefault(_net_key(net), []).append((a, pin))

    owner: dict = {}
    for s in sorted(sats, key=part_ref):
        best = None
        for pin, *_rest in geoms[s].pins:
            net = getattr(pin, "net", None)
            if net is None or is_nc_net(net) or _net_key(net) not in anchor_pins:
                continue
            power = net_openhac_type(net) in ("power", "gnd") or is_gnd_net_name(net_name(net))
            cand = (power, anchor_pins[_net_key(net)][0], pin)
            if best is None or cand[0] < best[0]:
                best = cand
        if best is not None:
            owner[s] = (best[1][0], best[1][1], best[2])

    clusters = []
    for a in anchors:
        c = Cluster()
        at = (0.0, 0.0)
        c.items[a] = (0.0, 0.0, rots[a])
        c.boxes.append(geoms[a].envelope(at, rots[a]))
        _body, a_pins = geoms[a].world(at, rots[a])
        apos = {id(p): (x, y, d) for p, x, y, d in a_pins}
        mine = [s for s, (aa, _ap, _sp) in owner.items() if aa is a]
        mine.sort(key=lambda s: (_SIDE.get(apos[id(owner[s][1])][2], "z"), apos[id(owner[s][1])][1], apos[id(owner[s][1])][0]))
        for s in mine:
            _a, apin, spin = owner[s]
            px, py, d = apos[id(apin)]
            want = (-d[0], -d[1])
            r = _rot_facing(geoms[s], spin, want, rots[s])
            if r is None:
                continue
            g = geoms[s]
            slx, sly = next((x, y) for p, x, y, _o in g.pins if p is spin)
            off = to_world((slx, sly), (0.0, 0.0), r)
            placed = False
            for k in range(3, 80):
                dist = k * GRID
                sx, sy = px + d[0] * dist, py + d[1] * dist
                origin = (sx - off[0], sy - off[1])
                env = g.envelope(origin, r)
                wire = (min(px, sx) - 0.2, min(py, sy) - 0.2, max(px, sx) + 0.2, max(py, sy) + 0.2)
                if _fits(env, c.boxes):
                    c.items[s] = (origin[0], origin[1], r)
                    c.boxes += [env, wire]
                    placed = True
                    break
            if not placed:
                owner.pop(s, None)
        _place_decap_row(c, a, geoms, decaps.get(a, []))
        clusters.append(c)
    for s in sats:
        if s in owner and any(s in c.items for c in clusters):
            continue
        c = Cluster()
        c.items[s] = (0.0, 0.0, rots[s])
        c.boxes.append(geoms[s].envelope((0.0, 0.0), rots[s]))
        clusters.append(c)
    return clusters


_UP, _DOWN = (0.0, -1.0), (0.0, 1.0)


def _decap_row_above(anchor_pins, decaps: list[Decap]) -> bool:
    """Put the row on the side the IC's supply pins face: above when they point up."""
    rails = {id(d.rail_pin.net) for d in decaps}
    dirs = [d for p, _x, _y, d in anchor_pins if id(getattr(p, "net", None)) in rails]
    return dirs.count(_UP) > dirs.count(_DOWN)


CHAIN_PITCH = 7.62  # mm between capacitors hanging off one supply line


def _place_decap_chains(c: Cluster, anchor, geoms: dict, decaps: list[Decap], body: Box, a_pins) -> list[Decap]:
    """Hang a rail's capacitors off its supply pin's line, the way regulators are drawn::

        VIN ──┬──[VI  U1  VO]──┬── 3V3
              C               C
              ⏚               ⏚

    Used when the pin faces left or right with no other pin below it on that side (an LDO's
    VI / VO). The wiring pass joins the pin and the capacitors' rail pins with one line.
    Returns the capacitors left for the ordinary row.
    """
    rest = list(decaps)
    anchor_env = c.boxes[0] if c.boxes else None
    others = [b for b in c.boxes[1:]]
    for rail_id in sorted({id(d.rail_pin.net) for d in decaps}):
        group = [d for d in rest if id(d.rail_pin.net) == rail_id]
        pins = sorted(((x, y, dd) for p, x, y, dd in a_pins
                       if id(getattr(p, "net", None)) == rail_id and dd[1] == 0 and dd[0] != 0),
                      key=lambda t: (t[1], t[0]))
        pin = None
        for px, py, dd in pins:
            same_side_below = [q for q, qx, qy, qd in a_pins if qd == dd and py < qy <= py + 12.7]
            if not same_side_below:
                pin = (px, py, dd)
                break
        if pin is None or not group:
            continue
        px, py, dd = pin
        group.sort(key=lambda d: (capacitance(d.cap) or 1.0, part_ref(d.cap)))  # smallest nearest the pin
        x = px + dd[0] * (STUB * 2 + CHAIN_PITCH / 2)
        placed_any = False
        for d in group:
            g = geoms[d.cap]
            r = _rot_facing(g, d.rail_pin, _UP, 0.0)
            if r is None:
                continue
            loc = next((lx, ly) for q, lx, ly, _o in g.pins if q is d.rail_pin)
            off = to_world(loc, (0.0, 0.0), r)
            for _ in range(40):
                ox, oy = snap(x - off[0], GRID), py - off[1]
                env = g.envelope((ox, oy), r)
                clear_of_ic = not overlaps(grow(env, CLEAR), body)
                if clear_of_ic and _fits(env, others) and (anchor_env is None or not overlaps(env, grow(body, STUB * 2))):
                    break
                x += dd[0] * GRID
            else:
                continue
            c.items[d.cap] = (ox, oy, r)
            c.boxes.append(env)
            others.append(env)
            rest.remove(d)
            placed_any = True
            x += dd[0] * CHAIN_PITCH
        if placed_any:
            line = (min(px, x), py - 0.5, max(px, x), py + 0.5)
            c.boxes.append(line)
            others.append(line)
    return rest


def _place_decap_row(c: Cluster, anchor, geoms: dict, decaps: list[Decap]) -> None:
    """Draw an IC's decoupling capacitors as a row beside it: rail symbol up, GND down.

    This is the usual way engineers draw bypass capacitors: one capacitor per supply pin
    group, grouped by rail and bulk first, right next to the IC they serve. The rail and
    ground connections are made by power symbols, so no wire has to snake around the IC.
    """
    if not decaps:
        return
    body, a_pins = geoms[anchor].world((0.0, 0.0), c.items[anchor][2])
    decaps = _place_decap_chains(c, anchor, geoms, decaps, body, a_pins)
    if not decaps:
        return
    above = _decap_row_above(a_pins, decaps)
    rail_x: dict[int, float] = {}
    for p, x, _y, _d in a_pins:
        n = getattr(p, "net", None)
        if n is not None:
            rail_x.setdefault(id(n), x)
    order = sorted(decaps, key=lambda d: (rail_x.get(id(d.rail_pin.net), 0.0), d.rail,
                                          -capacitance(d.cap), part_ref(d.cap)))
    items = []
    for d in order:
        g = geoms[d.cap]
        r = _rot_facing(g, d.rail_pin, _UP, 0.0)
        r = 0.0 if r is None else r
        items.append((d.cap, r, g.envelope((0.0, 0.0), r)))
    widest = max(e[2] - e[0] for _p, _r, e in items)
    x_start = body[0]
    gap = CLEAR * 2
    # One row per rail (drawn as a ladder: rail line on top, ground line below), wrapping only
    # when a row gets much wider than the IC.
    limit = max(body[2] - body[0], 10 * (widest + gap))
    cursor = x_start
    edge = c.env[1] - gap if above else c.env[3] + gap  # the row's facing edge
    row_extent = edge
    rail_of = {d.cap: d.rail for d in order}
    current_rail = None
    for cap, r, env in items:
        w = env[2] - env[0]
        new_rail = current_rail is not None and rail_of[cap] != current_rail
        current_rail = rail_of[cap]
        if cursor > x_start and (new_rail or cursor + w > x_start + limit):
            cursor, edge = x_start, (row_extent - gap if above else row_extent + gap)
        ox = snap(cursor - env[0], GRID)
        oy = snap((edge - env[3]) if above else (edge - env[1]), GRID)
        step = -GRID if above else GRID
        for _ in range(80):
            placed = shift(env, ox, oy)
            if _fits(placed, c.boxes):
                break
            oy += step
        c.items[cap] = (ox, oy, r)
        c.boxes.append(placed)
        cursor = placed[2] + gap
        row_extent = min(row_extent, placed[1]) if above else max(row_extent, placed[3])


def _shelf_pack(clusters: list[Cluster], max_w: float) -> tuple[dict, Box]:
    """Rows of clusters, left to right; returns part -> (x, y, rot) and the block box."""
    out: dict = {}
    x = y = 0.0
    row_h = 0.0
    boxes = []
    for c in sorted(clusters, key=lambda c: -(c.env[3] - c.env[1])):
        e = c.env
        w, h = e[2] - e[0], e[3] - e[1]
        if x > 0 and x + w > max_w:
            x, y, row_h = 0.0, y + row_h + CLEAR * 4, 0.0
        dx = snap(x - e[0], GRID) + GRID
        dy = snap(y - e[1], GRID) + GRID
        for p, (px, py, r) in c.items.items():
            out[p] = (px + dx, py + dy, r)
        boxes.append(shift(e, dx, dy))
        x = shift(e, dx, dy)[2] + CLEAR * 4
        row_h = max(row_h, h + GRID)
    return out, union(boxes) or (0.0, 0.0, 0.0, 0.0)


BLOCK_GAP = 12.7
_LANDSCAPE_ASPECT = 1.45  # usable width / height of a landscape ISO sheet minus frame and title block


def _column_height(blocks) -> float:
    """Column height that makes the whole layout roughly landscape-shaped.

    Without a cap every flow column grows downward and a board with many small modules
    becomes one tall strip on a needlessly large sheet.
    """
    area = sum((b[3][2] - b[3][0] + BLOCK_GAP) * (b[3][3] - b[3][1] + BLOCK_GAP) for b in blocks)
    tallest = max((b[3][3] - b[3][1] for b in blocks), default=0.0)
    return max(tallest, math.sqrt(area / _LANDSCAPE_ASPECT))


def _block_place_mode() -> str:
    import os

    raw = (os.environ.get("OPENHAC_SCHEMATIC_BLOCK_PLACE") or "graph").strip().lower()
    return "columns" if raw in ("columns", "column", "flow") else "graph"


class _BlockBoard:
    """Module blocks as parts for :class:`openhac.compiler.global_place.GlobalPlacer`:
    the block box is the footprint and its parts' pin positions are the pads."""

    def __init__(self, blocks: list, geoms: dict):
        from openhac.schematic.util import net_name

        self.box: dict[str, Box] = {}
        self.pad: dict[str, list[tuple[str, str, float, float]]] = {}
        self.off: dict[str, tuple[float, float]] = {}
        for _c, mod, pos, box in blocks:
            self.box[mod] = box
            self.off[mod] = (0.0, 0.0)
            pads = []
            for p, (px, py, r) in pos.items():
                _body, pins = geoms[p].world((px, py), r)
                for pin, wx, wy, _d in pins:
                    net = getattr(pin, "net", None)
                    if net is not None and not is_nc_net(net) and net_name(net):
                        pads.append(("", net_name(net), wx, wy))
            self.pad[mod] = pads

    def refs(self) -> list[str]:
        return list(self.box)

    def pads(self, ref: str):
        ox, oy = self.off[ref]
        return [(n, net, x + ox, y + oy) for n, net, x, y in self.pad[ref]]

    def rect(self, ref: str) -> Box:
        ox, oy = self.off[ref]
        b = self.box[ref]
        return (b[0] + ox, b[1] + oy, b[2] + ox, b[3] + oy)

    def pose(self, ref: str) -> tuple[float, float, float]:
        return (*self.off[ref], 0.0)

    def set_pose(self, ref: str, x: float, y: float, rot: float) -> None:
        self.off[ref] = (x, y)


def _compact_blocks(board: _BlockBoard, rounds: int = 60) -> None:
    """Slide every block toward the biggest one (the hub) while it stays clear of the others.

    Placement leaves blocks wherever they were first legal; on a schematic, power nets barely
    tie blocks together, so nothing pulled them back in and sheets came out mostly empty.
    """
    refs = board.refs()
    if len(refs) < 2:
        return
    area = {m: (board.box[m][2] - board.box[m][0]) * (board.box[m][3] - board.box[m][1]) for m in refs}
    hub = max(refs, key=lambda m: (area[m], m))
    hb = board.rect(hub)
    hx, hy = (hb[0] + hb[2]) / 2, (hb[1] + hb[3]) / 2

    def clear(m: str, r: Box) -> bool:
        g = BLOCK_GAP
        return not any(r[0] < o[2] + g and o[0] < r[2] + g and r[1] < o[3] + g and o[1] < r[3] + g
                       for k, o in ((k, board.rect(k)) for k in refs if k != m))

    for _ in range(rounds):
        moved = False
        for m in sorted(refs, key=lambda k: -abs((board.rect(k)[0] + board.rect(k)[2]) / 2 - hx)
                        - abs((board.rect(k)[1] + board.rect(k)[3]) / 2 - hy)):
            if m == hub:
                continue
            for axis in (0, 1):
                r = board.rect(m)
                c = (r[0] + r[2]) / 2 if axis == 0 else (r[1] + r[3]) / 2
                target = hx if axis == 0 else hy
                if abs(c - target) < GRID:
                    continue
                step = GRID if target > c else -GRID
                ox, oy = board.off[m]
                nx, ny = (ox + step, oy) if axis == 0 else (ox, oy + step)
                b = board.box[m]
                if clear(m, (b[0] + nx, b[1] + ny, b[2] + nx, b[3] + ny)):
                    board.off[m] = (nx, ny)
                    moved = True
        if not moved:
            break


def _graph_block_offsets(blocks: list, geoms: dict) -> dict | None:
    """Arrange module blocks by their connections (connected blocks side by side, the most
    connected one in the middle, connector-only blocks on the outside), instead of fixed flow
    columns sorted by module name. Returns block -> (dx, dy), or None for a single block."""
    if len(blocks) < 2:
        return None
    from openhac.compiler.global_place import GlobalPlacer, PlacePlan
    from openhac.database.electrical_params import canonical_family
    from openhac.schematic.util import is_gnd_net_name, net_openhac_type, part_kicad_symbol

    board = _BlockBoard(blocks, geoms)
    plan = PlacePlan()
    for _c, mod, pos, _box in blocks:
        multi = [p for p in pos if len(geoms[p].pins) > 2]
        fams = {canonical_family((getattr(p, "fields", {}) or {}).get("category"), part_kicad_symbol(p)) for p in multi}
        if multi and fams == {"connector"}:
            plan.connectors.add(mod)
        for p in pos:
            for pin, *_rest in geoms[p].pins:
                net = getattr(pin, "net", None)
                if net is None:
                    continue
                from openhac.schematic.util import net_name

                nn = net_name(net)
                if net_openhac_type(net) == "gnd" or is_gnd_net_name(nn):
                    plan.ground_nets.add(nn)
                elif net_openhac_type(net) == "power":
                    plan.power_nets.add(nn)
    # Connectors on the sheet's left / right edges (signals enter left, leave right).
    GlobalPlacer(board, plan, gap=BLOCK_GAP, rotate=False, area_weight=1.0, aspect=_LANDSCAPE_ASPECT,
                 aspect_weight=1.0, connector_edges=("LEFT", "RIGHT")).run()
    _compact_blocks(board)
    rects = {m: board.rect(m) for m in board.refs()}
    x0 = min(r[0] for r in rects.values())
    y0 = min(r[1] for r in rects.values())
    out = {}
    for m in board.refs():
        ox, oy = board.off[m]
        out[m] = (snap(ox + 25.4 - x0, GRID), snap(oy + CONTENT_TOP_MM - y0, GRID))
    return out


def _center_positions(positions: dict, rotations: dict, geoms: dict) -> None:
    """Centre the drawn parts on the smallest landscape sheet that holds them.

    Done here, before any KiCad artwork overlay is applied, so generated symbols land in the
    same place on every run (with or without an overlay) and hand-placed ones are never moved.
    """
    from openhac.schematic.layout import _FRAME_MM, _ISO_PAPER_MM, _TITLE_BLOCK_MM

    envs = [geoms[p].envelope(positions[p], rotations.get(p, 0.0)) for p in positions if p in geoms]
    if not envs:
        return
    x0, y0 = min(e[0] for e in envs), min(e[1] for e in envs)
    x1, y1 = max(e[2] for e in envs), max(e[3] for e in envs)
    flag_row = 15.24  # the PWR_FLAG row drawn above the content
    w, h = x1 - x0, y1 - y0 + flag_row
    for _name, pw, ph in _ISO_PAPER_MM:
        uw, uh = pw - 2 * _FRAME_MM, ph - 2 * _FRAME_MM - _TITLE_BLOCK_MM[1]
        if w + 2 * TEXT_H * 4 <= uw and h + 2 * TEXT_H * 4 <= uh:
            dx = _FRAME_MM + (uw - w) / 2 - x0
            dy = _FRAME_MM + (uh - h) / 2 + flag_row - y0
            dx, dy = snap(dx, GRID), snap(dy, GRID)
            for p, (px, py) in list(positions.items()):
                positions[p] = (snap(px + dx, 1.27), snap(py + dy, 1.27))
            return


def _has_rotation(part) -> bool:
    from openhac.schematic.util import part_fields

    return part_fields(part).get("OpenHaC_Rotation_Deg") is not None


def _label_friendly_rotation(geom: PartGeom) -> float:
    """90 for a part whose pins crowd its top and bottom edges (a resistor pack, a
    header drawn vertically): labels on those pins run vertically side by side and collide
    at 2.54 mm pitch. Turned, the pins face left and right and the labels stack."""
    top_bottom = sorted(lx for _p, lx, _ly, d in geom.pins if d[1] != 0)
    sideways = [1 for _p, _lx, _ly, d in geom.pins if d[0] != 0]
    if sideways or len(top_bottom) < 3:
        return 0.0
    edges: dict[float, list[float]] = {}
    for _p, lx, _ly, d in geom.pins:
        edges.setdefault(d[1], []).append(lx)
    crowded = any(b - a < 5.08 - 1e-6 for xs in edges.values() for a, b in zip(sorted(xs), sorted(xs)[1:]))
    return 90.0 if crowded else 0.0


def place_structured(parts, resolver, board=None, overlay=None, *, multi_sheet: bool = False) -> tuple[dict, dict]:
    from openhac.schematic.place import _apply_overlay, _flow_column

    ordered = sorted(parts, key=lambda p: (str(part_ref(p)).upper(), getattr(p, "_part_id", 0)))
    if not ordered:
        return {}, {}
    geoms = {p: part_geometry(p, resolver) for p in ordered}
    rots = {p: float(part_rotation_deg(p)) if _has_rotation(p) else _label_friendly_rotation(geoms[p])
            for p in ordered}

    # Decoupling capacitors are drawn with the IC they serve, whatever module holds them.
    # In multi-sheet mode a capacitor only joins an IC on its own sheet.
    page = sheet_field if multi_sheet else (lambda _p: "")
    decaps: dict = {}
    home: dict = {}
    for d in assign_decoupling(ordered, board, page=page):
        decaps.setdefault(d.ic, []).append(d)
        home[d.cap] = module_field(d.ic)
    groups: dict[str, list] = {}
    for p in ordered:
        groups.setdefault(home.get(p, module_field(p)), []).append(p)

    blocks = []
    for mod, mparts in groups.items():
        clusters = _build_clusters(mparts, geoms, rots, decaps)
        area = sum((c.env[2] - c.env[0]) * (c.env[3] - c.env[1]) for c in clusters)
        max_w = max(80.0, math.sqrt(area) * 1.6)
        pos, box = _shelf_pack(clusters, max_w)
        blocks.append((_flow_column(mod, board) if mod else 1, mod, pos, box))

    positions: dict = {}
    rotations: dict = {}
    offsets = _graph_block_offsets(blocks, geoms) if _block_place_mode() == "graph" else None
    if offsets is not None:
        for _c, mod, pos, _box in blocks:
            dx, dy = offsets[mod]
            for p, (px, py, r) in pos.items():
                positions[p] = (snap(px + dx, 1.27), snap(py + dy, 1.27))
                rotations[p] = r
        if not multi_sheet:
            _center_positions(positions, rotations, geoms)
        _apply_overlay(positions, rotations, parts, board, overlay)
        return positions, rotations
    max_h = _column_height(blocks)
    col_x = 25.4
    for col in sorted({b[0] for b in blocks}):
        y = CONTENT_TOP_MM
        width = 0.0
        for _c, _mod, pos, box in sorted([b for b in blocks if b[0] == col], key=lambda b: b[1]):
            h = box[3] - box[1]
            if y > CONTENT_TOP_MM and y - CONTENT_TOP_MM + h > max_h:
                # Wrap this flow column into another sub-column instead of growing the sheet down.
                col_x += width + BLOCK_GAP
                y, width = CONTENT_TOP_MM, 0.0
            dx = snap(col_x - box[0], GRID)
            dy = snap(y - box[1], GRID)
            for p, (px, py, r) in pos.items():
                positions[p] = (snap(px + dx, 1.27), snap(py + dy, 1.27))
                rotations[p] = r
            y += h + BLOCK_GAP
            width = max(width, box[2] - box[0])
        col_x += width + BLOCK_GAP
    if not multi_sheet:
        _center_positions(positions, rotations, geoms)
    _apply_overlay(positions, rotations, parts, board, overlay)
    return positions, rotations
