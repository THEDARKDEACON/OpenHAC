"""Schematic placement and connectivity IR (SSO-002, SSO-022, SSO-023, SSO-031)."""

from __future__ import annotations

from typing import Any

from openhac.schematic.ir import (
    Junction,
    BusEntry,
    BusSeg,
    HierPin,
    NetLabel,
    NoConnect,
    PowerPort,
    SchematicIR,
    SheetBox,
    SymbolInstance,
    WireSeg,
)
from openhac.schematic.resolve import (
    make_pin_resolver,
    pin_offset,
    resolve_part_symbol,
    schematic_symbol_lib_key,
)
from openhac.schematic.kicad_links import sheet_instance_uuid, symbol_instance_uuid
from openhac.schematic.values import display_value
from openhac.schematic.place import (  # SSO-032…036
    _COL_PITCH_MM,  # noqa: F401 — re-exported for tests / callers of schematic.layout
    assign_positions as _assign_positions,
)
from openhac.schematic.util import (
    bus_member_prefix,
    is_nc_net,
    iter_pins,
    net_name,
    net_openhac_type,
    part_datasheet,
    part_footprint,
    part_manufacturer,
    part_mpn,
    part_ref,
    pin_num,
    pin_is_power_out,
    pin_type,
    pin_unit,
    pinout_records,
    rotate_offset,
    sheet_field,
    snap,
    sorted_net_pins,
    want_multi_sheet,
)


def schematic_geometry(circuit, *, symbol_resolver=None) -> dict:
    """Placement/wire/label geometry from IR (SSO-031 round-trip)."""
    from openhac.schematic.collect import collect_parts_and_nets, harvest_nets_from_parts

    parts = list(getattr(circuit, "parts", []) or [])
    nets = list(getattr(circuit, "nets", []) or [])
    if not parts:
        parts, nets = collect_parts_and_nets(None)
    elif not nets:
        nets = harvest_nets_from_parts(parts)

    class _Board:
        project_name = "OpenHaC"
        release_tag = "v1.0"
        modules = []

    ir = build_ir(parts, nets, _Board(), resolver=symbol_resolver)
    return {
        "part_placements": {inst.part: (inst.x, inst.y) for inst in ir.instances},
        "wires": [(w.x1, w.y1, w.x2, w.y2) for w in ir.wires],
        "labels": [(lb.name, lb.x, lb.y) for lb in ir.labels],
        "ir": ir,
    }


def pin_world_xy(pin, part, origin: tuple[float, float], rot: float, resolver, symbol_name: str | None = None) -> tuple[float, float, float]:
    name = symbol_name or schematic_symbol_lib_key(part)
    dx, dy, prot = pin_offset(resolver, part, pin, symbol_name=name)
    rdx, rdy = rotate_offset(dx, dy, rot)
    # KiCad schematic sheet Y is opposite symbol-local Y: world = (inst_x + dx, inst_y - dy).
    return origin[0] + rdx, origin[1] - rdy, prot + rot


# 50 mil stub length (column pitch lives in schematic.place for SSO-035).
_STUB_MM = 2.54


def _flow_from_tag(tag: str) -> int | None:
    from openhac.schematic.place import _flow_from_tag as _ft

    return _ft(tag)


def _flow_column(mod_name: str, board) -> int:
    from openhac.schematic.place import _flow_column as _fc

    return _fc(mod_name, board)


def _stub_delta_from_rot(prot: float) -> tuple[float, float]:
    """One grid step outward from the pin's connection point (away from the body).

    A KiCad pin angle points from the connection point toward the body; this used to
    extend the stub along that angle, so IC-pin stubs and labels were drawn into the
    symbol body.
    """
    dx, dy = _sheet_outward(prot)
    return dx * _STUB_MM, dy * _STUB_MM


def _outward_delta(wx: float, wy: float, ox: float, oy: float, prot: float | None = None) -> tuple[float, float]:
    """One-grid stub from the pin tip, perpendicular to the body edge."""
    if prot is not None:
        return _stub_delta_from_rot(prot)
    if abs(wx - ox) >= abs(wy - oy):
        return (_STUB_MM if wx >= ox else -_STUB_MM), 0.0
    return 0.0, (_STUB_MM if wy >= oy else -_STUB_MM)


_TOWARD_BODY = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}  # library pin angle, Y up


def _wire_power_chains(ir: SchematicIR, entries: list, net_name_s: str) -> list:
    """Join an IC supply pin to the capacitors placed on its line (see structured placement).

    *entries* are ``(pin, key, xy, outward)`` for one power net. For a pin facing left/right,
    the capacitors whose rail pin sits on the same line further out (and points up/down) are
    wired pin -> cap -> cap with junction dots; only the last capacitor keeps a rail symbol.
    Returns the entries that still need their own stub and symbol.
    """
    handled: set[int] = set()
    for i, (p, key, xy, d) in enumerate(entries):
        if d[1] != 0 or d[0] == 0 or i in handled or len(iter_pins(p.part)) <= 2:
            continue
        sheet = sheet_field(p.part)
        cands = []
        for j, (q, _k, qxy, qd) in enumerate(entries):
            if j == i or j in handled or qd[0] != 0 or len(iter_pins(q.part)) != 2:
                continue
            # Modules share one page unless the schematic is multi-sheet.
            if (ir.multi_sheet and sheet_field(q.part) != sheet) or abs(qxy[1] - xy[1]) > 0.01:
                continue
            dist = (qxy[0] - xy[0]) * d[0]
            if dist > _STUB_MM:
                cands.append((dist, j, qxy))
        chain = []
        prev = xy
        for _dist, j, qxy in sorted(cands):
            if _through_wire_hits_foreign(ir, prev[0], prev[1], qxy[0], qxy[1], sheet):
                break
            chain.append((j, prev, qxy))
            prev = qxy
        if not chain:
            continue
        for _j, a, b in chain:
            ir.wires.append(WireSeg(a[0], a[1], b[0], b[1], sheet=sheet, net=net_name_s))
        for j, _a, b in chain[:-1]:
            ir.junctions.append(Junction(b[0], b[1], sheet=sheet))
        handled.add(i)
        handled.update(j for j, _a, _b in chain[:-1])  # the last cap keeps the rail symbol
    return [e for k, e in enumerate(entries) if k not in handled]


_LADDER_MAX_GAP_MM = 20.32  # cap pitch in a row is ~15 mm (body + value text)


def _wire_power_ladders(ir: SchematicIR, entries: list, net_name_s: str) -> list:
    """Join two-pin parts standing side by side on one rail line (decoupling rows, pull-ups).

    Pins of the same net that point the same way (up for a rail, down for ground) and sit on
    one horizontal line within :data:`_LADDER_MAX_GAP_MM` of each other, with nothing in
    between, are wired pin to pin with junction dots; only the leftmost keeps its symbol::

        3V3 ─┬────┬────┬
             C    C    C
        GND ─┴────┴────┴
    """
    groups: dict[tuple, list[int]] = {}
    for i, (p, _key, xy, d) in enumerate(entries):
        if d[0] != 0 or d[1] == 0 or len(iter_pins(p.part)) != 2:
            continue
        page = sheet_field(p.part) if ir.multi_sheet else ""
        groups.setdefault((page, d, round(xy[1], 2)), []).append(i)
    drop: set[int] = set()
    for (_page, _d, _y), idx in groups.items():
        idx.sort(key=lambda i: entries[i][2][0])
        run = [idx[0]]
        for i in idx[1:] + [None]:  # type: ignore[list-item]
            prev = entries[run[-1]]
            ok = False
            if i is not None:
                a, b = prev[2], entries[i][2]
                sheet = sheet_field(prev[0].part)
                ok = b[0] - a[0] <= _LADDER_MAX_GAP_MM and not _through_wire_hits_foreign(ir, a[0], a[1], b[0], b[1], sheet)
            if ok:
                run.append(i)
                continue
            if len(run) > 1:
                sheet = sheet_field(entries[run[0]][0].part)
                for u, v in zip(run, run[1:]):
                    a, b = entries[u][2], entries[v][2]
                    ir.wires.append(WireSeg(a[0], a[1], b[0], b[1], sheet=sheet, net=net_name_s))
                # Leftmost: its symbol stub + the ladder; interior: two ladder wires.
                for u in run[:-1]:
                    ir.junctions.append(Junction(entries[u][2][0], entries[u][2][1], sheet=sheet))
                drop.update(run[1:])
            if i is not None:
                run = [i]
    return [e for k, e in enumerate(entries) if k not in drop]


def _power_pin_runs(ir: SchematicIR, entries: list) -> list[list]:
    """Group a power net's pins into runs: same part, same side, adjacent, nothing between."""
    by_side: dict = {}
    for e in entries:
        _p, key, _xy, d = e
        by_side.setdefault((key[0], d), []).append(e)
    runs: list[list] = []
    for (ref, d), group in by_side.items():
        along = 1 if d[0] != 0 else 0  # coordinate that varies along this side
        group.sort(key=lambda e: e[2][along])
        others = sorted(
            xy[along] for (r, _n), xy in ir.pin_xy.items()
            if r == ref and _sheet_outward(ir.pin_rot.get((r, _n))) == d
            and all(abs(xy[along] - g[2][along]) > 1e-3 for g in group)
        )
        run = [group[0]]
        for e in group[1:]:
            lo, hi = run[-1][2][along], e[2][along]
            between = any(lo + 1e-3 < o < hi - 1e-3 for o in others)
            if hi - lo <= 5.08 + 1e-3 and not between:
                run.append(e)
            else:
                runs.append(run)
                run = [e]
        runs.append(run)
    return runs


def _draw_power_flag_row(ir: SchematicIR, flag_nets: list, *, multi_sheet: bool) -> None:
    """One power symbol + PWR_FLAG per undriven power net, in a row at the top of its sheet.

    Flags used to be stacked on a part's power symbol, overprinting both texts. Power
    symbols are global, so a separate symbol of the same net carries the flag.
    """
    from openhac.schematic.structured import FLAG_ROW_Y_MM

    # Just above the top-left corner of the content on the same page (content may be centred,
    # and a child sheet's parts are still at their packed coordinates here).
    anchors: dict[str, tuple[float, float]] = {}

    def anchor(page: str) -> tuple[float, float]:
        if page not in anchors:
            body = [b for sh, b in getattr(ir, "body_boxes", {}).values() if not multi_sheet or sh == page]
            if body:
                anchors[page] = (snap(min(b[0] for b in body), 2.54),
                                 max(FLAG_ROW_Y_MM, snap(min(b[1] for b in body) - 15.24, 2.54)))
            else:
                anchors[page] = (25.4, FLAG_ROW_Y_MM)
        return anchors[page]

    col: dict[str, int] = {}
    for nn, lib_id, pin_name, is_gnd, sheet in flag_nets:
        # One counter per drawn page: on a single-sheet schematic every module shares the
        # page, and per-module counters overlapped the rows (shorting two nets).
        page = sheet if multi_sheet else ""
        i = col.get(page, 0)
        col[page] = i + 1
        x0, y = anchor(page)
        x = x0 + i * 25.4
        down = (0, 1) if is_gnd else (0, -1)
        ir.power_ports.append(PowerPort(
            net=nn, lib_id=lib_id, pin_name=pin_name, x=x, y=y, is_gnd=is_gnd, sheet=sheet,
            rot=_power_symbol_rot(lib_id, down), direction=down,
        ))
        fx = x + 10.16
        ir.wires.append(WireSeg(x, y, fx, y, sheet=sheet, net=nn))
        ir.power_ports.append(PowerPort(
            net=nn, lib_id="power:PWR_FLAG", pin_name="1", x=fx, y=y, is_pwr_flag=True,
            is_gnd=is_gnd, sheet=sheet, rot=_power_symbol_rot("power:PWR_FLAG", (0, -1)), direction=(0, -1),
        ))


def _sheet_outward(prot: float | None) -> tuple[int, int]:
    """Sheet direction (Y down) in which a wire leaves a pin with library+instance angle *prot*."""
    d = _TOWARD_BODY.get(int(round(prot or 0.0)) % 360, (1, 0))
    return (-d[0], d[1])


def _power_symbol_rot(lib_id: str, want: tuple[int, int]) -> int:
    """Rotation that makes the power symbol point in sheet direction *want*.

    The symbol's own direction comes from its library geometry (body above or below the
    pin), not from its name.
    """
    from openhac.schematic.geometry import symbol_geometry, world_dir

    geom = symbol_geometry(lib_id)
    up = True
    if geom is not None:
        up = (geom.body[1] + geom.body[3]) / 2 >= 0
    local = (0.0, 1.0) if up else (0.0, -1.0)
    for r in (0, 90, 180, 270):
        if world_dir(local, r) == (want[0], want[1]):
            return r
    return 0


def _snap_key(x: float, y: float) -> tuple[float, float]:
    return (round(snap(x), 4), round(snap(y), 4))


def _add_stub_label(
    ir: SchematicIR,
    *,
    sheet: str,
    ref: str,
    wx: float,
    wy: float,
    ox: float,
    oy: float,
    name: str,
    kind: str = "local",
    prot: float | None = None,
    pin_num_s: str = "",
    shape: str = "passive",
) -> None:
    """Wire from the pin (exact library coords) out one grid step, label on the end.

    Do not independently snap the far end: that collapses off-grid pins into
    ~0.025 mm segments that miss the pin (unconnected + off-grid ERC).

    Deduplicate by (sheet, net, pin xy): dual-bonded pads (ACS712 IP-/IP-_2)
    share one library coordinate — emitting two stubs stacks labels and can
    look like a garbled box/diagonal when KiCad overlays identical wires.
    """
    pin_key = (str(sheet or ""), str(name), _snap_key(wx, wy))
    seen = getattr(ir, "_stub_pin_keys", None)
    if seen is None:
        seen = set()
        ir._stub_pin_keys = seen  # type: ignore[attr-defined]
    if pin_key in seen:
        return
    seen.add(pin_key)

    if prot is None:
        prot = ir.pin_rot.get((ref, str(pin_num_s)))
    dx, dy = _outward_delta(wx, wy, ox, oy, prot)
    lx, ly = wx + dx, wy + dy
    if abs(lx - wx) + abs(ly - wy) < 1.0:
        lx, ly = wx + _STUB_MM, wy
    # Also skip if an identical label already sits on this stub end (same net).
    for lb in ir.labels:
        if (
            lb.name == name
            and (lb.sheet or "") == (sheet or "")
            and abs(lb.x - lx) < 0.05
            and abs(lb.y - ly) < 0.05
        ):
            return
    ir.wires.append(WireSeg(wx, wy, lx, ly, sheet=sheet, net=name))
    ddx, ddy = lx - wx, ly - wy
    # Text runs away from the pin (it was always drawn to the right, across left-side parts).
    lrot = 0 if abs(ddx) >= abs(ddy) and ddx >= 0 else 180 if abs(ddx) >= abs(ddy) else (90 if ddy < 0 else 270)
    ir.labels.append(NetLabel(name, lx, ly, kind, sheet=sheet, owner_ref=ref, shape=shape, rot=lrot))


def _stretch_wire_to_label(ir: SchematicIR, lb: NetLabel, nx: float, ny: float) -> None:
    """Keep the stub electrically on the label after a collision nudge (up to one grid)."""
    best = None
    best_d = 1e9
    for w in ir.wires:
        if w.net != lb.name or w.sheet != lb.sheet:
            continue
        d2 = abs(w.x2 - lb.x) + abs(w.y2 - lb.y)
        d1 = abs(w.x1 - lb.x) + abs(w.y1 - lb.y)
        if d2 < best_d:
            best_d, best = d2, (w, "2")
        if d1 < best_d:
            best_d, best = d1, (w, "1")
    if best is None or best_d > (_STUB_MM + 0.2):
        return
    w, which = best
    if which == "2":
        w.x2, w.y2 = nx, ny
    else:
        w.x1, w.y1 = nx, ny


def _separate_colliding_nets(ir: SchematicIR) -> None:
    """If two different nets share a snapped point, nudge the later primitive +X."""
    occupied: dict[tuple[float, float], str] = {}

    def _claim(x: float, y: float, net: str) -> tuple[float, float, bool]:
        k = _snap_key(x, y)
        cx, cy = x, y
        moved = False
        for _ in range(12):
            owner = occupied.get(k)
            if owner is None or owner == net:
                occupied[k] = net
                return cx, cy, moved
            cx = snap(cx + _STUB_MM)
            k = _snap_key(cx, cy)
            moved = True
        occupied[k] = net
        return cx, cy, moved

    for nc in ir.no_connects:
        occupied.setdefault(_snap_key(nc.x, nc.y), "__NC__")

    for p in ir.power_ports:
        nx, ny, moved = _claim(p.x, p.y, p.net)
        if moved:
            ir.wires.append(WireSeg(p.x, p.y, nx, ny, sheet=p.sheet, net=p.net))
            p.x, p.y = nx, ny

    for lb in ir.labels:
        nx, ny, moved = _claim(lb.x, lb.y, lb.name)
        if moved:
            _stretch_wire_to_label(ir, lb, nx, ny)
            lb.x, lb.y = nx, ny


def _collect_bus_groups(nets: list) -> dict[str, list]:
    """Group nets that belong to a named bus (native Bus or NAME[i] labels)."""
    groups: dict[str, list] = {}
    seen: set[int] = set()
    try:
        from openhac.core.circuit import default_circuit

        for bus in getattr(default_circuit, "buses", []) or []:
            prefix = str(getattr(bus, "name", "") or "")
            if not prefix:
                continue
            members = []
            for n in list(getattr(bus, "nets", []) or []):
                if id(n) in seen:
                    continue
                seen.add(id(n))
                members.append(n)
            if len(members) >= 2:
                groups.setdefault(prefix, []).extend(members)
    except Exception:
        pass
    for net in nets:
        if id(net) in seen:
            continue
        nn = net_name(net)
        prefix = bus_member_prefix(nn)
        if not prefix:
            continue
        groups.setdefault(prefix, []).append(net)
        seen.add(id(net))
    return {k: v for k, v in groups.items() if len(v) >= 2}


def _draw_bus(ir: SchematicIR, prefix: str, members: list, inst_xy: dict) -> None:
    """KiCad bus spine + bus_entry + member labels (SSO bus gate)."""
    pts: list[tuple[float, float, object]] = []
    for net in members:
        nn = net_name(net)
        for p in sorted_net_pins(net):
            xy = ir.pin_xy.get((part_ref(p.part), pin_num(p)))
            if xy:
                pts.append((xy[0], xy[1], p, nn))
    if len(pts) < 2:
        for x, y, pin, nn in pts:
            sh = sheet_field(pin.part)
            ref = part_ref(pin.part)
            ox, oy = inst_xy.get(ref, (x, y))
            _add_stub_label(
                ir, sheet=sh, ref=ref, wx=x, wy=y, ox=ox, oy=oy, name=nn,
                pin_num_s=pin_num(pin),
            )
        return
    max_x = max(p[0] for p in pts)
    min_y = min(p[1] for p in pts)
    max_y = max(p[1] for p in pts)
    bx = snap(max_x + 7.62)
    if abs(max_y - min_y) < 0.01:
        max_y = min_y + 2.54
    spine_sheet = sheet_field(pts[0][2].part)
    ir.buses.append(BusSeg(bx, snap(min_y), bx, snap(max_y), sheet=spine_sheet))
    for wx, wy, pin, nn in pts:
        ref = part_ref(pin.part)
        sh = sheet_field(pin.part)
        ox, oy = inst_xy.get(ref, (wx, wy))
        dx, dy = _outward_delta(wx, wy, ox, oy, ir.pin_rot.get((ref, pin_num(pin))))
        sx, sy = snap(wx + dx), snap(wy + dy)
        if abs(sx - wx) > 0.001 or abs(sy - wy) > 0.001:
            ir.wires.append(WireSeg(wx, wy, sx, sy, sheet=sh, net=nn))
        if abs(sx - (bx - _STUB_MM)) > 0.001:
            ir.wires.append(WireSeg(sx, sy, bx - _STUB_MM, sy, sheet=sh, net=nn))
        ir.bus_entries.append(
            BusEntry(bx - _STUB_MM, sy, _STUB_MM, _STUB_MM if sy <= (min_y + max_y) / 2 else -_STUB_MM, sheet=sh)
        )
        ir.labels.append(NetLabel(nn, sx, sy, "local", sheet=sh, owner_ref=ref))


def _on_segment(px: float, py: float, ax: float, ay: float, bx: float, by: float, eps: float = 0.2) -> bool:
    """True if (px,py) lies on the open segment (ax,ay)-(bx,by), not on an endpoint."""
    if abs(px - ax) < eps and abs(py - ay) < eps:
        return False
    if abs(px - bx) < eps and abs(py - by) < eps:
        return False
    if abs(ax - bx) < eps:
        if abs(px - ax) > eps:
            return False
        return min(ay, by) - eps <= py <= max(ay, by) + eps
    if abs(ay - by) < eps:
        if abs(py - ay) > eps:
            return False
        return min(ax, bx) - eps <= px <= max(ax, bx) + eps
    return False


def _through_wire_hits_foreign(ir: SchematicIR, ax: float, ay: float, bx: float, by: float, sheet: str | None = None) -> bool:
    """A 2-pin wire must not pass through another pin (T-join) or across a symbol body."""
    from openhac.schematic.passive_wires import segment_crosses_body

    for xy in ir.pin_xy.values():
        if _on_segment(xy[0], xy[1], ax, ay, bx, by):
            return True
    return segment_crosses_body(ir, ax, ay, bx, by, sheet=sheet)


def _nc_extra_library_pins(ir: SchematicIR, part, inst: SymbolInstance, resolver, lib_id: str) -> None:
    """Place no-connect on library pins the graph does not own (name-mapped)."""
    from openhac.compiler.kicad_sym_pinpos import (
        find_symbol_library_file,
        load_symbol_pin_positions,
        map_graph_pin_to_library_number,
        parse_kicad_symbol_id,
        pinout_from_kicad_symbol_id,
    )

    parsed = parse_kicad_symbol_id(lib_id)
    if not parsed or parsed[0] in ("OpenHaC", "power"):
        return
    path = find_symbol_library_file(parsed[0])
    if path is None:
        return
    pmap = load_symbol_pin_positions(path, parsed[1]) or {}
    po = pinout_from_kicad_symbol_id(lib_id) or []
    by_num = {str(r.get("num") or ""): r for r in po if r.get("num") not in (None, "")}
    owned = set()
    for pin in iter_pins(part):
        libn = map_graph_pin_to_library_number(pin, pmap, by_num)
        if libn:
            owned.add(str(libn))
    for num, rec in pmap.items():
        if str(num) in owned:
            continue
        if str((by_num.get(str(num)) or {}).get("type") or "").lower() in ("no_connect", "free"):
            continue
        dx, dy = float(rec[0]), float(rec[1])
        rdx, rdy = rotate_offset(dx, dy, inst.rot)
        wx, wy = inst.x + rdx, inst.y - rdy
        if any(abs(px - wx) < 0.01 and abs(py - wy) < 0.01 for px, py in ir.pin_xy.values()):
            continue
        if not any(abs(nc.x - wx) < 0.01 and abs(nc.y - wy) < 0.01 for nc in ir.no_connects):
            ir.no_connects.append(NoConnect(wx, wy, sheet=inst.sheet))


def _hier_pin_type(net) -> str:
    types = []
    for p in sorted_net_pins(net):
        t = pin_type(p)
        if t:
            types.append(t)
    uniq = {t for t in types if t not in ("unspecified", "")}
    if len(uniq) == 1:
        t = next(iter(uniq))
        if t in ("input", "output", "bidirectional", "tri_state", "passive", "power_in", "power_out"):
            return "passive" if t in ("power_in", "power_out") else t
    return "passive"


def build_ir(
    parts: list,
    nets: list,
    board,
    *,
    resolver=None,
    signoff: bool = False,
    embedded_lib_symbols: str = "",
    generated_sym_path: str | None = None,
    hierarchical: bool | None = None,
    circuit_ir: Any = None,
) -> SchematicIR:
    from openhac.compiler.kicad_sym_pinpos import (
        find_symbol_library_file,
        load_symbol_pin_positions,
        map_graph_pin_to_library_number,
        parse_kicad_symbol_id,
        pinout_from_kicad_symbol_id,
    )
    from openhac.schematic.resolve import match_power_symbol  # defined below in resolve — imported late

    # Drop stale NC membership left by early nc_unused_pins() + later += wiring.
    try:
        from openhac.core.net import NC as nc_net

        for p in list(getattr(nc_net, "pins", []) or []):
            cur = getattr(p, "net", None)
            if cur is not None and cur is not nc_net and not is_nc_net(cur):
                try:
                    nc_net.remove_pin(p)
                except Exception:
                    pass
    except Exception:
        pass
    if resolver is None:
        resolver = make_pin_resolver(generated_sym_path=generated_sym_path)

    sheet_names = sorted({sheet_field(p) for p in parts if sheet_field(p)})
    if circuit_ir is not None and hasattr(circuit_ir, "modules") and circuit_ir.modules:
        cir_mods = [
            m.name for m in circuit_ir.modules.values()
            if m.parent_path is None or m.parent_path == "root"
        ]
        if cir_mods:
            sheet_names = sorted(set(sheet_names) | set(cir_mods))

    if hierarchical is None:
        hierarchical = bool(getattr(board, "hierarchical_schematic", False)) or None
    multi = want_multi_sheet(parts, sheet_names, hierarchical=hierarchical) and bool(sheet_names)

    overlay = getattr(board, "_kicad_artwork_overlay", None)
    positions, rotations = _assign_positions(parts, resolver, board, overlay=overlay, multi_sheet=bool(multi))
    overlaid_refs = set(getattr(overlay, "symbols", None) or {})
    overlaid_uuids = set(getattr(overlay, "symbols_by_uuid", None) or {})
    title = str(getattr(board, "project_name", None) or "OpenHaC")
    rev = str(getattr(board, "release_tag", None) or "v1.0")
    company = str(getattr(board, "company", None) or getattr(board, "manufacturer", None) or "")
    from openhac.core.kicad_version import resolve_target_kicad_version
    target_kicad = resolve_target_kicad_version(board=board)
    ir = SchematicIR(
        title=title,
        rev=rev,
        company=company,
        embedded_lib_symbols=embedded_lib_symbols,
        generated_sym_path=generated_sym_path,
        kicad_format_date=target_kicad.sch_format_date,
        kicad_major_version=target_kicad.major,
    )
    ir.multi_sheet = bool(multi)

    for part in parts:
        resolved = resolve_part_symbol(part, signoff=signoff)
        ref = part_ref(part)
        uid = symbol_instance_uuid(part, 1)
        if overlay is not None and (ref in overlaid_refs or uid in overlaid_uuids):
            x, y = positions[part][0], positions[part][1]
        else:
            x, y = snap(positions[part][0]), snap(positions[part][1])
        rot = rotations[part]
        recs = pinout_records(part)
        units = sorted({max(1, int(r.get("unit") or 1)) for r in recs if str(r.get("num") or "").strip()}) or [1]
        if len(units) <= 1:
            units = [1]
        ds = part_datasheet(part)
        mpn = part_mpn(part)
        mfr = part_manufacturer(part)
        for ui, unit in enumerate(units):
            overlaid = overlay is not None and (ref in overlaid_refs or uid in overlaid_uuids)
            if overlaid:
                ux = x if ui == 0 else x + ui * 38.1
                uy = y
            else:
                ux = snap(x + ui * 38.1)
                uy = y
            unit_pins = [pn for pn in iter_pins(part) if pin_unit(pn) == unit] if len(units) > 1 else list(iter_pins(part))
            inst = SymbolInstance(
                part=part,
                lib_id=resolved.lib_id,
                x=ux,
                y=uy,
                rot=rot,
                uuid=symbol_instance_uuid(part, unit),
                ref=ref,
                value=display_value(part) or ref,
                footprint=part_footprint(part),
                sheet=sheet_field(part),
                unit=unit,
                pin_nums=[pin_num(pn) for pn in unit_pins if pin_num(pn)],
                datasheet=ds,
                mpn=mpn,
                manufacturer=mfr,
            )
            ir.instances.append(inst)
            parsed = parse_kicad_symbol_id(resolved.lib_id)
            pmap, by_num = {}, {}
            if parsed and parsed[0] not in ("OpenHaC", "power"):
                path = find_symbol_library_file(parsed[0])
                if path is not None:
                    pmap = load_symbol_pin_positions(path, parsed[1]) or {}
                po = pinout_from_kicad_symbol_id(resolved.lib_id) or []
                by_num = {str(r.get("num") or ""): r for r in po if r.get("num") not in (None, "")}
            for pin in unit_pins:
                if pmap:
                    libn = map_graph_pin_to_library_number(pin, pmap, by_num)
                    if libn is None:
                        continue
                wx, wy, prot = pin_world_xy(
                    pin, part, (ux, uy), rot, resolver, symbol_name=resolved.lib_id,
                )
                ir.pin_xy[(ref, pin_num(pin))] = (wx, wy)
                ir.pin_rot[(ref, pin_num(pin))] = prot
            _nc_extra_library_pins(ir, part, inst, resolver, resolved.lib_id)

    # SSO-040: Reference / Value on a pin-free side of the real symbol body (they were at
    # fixed +-5.08 mm offsets, on top of pins and power symbols).
    from openhac.schematic.structured import _SIDE, field_layout, part_geometry

    for inst in ir.instances:
        if int(inst.unit or 1) != 1:
            continue
        g = part_geometry(inst.part, resolver)
        body, wpins = g.world((inst.x, inst.y), inst.rot)
        ir.body_boxes[inst.ref] = (inst.sheet, body)
        sides = {_SIDE.get(d, "right") for _p, _x, _y, d in wpins}
        fr, fv = field_layout(body, sides, inst.ref, inst.value)
        inst.ref_at = (fr.x, fr.y, fr.just)
        inst.value_at = (fv.x, fv.y, fv.just)

    # Connectivity
    flag_nets: list[tuple[str, str, str, bool, str]] = []
    bus_groups = _collect_bus_groups(nets)
    bus_net_ids = {id(n) for members in bus_groups.values() for n in members}

    for net in nets:
        nn = net_name(net)
        pins = sorted_net_pins(net)
        ntype = net_openhac_type(net)
        if is_nc_net(net):
            for p in pins:
                # Stale NC membership: pin was NCd early then wired to a real net.
                cur = getattr(p, "net", None)
                if cur is not None and not is_nc_net(cur):
                    continue
                xy = ir.pin_xy.get((part_ref(p.part), pin_num(p)))
                if xy:
                    ir.no_connects.append(NoConnect(xy[0], xy[1], sheet=sheet_field(p.part)))
            continue

        if ntype in ("power", "gnd") or (not pins and False):
            lib_id, pin_name, is_gnd = match_power_symbol(nn)
            # SSO-040: each power symbol sits on a one-grid stub and points away from the
            # part (it used to be dropped on the pin, on top of the part's own text).
            first_port = None
            seen_xy: set = set()
            entries = []
            for p in pins:
                key = (part_ref(p.part), pin_num(p))
                xy = ir.pin_xy.get(key)
                if not xy or (sheet_field(p.part), _snap_key(*xy)) in seen_xy:
                    continue
                seen_xy.add((sheet_field(p.part), _snap_key(*xy)))
                entries.append((p, key, xy, _sheet_outward(ir.pin_rot.get(key))))
            # Supply lines: an IC pin with its capacitors hung off its line is drawn as one
            # wire through their rail pins, with the rail symbol only on the last capacitor.
            entries = _wire_power_chains(ir, entries, nn)
            entries = _wire_power_ladders(ir, entries, nn)
            # Runs of adjacent same-net pins on one side of a part share one symbol (their
            # stubs are joined), instead of a row of overprinted "3V3" texts.
            for run in _power_pin_runs(ir, entries):
                p0, _k0, _xy0, d = run[0]
                ends = []
                for p, _key, xy, _d in run:
                    ex, ey = xy[0] + d[0] * _STUB_MM, xy[1] + d[1] * _STUB_MM
                    ir.wires.append(WireSeg(xy[0], xy[1], ex, ey, sheet=sheet_field(p.part), net=nn))
                    ends.append((ex, ey))
                for (x1, y1), (x2, y2) in zip(ends, ends[1:]):
                    ir.wires.append(WireSeg(x1, y1, x2, y2, sheet=sheet_field(p0.part), net=nn))
                ex, ey = ends[0]
                port = PowerPort(
                    net=nn, lib_id=lib_id, pin_name=pin_name, x=ex, y=ey, is_gnd=is_gnd,
                    sheet=sheet_field(p0.part), rot=_power_symbol_rot(lib_id, d), direction=d,
                )
                ir.power_ports.append(port)
                first_port = first_port or port
            sheet_pins = [
                p for p in pins
                if ir.pin_xy.get((part_ref(p.part), pin_num(p)))
            ]
            if first_port is not None and sheet_pins and not any(pin_is_power_out(p) for p in sheet_pins):
                flag_nets.append((nn, lib_id, pin_name, is_gnd, first_port.sheet))
            continue

        if id(net) in bus_net_ids:
            continue

        inst_xy = {inst.ref: (inst.x, inst.y) for inst in ir.instances}

        def _stub_label(pin) -> None:
            ref = part_ref(pin.part)
            xy = ir.pin_xy.get((ref, pin_num(pin)))
            if not xy:
                return
            ox, oy = inst_xy.get(ref, xy)  # noqa: B023 — closure is called within this iteration
            _add_stub_label(
                ir, sheet=sheet_field(pin.part), ref=ref,
                wx=xy[0], wy=xy[1], ox=ox, oy=oy, name=nn,  # noqa: B023 — closure is called within this iteration
                pin_num_s=pin_num(pin),
            )

        if len(pins) >= 3:
            for p in pins:
                _stub_label(p)
            continue

        if len(pins) == 2:
            a, b = pins[0], pins[1]
            axy = ir.pin_xy.get((part_ref(a.part), pin_num(a)))
            bxy = ir.pin_xy.get((part_ref(b.part), pin_num(b)))
            if not axy or not bxy:
                continue
            ax, ay = axy
            bx, by = bxy
            same_sheet = sheet_field(a.part) == sheet_field(b.part)
            aligned = abs(ax - bx) < 0.01 or abs(ay - by) < 0.01
            if (
                same_sheet
                and aligned
                and (abs(ax - bx) > 0.001 or abs(ay - by) > 0.001)
                and not _through_wire_hits_foreign(ir, ax, ay, bx, by, sheet_field(a.part))
            ):
                sh = sheet_field(a.part)
                ir.wires.append(WireSeg(ax, ay, bx, by, sheet=sh, net=nn))
            else:
                _stub_label(a)
                _stub_label(b)

    _draw_power_flag_row(ir, flag_nets, multi_sheet=bool(multi))

    # SSO-023: short wires from nearby passives / decoupling caps (emit only).
    from openhac.schematic.passive_wires import apply_decoupling_wires, apply_passive_local_wires

    apply_passive_local_wires(ir, nets)
    apply_decoupling_wires(ir, nets, parts)

    inst_xy = {inst.ref: (inst.x, inst.y) for inst in ir.instances}
    for prefix, members in bus_groups.items():
        _draw_bus(ir, prefix, members, inst_xy)

    # Unused pins → no_connect (SSO-020). Do not NC a pin that already has a real net
    # (nc_unused_pins may run before later += connections).
    for part in parts:
        for pin in iter_pins(part):
            n = getattr(pin, "net", None)
            if n is not None and not is_nc_net(n):
                continue
            xy = ir.pin_xy.get((part_ref(part), pin_num(pin)))
            if xy and not any(abs(nc.x - xy[0]) < 0.01 and abs(nc.y - xy[1]) < 0.01 for nc in ir.no_connects):
                ir.no_connects.append(NoConnect(xy[0], xy[1], sheet=sheet_field(part)))

    _drop_contained_same_net_wires(ir)
    _separate_colliding_nets(ir)

    if multi:
        _apply_hierarchy(ir, parts, nets, board, sheet_names, circuit_ir=circuit_ir)

    ir.paper = _paper_for_ir(ir)
    return ir


# Landscape sheets (KiCad's default orientation for these names), width x height in mm.
_ISO_PAPER_MM = (
    ("A4", 297.0, 210.0),
    ("A3", 420.0, 297.0),
    ("A2", 594.0, 420.0),
    ("A1", 841.0, 594.0),
    ("A0", 1189.0, 841.0),
)
_FRAME_MM = 10.0
_TITLE_BLOCK_MM = (110.0, 32.0)
_TEXT_MARGIN_MM = 12.7  # fields / labels extend past the primitive anchors


def _ir_points(ir: SchematicIR) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for inst in ir.instances:
        pts.append((inst.x, inst.y))
        for at in (inst.ref_at, inst.value_at):
            if at:
                pts.append((at[0], at[1]))
    for w in list(ir.wires) + list(getattr(ir, "root_wires", None) or []):
        pts += [(w.x1, w.y1), (w.x2, w.y2)]
    pts += [(p.x, p.y) for p in ir.power_ports]
    pts += [(nc.x, nc.y) for nc in ir.no_connects]
    pts += [(lb.x, lb.y) for lb in list(ir.labels) + list(getattr(ir, "root_labels", None) or [])]
    for sh in getattr(ir, "sheets", None) or []:
        pts += [(sh.x, sh.y), (sh.x + sh.w, sh.y + sh.h)] + [(hp.x, hp.y) for hp in sh.pins]
    return pts or [(25.4, 25.4)]


def _paper_for_ir(ir: SchematicIR) -> str:
    """Smallest landscape ISO sheet whose frame holds everything and keeps the title block clear.

    Previously sizes were checked in portrait while the sheet is written landscape, so
    content placed below ~200 mm on "A4" ran off the bottom of the frame.
    """
    pts = _ir_points(ir)
    max_x = max(p[0] for p in pts) + _TEXT_MARGIN_MM
    max_y = max(p[1] for p in pts) + _TEXT_MARGIN_MM
    for name, w, h in _ISO_PAPER_MM:
        fx, fy = w - _FRAME_MM, h - _FRAME_MM
        tb_x, tb_y = fx - _TITLE_BLOCK_MM[0], fy - _TITLE_BLOCK_MM[1]
        if max_x > fx or max_y > fy:
            continue
        # Anything in the title-block corner forces the next size up.
        if any(x + 6.0 > tb_x and y + 6.0 > tb_y for x, y in pts):
            continue
        return name
    return "A0"


def _center_on_page(ir: SchematicIR) -> None:
    """Centre a sheet's content in its frame (above the title-block band when it fits).

    Content used to start in the top-left corner, so a small sheet was a few parts in one
    corner of an empty page. The shift is a whole number of grid steps; the paper chosen
    for the content still holds it, since only free margin moves.
    """
    pts = _ir_points(ir)
    if not pts or ir.sheets:
        return
    size = next(((w, h) for name, w, h in _ISO_PAPER_MM if name == ir.paper), None)
    if size is None:
        return
    w, h = size
    m = _TEXT_MARGIN_MM
    x0, x1 = min(p[0] for p in pts) - m, max(p[0] for p in pts) + m
    y0, y1 = min(p[1] for p in pts) - m, max(p[1] for p in pts) + m
    fx0, fy0, fx1, fy1 = _FRAME_MM, _FRAME_MM, w - _FRAME_MM, h - _FRAME_MM
    band = fy1 - _TITLE_BLOCK_MM[1]
    dx = (fx0 + fx1) / 2 - (x0 + x1) / 2 if x1 - x0 <= fx1 - fx0 else fx0 - x0
    if y1 - y0 <= band - fy0:
        dy = (fy0 + band) / 2 - (y0 + y1) / 2
    else:
        dy = fy0 - y0
    dx, dy = snap(dx, 2.54), snap(dy, 2.54)
    tb_x, tb_y = fx1 - _TITLE_BLOCK_MM[0], band
    if any(x + dx + 6.0 > tb_x and y + dy + 6.0 > tb_y for x, y in pts):
        dy = snap(fy0 - y0, 2.54) if y0 + snap(fy0 - y0, 2.54) >= fy0 else 0.0
        if any(x + dx + 6.0 > tb_x and y + dy + 6.0 > tb_y for x, y in pts):
            return
    _shift_ir(ir, dx, dy)


def _filter_sheet(items, mod_name: str):
    return [x for x in items if getattr(x, "sheet", "") == mod_name]


def _attach_hier_label(child: SchematicIR, net_name_s: str, shape: str = "passive") -> bool:
    """One hierarchical label per interface net; leave extra locals for on-sheet fanout."""
    for lb in child.labels:
        if lb.name == net_name_s:
            lb.kind = "hierarchical"
            lb.shape = shape
            return True
    inst_xy = {inst.ref: (inst.x, inst.y) for inst in child.instances}
    for inst in child.instances:
        for pin in iter_pins(inst.part):
            n = getattr(pin, "net", None)
            if n is None or net_name(n) != net_name_s:
                continue
            xy = child.pin_xy.get((inst.ref, pin_num(pin)))
            if not xy:
                continue
            ox, oy = inst_xy.get(inst.ref, xy)
            _add_stub_label(
                child, sheet=inst.sheet, ref=inst.ref,
                wx=xy[0], wy=xy[1], ox=ox, oy=oy, name=net_name_s, kind="hierarchical",
                pin_num_s=pin_num(pin), shape=shape,
            )
            return True
    return False


def _drop_contained_same_net_wires(ir: SchematicIR) -> int:
    """Remove a wire that lies entirely inside a longer collinear wire of the same net.

    A pin's stub (for its label) and a later passive wire through the same pin overlap; it is
    one connection drawn twice. Different-net overlaps are left alone: those are shorts and
    must stay visible to ERC and the quality metric.
    """
    eps = 0.01

    def span(w):
        if abs(w.y1 - w.y2) < eps:
            return ("h", round(w.y1, 2), min(w.x1, w.x2), max(w.x1, w.x2))
        if abs(w.x1 - w.x2) < eps:
            return ("v", round(w.x1, 2), min(w.y1, w.y2), max(w.y1, w.y2))
        return None

    spans = [span(w) for w in ir.wires]
    drop: set[int] = set()
    for i, (w, si) in enumerate(zip(ir.wires, spans)):
        if si is None or not w.net:
            continue
        for j, (v, sj) in enumerate(zip(ir.wires, spans)):
            if i == j or j in drop or sj is None or v.net != w.net or v.sheet != w.sheet:
                continue
            if sj[:2] == si[:2] and sj[2] - eps <= si[2] and si[3] <= sj[3] + eps and (sj[3] - sj[2]) > (si[3] - si[2]) + eps:
                drop.add(i)
                break
    if drop:
        ir.wires = [w for k, w in enumerate(ir.wires) if k not in drop]
    return len(drop)


def _shift_ir(ir: SchematicIR, dx: float, dy: float) -> None:
    if abs(dx) < 1e-9 and abs(dy) < 1e-9:
        return
    for inst in ir.instances:
        inst.x += dx
        inst.y += dy
        # Reference/Value positions are absolute; they move with their symbol.
        if inst.ref_at:
            inst.ref_at = (inst.ref_at[0] + dx, inst.ref_at[1] + dy, *inst.ref_at[2:])
        if inst.value_at:
            inst.value_at = (inst.value_at[0] + dx, inst.value_at[1] + dy, *inst.value_at[2:])
    ir.body_boxes = {
        ref: (sh, (b[0] + dx, b[1] + dy, b[2] + dx, b[3] + dy))
        for ref, (sh, b) in getattr(ir, "body_boxes", {}).items()
    }
    for w in ir.wires:
        w.x1 += dx
        w.y1 += dy
        w.x2 += dx
        w.y2 += dy
    for b in ir.buses:
        b.x1 += dx
        b.y1 += dy
        b.x2 += dx
        b.y2 += dy
    for e in ir.bus_entries:
        e.x += dx
        e.y += dy
    for lb in ir.labels:
        lb.x += dx
        lb.y += dy
    for p in ir.power_ports:
        p.x += dx
        p.y += dy
    for nc in ir.no_connects:
        nc.x += dx
        nc.y += dy
    for j in ir.junctions:
        j.x += dx
        j.y += dy
    ir.pin_xy = {k: (x + dx, y + dy) for k, (x, y) in ir.pin_xy.items()}


def _normalize_child_origin(child: SchematicIR) -> None:
    """Each child sheet is its own page — don't keep parent packed coordinates."""
    xs: list[float] = []
    ys: list[float] = []
    for inst in child.instances:
        xs.append(inst.x)
        ys.append(inst.y)
    for w in child.wires:
        xs.extend((w.x1, w.x2))
        ys.extend((w.y1, w.y2))
    for lb in child.labels:
        xs.append(lb.x)
        ys.append(lb.y)
    for p in child.power_ports:
        xs.append(p.x)
        ys.append(p.y)
    for nc in child.no_connects:
        xs.append(nc.x)
        ys.append(nc.y)
    if not xs or not ys:
        return
    dx = snap(25.4 - min(xs))
    dy = snap(25.4 - min(ys))
    _shift_ir(child, dx, dy)


def _sheet_pin_nets(iface_nets: list) -> list:
    """Power/GND are global via power symbols; NC is not an interface."""
    out = []
    for n in iface_nets:
        if is_nc_net(n):
            continue
        if net_openhac_type(n) in ("power", "gnd"):
            continue
        out.append(n)
    return out


def _iface_nets_for_sheet(mod_name: str, parts, nets, board) -> list:
    iface_nets = []
    try:
        from openhac.schematic.collect import interface_nets_for_module
        mod_obj = next(
            (m for m in (getattr(board, "modules", []) or []) if str(getattr(m, "name", "")) == mod_name),
            None,
        )
        if mod_obj:
            iface_nets = list(interface_nets_for_module(mod_obj) or [])
    except Exception:
        iface_nets = []
    if iface_nets:
        return iface_nets
    seen = set()
    for net in nets:
        pins = sorted_net_pins(net)
        mods = {sheet_field(p.part) for p in pins}
        if mod_name in mods and len(mods) > 1 and id(net) not in seen:
            seen.add(id(net))
            iface_nets.append(net)
    return iface_nets


def _hier_pin_direction_for_module(
    net,
    mod_name: str,
    parts: list,
    board=None,
    circuit_ir=None,
) -> tuple[str, int]:
    """Return (pin_type, rot) where rot=180 is left edge (input/bidi/passive) and rot=0 is right edge (output)."""
    nn = net_name(net)

    if board is not None:
        try:
            for m in getattr(board, "modules", []) or []:
                if str(getattr(m, "name", "")) != mod_name:
                    continue
                from openhac.core.protocol import Protocol, SignalDirection
                for attr_val in getattr(m, "__dict__", {}).values():
                    if isinstance(attr_val, Protocol):
                        for sig in attr_val.signals():
                            if sig.net is not None and net_name(sig.net) == nn:
                                if sig.direction in (SignalDirection.OUTPUT, SignalDirection.POWER_OUT):
                                    return "output", 0
                                elif sig.direction in (SignalDirection.INPUT, SignalDirection.POWER_IN):
                                    return "input", 180
                                elif sig.direction in (SignalDirection.INOUT, SignalDirection.OPEN_DRAIN, SignalDirection.TRISTATE):
                                    return "bidirectional", 180
                for ifaces in (
                    getattr(m, "required_interfaces", {}) or {},
                    getattr(m, "optional_interfaces", {}) or {},
                ):
                    for iface in ifaces.values():
                        for sn, snet in (getattr(iface, "named_signals", {}) or {}).items():
                            if snet is not None and net_name(snet) == nn:
                                sn_lower = str(sn).lower()
                                if any(x in sn_lower for x in ("tx", "out", "mosi", "sdo", "txd")):
                                    return "output", 0
                                elif any(x in sn_lower for x in ("rx", "in", "miso", "sdi", "rxd")):
                                    return "input", 180
        except Exception:
            pass

    if circuit_ir is not None and hasattr(circuit_ir, "nets"):
        try:
            net_node = circuit_ir.nets.get(nn)
            if net_node:
                mod_node = circuit_ir.modules.get(mod_name) or next(
                    (m for m in circuit_ir.modules.values() if m.name == mod_name), None
                )
                if mod_node:
                    comp_refs = {p.split(".")[-1] for p in mod_node.component_paths}
                    has_driver = False
                    has_load = False
                    for ppath in net_node.connected_pin_paths:
                        parts_split = ppath.split(".")
                        ref = parts_split[-2] if len(parts_split) >= 2 else ""
                        if ref in comp_refs:
                            cnode = circuit_ir.get_component(ref)
                            if cnode:
                                pn = cnode.pins.get(parts_split[-1])
                                if pn:
                                    if pn.direction.is_driver():
                                        has_driver = True
                                    elif pn.direction.is_load():
                                        has_load = True
                    if has_driver and not has_load:
                        return "output", 0
                    elif has_load and not has_driver:
                        return "input", 180
                    elif has_driver and has_load:
                        return "bidirectional", 180
        except Exception:
            pass

    mod_parts = [p for p in parts if sheet_field(p) == mod_name]
    has_out = False
    has_in = False
    has_bidi = False
    for p in mod_parts:
        for pin in iter_pins(p):
            pn = getattr(pin, "net", None)
            if pn is not None and net_name(pn) == nn:
                pt = str(pin_type(pin) or "").lower()
                if pt in ("output", "power_out") or pin_is_power_out(pin):
                    has_out = True
                elif pt in ("input", "power_in"):
                    has_in = True
                elif pt in ("bidirectional", "inout", "tristate", "open_drain"):
                    has_bidi = True

    if has_out and not has_in and not has_bidi:
        return "output", 0
    elif has_in and not has_out and not has_bidi:
        return "input", 180
    elif has_bidi or (has_in and has_out):
        return "bidirectional", 180

    base_t = _hier_pin_type(net)
    rot = 0 if base_t == "output" else 180
    return base_t, rot


def _wire_parent_sheet_pins(ir: SchematicIR) -> None:
    """Connect same-named sheet pins on the parent sheet.

    Each pin gets a short stub and a net label, which KiCad connects by name. Only two pins
    that face each other at the same height with a clear path between them get a direct
    wire. The old spine router joined every net with stubs, runs and vertical spines but
    checked clashes only at the stub ends, so runs of different nets overlapped; in KiCad
    overlapping collinear wires are connected, which merged nets on the root sheet (seen as
    a flash CLK pin "not driven" on the RP2040 board).
    """
    from collections import defaultdict

    by_name: dict[str, list[Any]] = defaultdict(list)
    for sh in ir.sheets:
        for hp in sh.pins:
            hp.x, hp.y = snap(hp.x), snap(hp.y)
            by_name[str(hp.name or "")].append(hp)
    boxes = [(sh.x, sh.y, sh.x + sh.w, sh.y + sh.h) for sh in ir.sheets]
    all_pins = [(hp.x, hp.y) for pins in by_name.values() for hp in pins]

    def _facing_pair(a, b) -> bool:
        if abs(a.y - b.y) > 0.01:
            return False
        left, right = (a, b) if a.x < b.x else (b, a)
        if int(left.rot) != 0 or int(right.rot) != 180:
            return False
        x0, x1, y = left.x, right.x, left.y
        for bx0, by0, bx1, by1 in boxes:  # must not pass through any sheet block
            if by0 < y < by1 and x0 < bx1 - 0.01 and x1 > bx0 + 0.01:
                return False
        return not any(abs(py - y) < 0.01 and x0 + 0.01 < px < x1 - 0.01 for px, py in all_pins)

    for name, pins in sorted(by_name.items()):
        if not name or len(pins) < 2:
            continue  # a single sheet pin needs nothing on the parent
        if len(pins) == 2 and _facing_pair(*pins):
            a, b = pins
            ir.root_wires.append(WireSeg(a.x, a.y, b.x, b.y, sheet="", net=name))
            continue
        for hp in pins:
            out = 1.0 if int(getattr(hp, "rot", 180)) == 0 else -1.0
            ex = snap(hp.x + out * _STUB_MM)
            ir.root_wires.append(WireSeg(hp.x, hp.y, ex, hp.y, sheet="", net=name))
            ir.root_labels.append(NetLabel(name, ex, hp.y, kind="local", sheet="", rot=0 if out > 0 else 180))


_ROOT_PIN_PITCH = 2.54
_ROOT_PIN_TOP = 7.62  # first pin below the sheet's top edge
_ROOT_COL_GAP = 50.8  # room for the wires / labels between columns


def _layout_root_sheets(specs: list[tuple[str, str, list[tuple[str, str]]]]) -> list[SheetBox]:
    """Arrange sheet blocks on the root the way they are usually drawn.

    The most connected sheet (the MCU) goes in the middle; the others go in a column on
    either side, balanced by how much they connect to it. Every sheet's pins sit on the side
    facing the sheets they connect to, in matching order, and each side sheet is lined up so
    its pins are level with the hub's: most connections become one straight wire (see
    :func:`_wire_parent_sheet_pins`); the rest get labels.
    """
    from openhac.compiler.pin_affinity import _natural

    if not specs:
        return []
    names = [n for n, _u, _p in specs]
    uuid_of = {n: u for n, u, _p in specs}
    pins_of = {n: dict(p) for n, _u, p in specs}  # name -> {net: shape}

    def shared(a: str, b: str) -> int:
        return len(set(pins_of[a]) & set(pins_of[b]))

    hub = min(names, key=lambda n: (-sum(shared(n, o) for o in names if o != n), names.index(n)))
    others = sorted((n for n in names if n != hub), key=lambda n: (-shared(n, hub), _natural(n)))
    left: list[str] = []
    right: list[str] = []
    lw = rw = 0
    for n in others:
        w = max(1, shared(n, hub))
        if lw <= rw:
            left.append(n)
            lw += w
        else:
            right.append(n)
            rw += w
    column_of = {n: "L" for n in left} | {n: "R" for n in right} | {hub: "H"}
    order_in = {n: i for i, n in enumerate(left)} | {n: i for i, n in enumerate(right)}

    # Hub pins: the side of their first peer, grouped in that column's top-to-bottom order.
    hub_side: dict[str, list[str]] = {"L": [], "R": []}
    for nn in sorted(pins_of[hub], key=_natural):
        peers = [o for o in others if nn in pins_of[o]]
        side = column_of[peers[0]] if peers else "L"
        hub_side[side].append(nn)

    def peer_key(nn: str, side: str) -> tuple:
        peers = [o for o in others if nn in pins_of[o] and column_of[o] == side]
        return (min((order_in[o] for o in peers), default=99), _natural(nn))

    for side in ("L", "R"):
        hub_side[side].sort(key=lambda nn: peer_key(nn, side))

    def box_size(side_pins: dict[str, list[str]]) -> tuple[float, float]:
        n = max((len(v) for v in side_pins.values()), default=0)
        h = snap(max(20.32, _ROOT_PIN_TOP + n * _ROOT_PIN_PITCH + 5.08))
        longest = {k: max((len(x) for x in v), default=0) for k, v in side_pins.items()}
        w = snap(max(30.48, (longest.get("L", 0) + longest.get("R", 0)) * 1.27 + 15.24))
        return w, h

    side_pins: dict[str, dict[str, list[str]]] = {hub: hub_side}
    for n in others:
        facing = "R" if column_of[n] == "L" else "L"
        to_hub = [nn for nn in hub_side["L" if column_of[n] == "L" else "R"] if nn in pins_of[n]]
        rest = sorted((nn for nn in pins_of[n] if nn not in to_hub), key=_natural)
        side_pins[n] = {facing: to_hub + rest, ("L" if facing == "R" else "R"): []}

    sizes = {n: box_size(side_pins[n]) for n in names}
    y0 = snap(50.8)
    pin_y: dict[str, dict[str, float]] = {n: {} for n in names}  # sheet -> net -> y
    top_of: dict[str, float] = {hub: y0}
    for side, col in (("L", left), ("R", right)):
        # Walk the column top to bottom. Each sheet's group of hub pins starts where that
        # sheet can actually sit (below the previous one), so every group lines up straight.
        cursor = y0 + _ROOT_PIN_TOP
        bottom = y0 - 12.7
        for n in col:
            facing = "R" if side == "L" else "L"
            group = [nn for nn in hub_side[side] if nn in pins_of[n] and nn not in pin_y[hub]]
            # Its own group first, in the hub's order, so pin j faces hub pin j.
            side_pins[n][facing] = group + [nn for nn in side_pins[n][facing] if nn not in group]
            first = snap(max(cursor, bottom + 12.7 + _ROOT_PIN_TOP))
            for j, nn in enumerate(group):
                pin_y[hub][nn] = snap(first + j * _ROOT_PIN_PITCH)
            top = snap(first - _ROOT_PIN_TOP)
            top_of[n] = top
            for j, nn in enumerate(side_pins[n][facing]):
                pin_y[n][nn] = snap(top + _ROOT_PIN_TOP + j * _ROOT_PIN_PITCH)
            cursor = first + max(len(group), 1) * _ROOT_PIN_PITCH
            bottom = top + sizes[n][1]
        for nn in hub_side[side]:  # hub pins no side sheet claimed
            if nn not in pin_y[hub]:
                pin_y[hub][nn] = snap(cursor)
                cursor += _ROOT_PIN_PITCH
    hub_bottom = max(pin_y[hub].values(), default=y0) + 5.08
    sizes[hub] = (sizes[hub][0], snap(max(sizes[hub][1], hub_bottom - y0)))

    left_w = max((sizes[n][0] for n in left), default=0.0)
    x_left = snap(50.8)
    x_hub = snap(x_left + (left_w + _ROOT_COL_GAP if left else 0.0))
    x_right = snap(x_hub + sizes[hub][0] + _ROOT_COL_GAP)
    pos: dict[str, tuple[float, float]] = {hub: (x_hub, y0)}
    for n in left:
        pos[n] = (snap(x_hub - _ROOT_COL_GAP - sizes[n][0]), top_of[n])
    for n in right:
        pos[n] = (x_right, top_of[n])
    for n in names:  # pins on a sheet's far side (none today) follow its facing side's pitch
        for side_name, nets_on_side in side_pins[n].items():
            for j, nn in enumerate(nets_on_side):
                pin_y[n].setdefault(nn, snap(top_of[n] + _ROOT_PIN_TOP + j * _ROOT_PIN_PITCH))

    boxes = []
    for n in names:
        x, y = pos[n]
        w, h = sizes[n]
        hpins = []
        for side, nets_on_side in side_pins[n].items():
            for nn in nets_on_side:
                py = pin_y[n][nn]
                shape = pins_of[n][nn]
                if side == "L":
                    hpins.append(HierPin(nn, shape, x, py, rot=180, shape=shape))
                else:
                    hpins.append(HierPin(nn, shape, snap(x + w), py, rot=0, shape=shape))
        boxes.append(SheetBox(name=n, filename="", uuid=uuid_of[n], x=x, y=y, w=w, h=h, pins=hpins))
    return boxes


def _apply_hierarchy(
    ir: SchematicIR,
    parts,
    nets,
    board,
    sheet_names: list[str],
    *,
    circuit_ir=None,
) -> None:
    specs: list[tuple[str, str, list[tuple[str, str]]]] = []
    for mod_name in sheet_names:
        s_uuid = sheet_instance_uuid(mod_name)
        iface_nets = _sheet_pin_nets(_iface_nets_for_sheet(mod_name, parts, nets, board))
        pin_specs: list[tuple[str, str]] = []
        for net in iface_nets[:60]:
            pt, _rot = _hier_pin_direction_for_module(net, mod_name, parts, board=board, circuit_ir=circuit_ir)
            pin_specs.append((net_name(net), pt))

        child = SchematicIR(
            title=f"{ir.title} - {mod_name}",
            rev=ir.rev,
            company=ir.company,
            embedded_lib_symbols=ir.embedded_lib_symbols,
        )
        child.instances = [inst for inst in ir.instances if inst.sheet == mod_name]
        child_refs = {inst.ref for inst in child.instances}
        child.pin_xy = {k: v for k, v in ir.pin_xy.items() if k[0] in child_refs}
        child.pin_rot = {k: v for k, v in ir.pin_rot.items() if k[0] in child_refs}
        child.wires = _filter_sheet(ir.wires, mod_name)
        child.labels = _filter_sheet(ir.labels, mod_name)
        child.power_ports = _filter_sheet(ir.power_ports, mod_name)
        child.no_connects = _filter_sheet(ir.no_connects, mod_name)
        child.junctions = _filter_sheet(ir.junctions, mod_name)
        child.buses = _filter_sheet(ir.buses, mod_name)
        child.bus_entries = _filter_sheet(ir.bus_entries, mod_name)
        kept = [(nn, pt) for nn, pt in pin_specs if _attach_hier_label(child, nn, shape=pt)]
        _separate_colliding_nets(child)
        _normalize_child_origin(child)
        child.paper = _paper_for_ir(child)
        _center_on_page(child)  # child pages are re-origined every run anyway
        ir.child_sheets[mod_name] = child
        specs.append((mod_name, s_uuid, kept))

    ir.sheets.extend(_layout_root_sheets(specs))
    _wire_parent_sheet_pins(ir)
