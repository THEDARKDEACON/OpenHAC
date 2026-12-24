"""Seeded-defect runner (L4-MEA-005): put a known fault into a board that passes, see if the compile stops it.

A check that has never been shown a fault cannot be trusted to find one. Each *operator* here
applies one defect an engineer (or a bug in the layout code) could plausibly make, to a board
whose fabrication compile passes, and records whether the compile refuses the result:

* **design** operators change the board description after the script has built it (a short, an
  open pin, swapped pins, a missing capacitor, an undeclared rail voltage, programming pins with
  no way in, ...) and run the whole fabrication compile, exactly as ``openhac compile`` does.
* **board** operators change the delivered ``.kicad_pcb`` (copper short, deleted track, narrowed
  track, rules file overwritten, outline moved off a connector, footprint removed, copper pushed
  under the fab's clearance) or the design it is judged against (more current, more voltage than
  the copper was made for), then run the compile's delivered-board gates
  (:data:`openhac.compiler.compile_pipeline.DELIVERED_BOARD_GATES`) on it.

Targets are chosen from the design data (pin types, symbols, net roles, declared currents and
voltages), never from board or part names, so an operator applies to any board that has the
structure it needs and is "n/a" on the others.

Run one operator (normally through ``scripts/fault_injection.py``, which builds the matrix)::

    python -m openhac.compiler.fault_inject design --script S --name N --op short_rail_to_ground -o DIR
    python -m openhac.compiler.fault_inject board --script S --name N --op copper_short --from BASE -o DIR

Each run writes ``DIR/fault-result.json``.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import sys
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

RESULT_FILE = "fault-result.json"
NOT_APPLICABLE_EXIT = 75
# A design fault that only makes placement or routing fail was stopped, but not diagnosed: the
# error points the engineer at the layout, not at the defect. Such results are "incidental".
INCIDENTAL_PHASES = ("phase_layout", "phase_autoroute", "phase_routing_metrics")


@dataclass(frozen=True)
class Operator:
    name: str
    tier: str  # "design" | "board"
    fault: str  # the defect family it belongs to
    expect: str  # the check that should stop it
    what: str


OPERATORS: dict[str, Operator] = {o.name: o for o in (
    # -- design --------------------------------------------------------------------------
    Operator("short_rail_to_ground", "design", "short", "ERC (supply on ground)",
             "the supply rail with the most IC supply pins is joined to ground"),
    Operator("short_signals", "design", "short", "ERC (driver contention)",
             "two signal nets on neighbouring pins of one IC are joined"),
    Operator("open_signal_pin", "design", "open", "ERC (unconnected / single-pin net)",
             "one IC signal pin on a point-to-point net is left unconnected"),
    Operator("swap_supply_ground_pins", "design", "swapped pins", "ERC (pin role vs net)",
             "an IC's supply pin and ground pin trade nets"),
    Operator("swap_in_out_pins", "design", "swapped pins", "ERC (driver contention / undriven input)",
             "an IC output pin and input pin trade nets"),
    Operator("reverse_diode", "design", "swapped pins", "ERC (diode across a rail)",
             "a diode or LED between a rail and ground is fitted the other way round"),
    Operator("float_ground_pin", "design", "open", "L4-NET-003",
             "one of an IC's several ground pins (exposed pad first) is left unconnected"),
    Operator("remove_decoupling", "design", "missing decoupling", "SIG-012 / L4-INT-006",
             "the capacitors that decouple one IC's supply are removed"),
    Operator("remove_rail_decoupling", "design", "missing decoupling", "SIG-012",
             "every capacitor between the busiest IC supply rail and ground is removed"),
    Operator("undeclared_rail_voltage", "design", "undeclared voltage", "ENV (voltage unknown)",
             "the declared voltage of a supply rail whose name does not state it is removed"),
    Operator("unprogrammable_processor", "design", "programming unreachable", "INT-002",
             "every programming pin of each processor is left unconnected"),
    Operator("usb_data_open", "design", "open", "INT-002 / L4-INT-005",
             "a USB connector's data pins are disconnected"),
    # -- board ---------------------------------------------------------------------------
    Operator("copper_short", "board", "short", "KiCad DRC (short)",
             "a track joins the two closest pads of different nets"),
    Operator("delete_track", "board", "open", "KiCad DRC (unconnected) / FAB-021",
             "the longest track of a signal net is deleted"),
    Operator("narrow_power_track", "board", "trace too narrow", "KiCad DRC (net-class width)",
             "the widest power net's tracks are drawn at half width"),
    Operator("rules_lost_narrow_track", "board", "trace too narrow", "PWR-025 (width vs current)",
             "the rules file loses its net-class rules and the busiest rail is drawn at the fab minimum width"),
    Operator("underrated_copper", "board", "trace too narrow", "PWR-025 (width vs current)",
             "the busiest rail is declared to carry the current its copper is half wide enough for"),
    Operator("clearance_below_fab", "board", "clearance too small", "L4-VER-002 (fab-profile DRC)",
             "the design clearance is loosened to 0.1 mm and one track widened to 0.1 mm from another net"),
    Operator("voltage_clearance", "board", "clearance too small", "HV-004 (spacing vs voltage)",
             "a net is declared at the voltage whose spacing is twice the copper gap it was routed with"),
    Operator("connector_recessed", "board", "connector set back", "PLA-002",
             "the outline edge beside a side-entry connector moves out until the connector is 3 mm inside"),
    Operator("footprint_removed", "board", "missing part", "PCB parity",
             "a footprint is deleted from the delivered board"),
)}


# =========================================================================================
# Design data helpers (target selection from pin types / symbols / net roles)
# =========================================================================================

_GROUND_TOKENS = ("GND", "VSS", "GROUND", "AGND", "DGND", "PGND", "EP", "EPAD", "PAD", "TAB", "THERMAL")


def _tokens(name: str) -> list[str]:
    return [t for t in re.split(r"[^A-Z0-9+]+", (name or "").upper()) if t]


def _lib(comp: Any) -> str:
    return str(comp.symbol or "").split(":")[0]


def _is_connector(comp: Any) -> bool:
    return bool(re.match(r"^(Connector|TestPoint|USB)", _lib(comp), re.I)) or (comp.refdes or "")[:1] == "J"


def _is_ic(comp: Any) -> bool:
    if comp.virtual or comp.dnp or _is_connector(comp) or len(comp.pins) <= 2:
        return False
    return not re.match(r"^(Device|Switch|Button_Switch|Jumper|Mechanical|Graphic)", _lib(comp), re.I)


def _is_cap(comp: Any) -> bool:
    from openhac.compiler.ir_erc import is_capacitor

    return is_capacitor(comp)


def _ground_nets(cir: Any) -> set[str]:
    return {n.name for n in cir.nets.values() if n.is_ground}


def _net_pins(cir: Any, net: str) -> list[tuple[Any, Any]]:
    out = []
    for comp in cir.components.values():
        if comp.virtual:
            continue
        for pin in comp.pins.values():
            if pin.connected_net_id == net and pin.pin_type != "no_connect":
                out.append((comp, pin))
    return out


def _signal_net(cir: Any, net: str | None) -> bool:
    if not net or net not in cir.nets or net.startswith("__"):
        return False
    n = cir.nets[net]
    return not (n.is_ground or n.is_power)


def _is_ground_pin(pin: Any) -> bool:
    return any(t in _GROUND_TOKENS or re.fullmatch(r"[AP]?GND\d*|VSS\w*", t) for t in _tokens(pin.name))


def _supply_pins(comp: Any, cir: Any) -> list[Any]:
    grounds = _ground_nets(cir)
    return [p for p in comp.pins.values()
            if p.pin_type in ("power_in", "power") and p.connected_net_id and p.connected_net_id not in grounds
            and not _is_ground_pin(p)]


def _ground_pins(comp: Any, cir: Any) -> list[Any]:
    grounds = _ground_nets(cir)
    return [p for p in comp.pins.values() if p.connected_net_id in grounds]


def _pin_key(pin: Any) -> tuple:
    m = re.match(r"(\D*)(\d+)$", str(pin.number))
    return (m.group(1), int(m.group(2))) if m else (str(pin.number), 0)


# -- live objects --------------------------------------------------------------------------


def _circuit() -> Any:
    from openhac.circuit import get_default_circuit

    return get_default_circuit()


def _part(ref: str) -> Any:
    for p in _circuit().parts:
        if p.refdes == ref:
            return p
    raise KeyError(ref)


def _pin(ref: str, num: str) -> Any:
    return _part(ref).pins[str(num)]


def _net(name: str) -> Any:
    for n in _circuit().nets:
        if n.name == name:
            return n
    raise KeyError(name)


def _disconnect(ref: str, num: str) -> None:
    pin = _pin(ref, num)
    net = getattr(pin, "net", None)
    if net is not None:
        net.remove_pin(pin)
    pin.net = None


def _move(ref: str, num: str, net_name: str) -> None:
    _net(net_name).add_pin(_pin(ref, num))


def _merge(keep: str, gone: str) -> None:
    """*gone* becomes part of *keep*, as ``keep += gone`` in a design does."""
    net = _net(keep)
    net += _net(gone)


def _remove_component(board: Any, ref: str) -> None:
    part = _part(ref)
    for pin in part.get_pins():
        if getattr(pin, "net", None) is not None:
            pin.net.remove_pin(pin)
            pin.net = None
    circuit = _circuit()
    circuit.parts = [p for p in circuit.parts if p is not part]
    for mod in board._get_all_modules():
        keep = [c for c in mod.components if getattr(c, "part", c) is not part]
        if len(keep) != len(mod.components):
            mod.components[:] = keep
            for k, v in list(mod.components_by_name.items()):
                if getattr(v, "part", v) is part:
                    del mod.components_by_name[k]


# =========================================================================================
# Design operators: (board, cir) -> description, or None when the board has no target
# =========================================================================================


def _supply_rails(cir: Any) -> list[tuple[int, str]]:
    counts: dict[str, int] = {}
    for comp in cir.components.values():
        if _is_ic(comp):
            for p in _supply_pins(comp, cir):
                counts[p.connected_net_id] = counts.get(p.connected_net_id, 0) + 1
    return sorted(((-n, net) for net, n in counts.items()))


def op_short_rail_to_ground(board: Any, cir: Any) -> str | None:
    rails = _supply_rails(cir)
    grounds = sorted(_ground_nets(cir))
    if not rails or not grounds:
        return None
    rail, gnd = rails[0][1], grounds[0]
    _merge(gnd, rail)
    return f"{rail} joined to {gnd}"


def op_short_signals(board: Any, cir: Any) -> str | None:
    for comp in sorted((c for c in cir.components.values() if _is_ic(c)), key=lambda c: -len(c.pins)):
        pins = sorted((p for p in comp.pins.values() if _signal_net(cir, p.connected_net_id)), key=_pin_key)
        for a, b in zip(pins, pins[1:]):
            if a.connected_net_id != b.connected_net_id and _pin_key(b)[1] - _pin_key(a)[1] == 1:
                _merge(a.connected_net_id, b.connected_net_id)
                return f"{comp.refdes} pins {a.number} ({a.connected_net_id}) and {b.number} ({b.connected_net_id}) joined"
    return None


def op_open_signal_pin(board: Any, cir: Any) -> str | None:
    rank = {"input": 0, "bidirectional": 1, "output": 2}
    best = None
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if not _is_ic(comp):
            continue
        for p in comp.pins.values():
            net = p.connected_net_id
            if not _signal_net(cir, net) or len(_net_pins(cir, net)) != 2:
                continue
            key = (rank.get(p.pin_type, 3), comp.refdes, _pin_key(p))
            if best is None or key < best[0]:
                best = (key, comp, p)
    if best is None:
        return None
    _, comp, p = best
    _disconnect(comp.refdes, p.number)
    return f"{comp.refdes} pin {p.number} ({p.name}) left off {p.connected_net_id}"


def op_swap_supply_ground_pins(board: Any, cir: Any) -> str | None:
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if not _is_ic(comp):
            continue
        sup, gnd = sorted(_supply_pins(comp, cir), key=_pin_key), sorted(_ground_pins(comp, cir), key=_pin_key)
        if sup and gnd:
            s, g = sup[0], gnd[0]
            _move(comp.refdes, s.number, g.connected_net_id)
            _move(comp.refdes, g.number, s.connected_net_id)
            return f"{comp.refdes} pin {s.number} ({s.name}) on {g.connected_net_id}, pin {g.number} ({g.name}) on {s.connected_net_id}"
    return None


def op_swap_in_out_pins(board: Any, cir: Any) -> str | None:
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if not _is_ic(comp):
            continue
        outs = sorted((p for p in comp.pins.values() if p.pin_type == "output" and _signal_net(cir, p.connected_net_id)),
                      key=_pin_key)
        ins = sorted((p for p in comp.pins.values() if p.pin_type == "input" and _signal_net(cir, p.connected_net_id)),
                     key=_pin_key)
        for o in outs:
            for i in ins:
                if o.connected_net_id != i.connected_net_id:
                    _move(comp.refdes, o.number, i.connected_net_id)
                    _move(comp.refdes, i.number, o.connected_net_id)
                    return f"{comp.refdes} output {o.number} ({o.name}) and input {i.number} ({i.name}) swapped"
    return None


def _diode_pins(comp: Any) -> tuple[Any, Any] | None:
    """(anode, cathode) of a two-terminal diode or LED, from the symbol's pin names."""
    if comp.virtual or comp.dnp or len(comp.pins) != 2:
        return None
    if not re.match(r"^(Device:(D|LED)|Diode:|LED:)", str(comp.symbol or ""), re.I):
        return None
    a = next((p for p in comp.pins.values() if _tokens(p.name)[:1] in (["A"], ["ANODE"])), None)
    k = next((p for p in comp.pins.values() if _tokens(p.name)[:1] in (["K"], ["C"], ["CATHODE"])), None)
    return (a, k) if a is not None and k is not None else None


def op_reverse_diode(board: Any, cir: Any) -> str | None:
    grounds = _ground_nets(cir)
    rails = {n.name for n in cir.nets.values() if n.is_power and n.name not in grounds}
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        ak = _diode_pins(comp)
        if ak is None:
            continue
        a, k = ak
        nets = {a.connected_net_id, k.connected_net_id}
        if nets & rails and nets & grounds:
            _move(comp.refdes, a.number, k.connected_net_id)
            _move(comp.refdes, k.number, a.connected_net_id)
            return f"{comp.refdes} reversed (anode now on {k.connected_net_id})"
    return None


def op_float_ground_pin(board: Any, cir: Any) -> str | None:
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if not _is_ic(comp):
            continue
        gnd = _ground_pins(comp, cir)
        if len(gnd) < 2:
            continue
        exposed = [p for p in gnd if set(_tokens(p.name)) & {"EP", "EPAD", "PAD", "TAB", "THERMAL"}]
        p = (exposed or sorted(gnd, key=_pin_key))[-1]
        _disconnect(comp.refdes, p.number)
        return f"{comp.refdes} ground pin {p.number} ({p.name}) left unconnected"
    return None


def op_remove_decoupling(board: Any, cir: Any) -> str | None:
    """The capacitors to ground on one IC's supply nets that sit in the IC's own module."""
    grounds = _ground_nets(cir)
    module_of = {}
    for mod in board._get_all_modules():
        for c in mod.components:
            ref = getattr(getattr(c, "part", c), "refdes", None)
            if ref:
                module_of[ref] = mod.name
    best = None
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if not _is_ic(comp):
            continue
        supply = {p.connected_net_id for p in _supply_pins(comp, cir)}
        caps = []
        for cap in cir.components.values():
            if cap.dnp or not _is_cap(cap) or module_of.get(cap.refdes) != module_of.get(comp.refdes):
                continue
            nets = {p.connected_net_id for p in cap.pins.values()}
            if len(nets) == 2 and nets & supply and nets & grounds:
                caps.append(cap.refdes)
        if caps and (best is None or len(caps) > len(best[1])):
            best = (comp.refdes, sorted(caps))
    if best is None:
        return None
    for ref in best[1]:
        _remove_component(board, ref)
    return f"{', '.join(best[1])} (decoupling {best[0]}) removed"


def op_remove_rail_decoupling(board: Any, cir: Any) -> str | None:
    """Every capacitor between the rail that feeds the most IC supply pins and ground."""
    grounds = _ground_nets(cir)
    for _n, rail in _supply_rails(cir):
        caps = sorted(c.refdes for c in cir.components.values()
                      if not c.dnp and _is_cap(c) and {p.connected_net_id for p in c.pins.values()} & {rail}
                      and {p.connected_net_id for p in c.pins.values()} & grounds)
        if caps:
            for ref in caps:
                _remove_component(board, ref)
            return f"all {len(caps)} capacitor(s) from {rail} to ground removed ({', '.join(caps)})"
    return None


def op_undeclared_rail_voltage(board: Any, cir: Any) -> str | None:
    declared = dict(getattr(board, "declared_supply_voltages_v", None) or {})
    counts = {net: n for n, net in _supply_rails(cir)}
    from openhac.compiler.elaborator import _infer_rail_voltage

    # A rail whose name states its voltage (3V3, VIN_24V) still has a known voltage once its
    # declaration is gone, so removing it is no defect. Only rails the name says nothing about count.
    cands = sorted((counts.get(k, 0), k) for k in declared if k in cir.nets and _infer_rail_voltage(k) is None)
    if not cands:
        return None
    rail = cands[0][1]
    for k in list(declared):
        if k == rail or k == rail.lower():
            board.declared_supply_voltages_v.pop(k, None)
    for attr in ("_declared_rails", "_power_rail_intents"):
        val = getattr(board, attr, None)
        if isinstance(val, dict):
            for k in list(val):
                if str(k).lower() == rail.lower():
                    val.pop(k)
        elif isinstance(val, list):
            val[:] = [r for r in val if str((r or {}).get("rail") or (r or {}).get("net") or (r or {}).get("name") or "").lower()
                      != rail.lower()]
    try:
        _net(rail).voltage_v = 0.0
    except KeyError:
        pass
    return f"declared voltage of {rail} removed"


def op_unprogrammable_processor(board: Any, cir: Any) -> str | None:
    from openhac.compiler.programmability import _methods, _pins_named

    done = []
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if comp.virtual or comp.dnp or _is_connector(comp):
            continue
        methods = _methods(comp)
        if not methods:
            continue
        nums = sorted({p.number for m in methods for names in m["pins"] for p in _pins_named(comp, names)
                       if p.connected_net_id and p.connected_net_id in cir.nets
                       and not cir.nets[p.connected_net_id].is_power and not cir.nets[p.connected_net_id].is_ground})
        for num in nums:
            _disconnect(comp.refdes, num)
        if nums:
            done.append(f"{comp.refdes} pins {', '.join(nums)}")
    return ("programming pins left unconnected: " + "; ".join(done)) if done else None


def op_usb_data_open(board: Any, cir: Any) -> str | None:
    for comp in sorted(cir.components.values(), key=lambda c: c.refdes):
        if not _is_connector(comp) or "USB" not in str(comp.symbol or "").upper():
            continue
        data = [p for p in comp.pins.values()
                if (p.name or "").upper().replace("USB", "").strip("_ ") in ("D+", "D-", "DP", "DM", "DN")
                and _signal_net(cir, p.connected_net_id)]
        if data:
            for p in data:
                _disconnect(comp.refdes, p.number)
            return f"{comp.refdes} data pins {', '.join(sorted(p.number for p in data))} disconnected"
    return None


DESIGN_OPS: dict[str, Callable[[Any, Any], str | None]] = {
    "short_rail_to_ground": op_short_rail_to_ground,
    "short_signals": op_short_signals,
    "open_signal_pin": op_open_signal_pin,
    "swap_supply_ground_pins": op_swap_supply_ground_pins,
    "swap_in_out_pins": op_swap_in_out_pins,
    "reverse_diode": op_reverse_diode,
    "float_ground_pin": op_float_ground_pin,
    "remove_decoupling": op_remove_decoupling,
    "remove_rail_decoupling": op_remove_rail_decoupling,
    "undeclared_rail_voltage": op_undeclared_rail_voltage,
    "unprogrammable_processor": op_unprogrammable_processor,
    "usb_data_open": op_usb_data_open,
}


# =========================================================================================
# Board operators: geometry on the delivered .kicad_pcb (pcbnew) and design-at-signoff
# =========================================================================================


@dataclass
class BoardCtx:
    pcb: Path
    board: Any  # the design, already loaded
    cir: Any
    netclasses: dict
    after_fill: list[Callable[[], None]]
    #: Design changes the board is judged against (net -> amps, net -> volts), re-applied to the
    #: design in the process that runs the gates.
    design_edits: dict = field(default_factory=lambda: {"net_current_a": {}, "net_voltage_v": {}})
    removed: list = field(default_factory=list)


def _mm(v: float) -> float:
    return float(v) / 1e6


def _iu(v: float) -> int:
    return int(round(float(v) * 1e6))


def _tracks(b: Any) -> list[Any]:
    return [t for t in b.GetTracks() if t.GetClass() == "PCB_TRACK"]


def _zone_nets(b: Any) -> set[str]:
    return {z.GetNetname() for z in b.Zones() if not z.GetIsRuleArea() and z.GetNetname()}


def _seg_dist(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / L2))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _segseg(a0, a1, b0, b1) -> float:
    def inter(p1, p2, p3, p4) -> bool:
        def cr(o, a, b):
            return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
        d1, d2, d3, d4 = cr(p3, p4, p1), cr(p3, p4, p2), cr(p1, p2, p3), cr(p1, p2, p4)
        return bool((d1 * d2 < 0) and (d3 * d4 < 0))
    if inter(a0, a1, b0, b1):
        return 0.0
    return min(_seg_dist(a0, b0, b1), _seg_dist(a1, b0, b1), _seg_dist(b0, a0, a1), _seg_dist(b1, a0, a1))


def _power_nets(ctx: BoardCtx) -> list[str]:
    grounds = _ground_nets(ctx.cir)
    return [n.name for n in ctx.cir.nets.values() if n.is_power and n.name not in grounds]


def _busiest_rail(ctx: BoardCtx, b: Any) -> str | None:
    """The non-ground power net with the most track length (it carries the board's current)."""
    zones = _zone_nets(b)
    length: dict[str, float] = {}
    for t in _tracks(b):
        n = t.GetNetname()
        if n in _power_nets(ctx) and n not in zones:
            length[n] = length.get(n, 0.0) + _mm(t.GetLength())
    if not length:
        return None
    from openhac.compiler.pcb_physics import collect_net_currents_a

    cur = collect_net_currents_a(ctx.board)
    return max(length, key=lambda n: (cur.get(n, 0.0), length[n]))


def bop_copper_short(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    best = None
    pads = [(fp.GetReference(), p) for fp in b.GetFootprints() for p in fp.Pads() if p.GetNetname()]
    for i, (ra, pa) in enumerate(pads):
        if not pa.IsOnLayer(pcbnew.F_Cu):
            continue
        for rb, pb in pads[i + 1:]:
            if pb.GetNetname() == pa.GetNetname() or not pb.IsOnLayer(pcbnew.F_Cu):
                continue
            d = (pa.GetPosition() - pb.GetPosition()).EuclideanNorm()
            if best is None or d < best[0]:
                best = (d, ra, pa, rb, pb)
    if best is None:
        return None
    _, ra, pa, rb, pb = best
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(pa.GetPosition())
    t.SetEnd(pb.GetPosition())
    t.SetWidth(_iu(0.2))
    t.SetLayer(pcbnew.F_Cu)
    t.SetNet(pa.GetNet())
    b.Add(t)
    return f"track from {ra}.{pa.GetNumber()} ({pa.GetNetname()}) to {rb}.{pb.GetNumber()} ({pb.GetNetname()})"


def bop_delete_track(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    zones = _zone_nets(b)
    signal = {n.name for n in ctx.cir.nets.values() if not (n.is_power or n.is_ground)}
    cands = [t for t in _tracks(b) if t.GetNetname() in signal and t.GetNetname() not in zones and not t.IsLocked()]
    if not cands:
        return None
    t = max(cands, key=lambda x: (x.GetLength(), x.GetNetname()))
    desc = f"{_mm(t.GetLength()):.2f} mm track of {t.GetNetname()} deleted"
    b.Remove(t)
    ctx.removed.append(t)  # removed items stay owned here until the board is saved
    return desc


def bop_narrow_power_track(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    rail = _busiest_rail(ctx, b)
    if rail is None:
        return None
    tr = [t for t in _tracks(b) if t.GetNetname() == rail]
    w = min(_mm(t.GetWidth()) for t in tr)
    new = max(0.1, round(w / 2, 3))
    for t in tr:
        t.SetWidth(_iu(new))
    return f"{len(tr)} track(s) of {rail} narrowed from {w:.3f} to {new:.3f} mm"


def _required_width(amps: float) -> float:
    from openhac.core.physics import ipc2221_width_mm

    return ipc2221_width_mm(amps, min_width_mm=0.0)


def _amps_for_width(width_mm: float) -> float:
    """Current at which IPC-2221 (external, 1 oz, 10 C rise) asks for *width_mm*."""
    from openhac.core.physics import _B, _C, _K_EXTERNAL, OZ_TO_MIL

    area = (width_mm / 0.0254) * OZ_TO_MIL
    return float(_K_EXTERNAL * (10.0 ** _B) * area ** _C)


def _board_rule(ctx: BoardCtx, key: str, default: float) -> float:
    try:
        data = json.loads(ctx.pcb.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        return float(data["board"]["design_settings"]["rules"][key])
    except (OSError, KeyError, TypeError, ValueError):
        return default


def bop_rules_lost_narrow_track(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    rail = _busiest_rail(ctx, b)
    if rail is None:
        return None
    from openhac.compiler.pcb_physics import collect_net_currents_a

    amps = collect_net_currents_a(ctx.board).get(rail, 0.0)
    # The narrowest track the board's own minimum allows: legal everywhere but for the current.
    fab_min = max(0.127, _board_rule(ctx, "min_track_width", 0.127))
    need = _required_width(amps) if amps > 0 else 0.0
    if need <= fab_min:
        # The copper is legal for its current at the fab minimum: also declare the current the
        # narrow copper cannot carry, the way a design grows after its rules file was written.
        amps = round(_amps_for_width(2 * fab_min), 3)
        ctx.design_edits["net_current_a"][rail] = amps
    tr = [t for t in _tracks(b) if t.GetNetname() == rail]
    for t in tr:
        t.SetWidth(_iu(fab_min))

    def lose_rules() -> None:
        dru = ctx.pcb.with_suffix(".kicad_dru")
        dru.write_text("(version 1)\n", encoding="utf-8")
        pro = ctx.pcb.with_suffix(".kicad_pro")
        data = json.loads(pro.read_text(encoding="utf-8"))
        ns = data.setdefault("net_settings", {})
        ns["classes"] = [c for c in ns.get("classes", []) if c.get("name") == "Default"]
        ns["netclass_assignments"] = {}
        ns["netclass_patterns"] = []
        pro.write_text(json.dumps(data, indent=2), encoding="utf-8")

    ctx.after_fill.append(lose_rules)
    return f"rules file without net classes; {len(tr)} track(s) of {rail} at {fab_min} mm, {amps:g} A declared"


def bop_underrated_copper(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    rail = _busiest_rail(ctx, b)
    if rail is None:
        return None
    w = min(_mm(t.GetWidth()) for t in _tracks(b) if t.GetNetname() == rail)
    amps = round(_amps_for_width(2 * w), 3)
    ctx.design_edits["net_current_a"][rail] = amps
    return f"{rail} declared at {amps:g} A (IPC-2221 needs {2 * w:.3f} mm; routed {w:.3f} mm)"


def _items(b: Any, pcbnew: Any) -> list[tuple[str, str, str, Any]]:
    """(kind, layer, net, geometry) of every copper item: segments and pad boxes."""
    out: list[tuple[str, str, str, Any]] = []
    for t in _tracks(b):
        s, e = t.GetStart(), t.GetEnd()
        out.append(("track", b.GetLayerName(t.GetLayer()), t.GetNetname(),
                    ((_mm(s.x), _mm(s.y)), (_mm(e.x), _mm(e.y)), _mm(t.GetWidth()), t)))
    for fp in b.GetFootprints():
        for p in fp.Pads():
            bb = p.GetBoundingBox()
            box = (_mm(bb.GetX()), _mm(bb.GetY()), _mm(bb.GetX() + bb.GetWidth()), _mm(bb.GetY() + bb.GetHeight()))
            for lay in p.GetLayerSet().CuStack():
                out.append(("pad", b.GetLayerName(lay), p.GetNetname(), box))
    return out


def _gap_track_to(item: tuple, seg: tuple) -> float:
    (a0, a1, w, _t) = seg
    kind, _lay, _net, g = item
    if kind == "track":
        b0, b1, w2, _ = g
        return float(_segseg(a0, a1, b0, b1) - w / 2 - w2 / 2)
    x0, y0, x1, y1 = g
    edges = [((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))]
    inside = any(x0 <= p[0] <= x1 and y0 <= p[1] <= y1 for p in (a0, a1))
    return float((0.0 if inside else min(_segseg(a0, a1, e0, e1) for e0, e1 in edges)) - w / 2)


def _closest_gap(b: Any, pcbnew: Any) -> tuple[float, Any, str] | None:
    """The closest track-to-track gap between two nets on one layer (above 0.15 mm). Only
    tracks: their outline is exact, while a pad's bounding box overstates how close a round
    or rotated pad comes, and the seeded gap would not be there."""
    items = [i for i in _items(b, pcbnew) if i[0] == "track"]
    best = None
    for kind, lay, net, g in items:
        if not net:
            continue
        for other in items:
            if other[1] != lay or other[2] == net or not other[2]:
                continue
            gap = _gap_track_to(other, g)
            if gap > 0.15 and (best is None or gap < best[0]):
                best = (gap, g[3], other[2])
    return best


def bop_clearance_below_fab(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    found = _closest_gap(b, pcbnew)
    if found is None:
        return None
    gap, t, other = found
    w = _mm(t.GetWidth())
    t.SetWidth(_iu(w + 2 * (gap - 0.1)))

    def loosen() -> None:
        pro = ctx.pcb.with_suffix(".kicad_pro")
        data = json.loads(pro.read_text(encoding="utf-8"))
        for c in data.get("net_settings", {}).get("classes", []):
            c["clearance"] = 0.1
        rules = data.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rules", {})
        rules["min_clearance"] = 0.1
        pro.write_text(json.dumps(data, indent=2), encoding="utf-8")
        dru = ctx.pcb.with_suffix(".kicad_dru")
        if dru.is_file():
            dru.write_text(re.sub(r"\(constraint clearance \(min [0-9.]+mm\)", "(constraint clearance (min 0.1mm)",
                                  dru.read_text(encoding="utf-8")), encoding="utf-8")

    ctx.after_fill.append(loosen)
    return f"design clearance 0.1 mm; a {t.GetNetname()} track widened to {0.1:.2f} mm from {other} (was {gap:.3f} mm)"


def bop_voltage_clearance(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    from openhac.core.safety_tables import clearance_mm_ipc2221

    found = _closest_gap(b, pcbnew)
    if found is None:
        return None
    gap, t, other = found
    net, near = t.GetNetname(), other
    if net in _ground_nets(ctx.cir):
        net, near = other, net
    # The lowest voltage whose external clearance is at least twice the measured gap.
    volts = next((v for v in range(5, 2001, 5) if clearance_mm_ipc2221(v) >= 2 * gap), None)
    if volts is None:
        return None
    ctx.design_edits["net_voltage_v"][net] = float(volts)
    return f"{net} declared at {volts} V; it was routed {gap:.3f} mm from {near}"


def bop_connector_recessed(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    cfile = ctx.pcb.with_name(ctx.pcb.stem + ".openhac-constraints.json")
    refs = []
    if cfile.is_file():
        refs = [r["a"][0] for r in json.loads(cfile.read_text()).get("constraints", []) if r.get("kind") == "plug_access"]
    if not refs:
        return None
    from openhac.compiler.constraint_verify import PLUG_LOPSIDED, footprint_boxes, pad_centres

    # Only side-entry connectors need an edge: their contacts sit at the back of the body
    # and the plug goes in at the front, which is the side that has to face out.
    text = ctx.pcb.read_text(encoding="utf-8")
    boxes, outline = footprint_boxes(text)
    centres = pad_centres(text)
    if outline is None:
        return None
    # The outline's own coordinates: pcbnew's bounding box adds half the line width.
    x0, y0, x1, y1 = outline
    best = None
    for ref in refs:
        if ref not in boxes or ref not in centres:
            continue
        fx0, fy0, fx1, fy1 = boxes[ref]
        cx, cy = centres[ref]
        fx, fy = (cx - (fx0 + fx1) / 2) / ((fx1 - fx0) or 1.0), (cy - (fy0 + fy1) / 2) / ((fy1 - fy0) or 1.0)
        if max(abs(fx), abs(fy)) <= PLUG_LOPSIDED:
            continue
        if abs(fx) > abs(fy):
            side, d = ("L", fx0 - x0) if fx > 0 else ("R", x1 - fx1)
        else:
            side, d = ("T", fy0 - y0) if fy > 0 else ("B", y1 - fy1)
        if best is None or abs(d) < abs(best[0]):
            best = (d, side, ref)
    if best is None:
        return None
    d_edge, side, ref = best
    # Leave a clear 3 mm between the connector body and the new edge. A connector that already
    # overhangs the outline (USB, barrel jack) needs the edge moved by more than 3 mm for that.
    shift = 3.0 - d_edge
    edge = {"L": x0, "R": x1, "T": y0, "B": y1}[side]
    for d in b.GetDrawings():
        if d.GetLayer() != pcbnew.Edge_Cuts:
            continue
        pts = []
        if hasattr(d, "GetStart") and hasattr(d, "GetEnd"):
            pts = [("Start", d.GetStart()), ("End", d.GetEnd())]
        for which, p in pts:
            x, y = _mm(p.x), _mm(p.y)
            if side in "LR" and abs(x - edge) < 1e-3:
                x += -shift if side == "L" else shift
            elif side in "TB" and abs(y - edge) < 1e-3:
                y += -shift if side == "T" else shift
            else:
                continue
            getattr(d, f"Set{which}")(pcbnew.VECTOR2I(_iu(x), _iu(y)))
    return f"outline edge {side} moved {shift:.2f} mm out, leaving {ref} 3 mm inside the edge"


def bop_footprint_removed(ctx: BoardCtx, b: Any, pcbnew: Any) -> str | None:
    fps = sorted((fp for fp in b.GetFootprints() if any(p.GetNetname() for p in fp.Pads())),
                 key=lambda f: (len(f.Pads()), f.GetReference()))
    if not fps:
        return None
    fp = fps[0]
    ref = fp.GetReference()
    b.Remove(fp)
    ctx.removed.append(fp)
    return f"footprint {ref} deleted"


BOARD_OPS: dict[str, Callable[[BoardCtx, Any, Any], str | None]] = {
    "copper_short": bop_copper_short,
    "delete_track": bop_delete_track,
    "narrow_power_track": bop_narrow_power_track,
    "rules_lost_narrow_track": bop_rules_lost_narrow_track,
    "underrated_copper": bop_underrated_copper,
    "clearance_below_fab": bop_clearance_below_fab,
    "voltage_clearance": bop_voltage_clearance,
    "connector_recessed": bop_connector_recessed,
    "footprint_removed": bop_footprint_removed,
}

assert set(DESIGN_OPS) | set(BOARD_OPS) == set(OPERATORS), "every operator needs an implementation"


# =========================================================================================
# Runners (each in its own process: a board script fills the process-wide circuit)
# =========================================================================================


def _write(out: Path, rec: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / RESULT_FILE).write_text(json.dumps(rec, indent=2, default=str) + "\n", encoding="utf-8")


def _phase_of(tb: Any) -> str:
    phase = ""
    for frame, _ in traceback.walk_tb(tb):
        if frame.f_code.co_name.startswith("phase_"):
            phase = frame.f_code.co_name
    return phase


def _catcher(exc: BaseException) -> dict:
    from openhac.core.base import OpenHaCError

    msg = str(exc).strip()
    ours = isinstance(exc, OpenHaCError)
    if isinstance(exc, BaseExceptionGroup):  # ERC raises every finding together
        subs = list(exc.exceptions)
        ours = bool(subs) and all(isinstance(e, OpenHaCError) for e in subs)
        msg = "; ".join(f"{type(e).__name__}: {e}" for e in subs)
    return {"type": type(exc).__name__, "openhac_error": ours,
            "phase": _phase_of(exc.__traceback__), "message": msg[:1200]}


def _load(script: str) -> Any:
    import openhac.cli as cli
    from openhac.compiler.board_sidecars import apply_board_sidecars

    apply_board_sidecars(script, enabled=True)
    return cli._find_board_instance(cli._load_user_script(script))


def run_design(script: str, name: str, op: str, out: Path, extra: list[str]) -> int:
    """Fabrication compile of *script* with operator *op* applied after the script runs."""
    import openhac.cli as cli
    from openhac.compiler.elaborator import elaborate

    rec: dict[str, Any] = {"op": op, "tier": "design", "board": name, **asdict(OPERATORS[op])}
    found = cli._find_board_instance

    def mutate(user_module: Any) -> Any:
        board = found(user_module)
        rec["mutation"] = DESIGN_OPS[op](board, elaborate(board=board))
        if rec["mutation"] is None:
            rec["status"] = "n/a"
            _write(out, rec)
            sys.exit(NOT_APPLICABLE_EXIT)
        return board

    cli._find_board_instance = mutate
    argv = ["compile", script, "--name", name, "--compile-goal", "fabrication", "-o", str(out),
            "--no-freerouting-gui", *extra]
    try:
        cli.main(argv)
        rec.update(status="missed", caught=False)
    except SystemExit as e:
        if e.code == NOT_APPLICABLE_EXIT:
            return NOT_APPLICABLE_EXIT
        ok = e.code in (0, None)
        rec.update(status="missed" if ok else "caught", caught=not ok, catcher={"type": "SystemExit",
                   "message": f"exit {e.code}", "openhac_error": True, "phase": ""})
    except BaseException as e:  # noqa: BLE001 - the result is the point
        c = _catcher(e)
        status = "caught" if c["openhac_error"] else "crashed"
        if status == "caught" and c["phase"] in INCIDENTAL_PHASES:
            status = "incidental"
        rec.update(caught=True, catcher=c, status=status)
    _write(out, rec)
    return 0


_PROJECT_SUFFIXES = (".kicad_pcb", ".kicad_pro", ".kicad_dru", ".kicad_prl", ".net", ".openhac-constraints.json",
                     ".openhac-netclasses.json", ".openhac-manifest.json")


def copy_project(src: Path, name: str, dst: Path) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    for suf in _PROJECT_SUFFIXES:
        f = src / f"{name}{suf}"
        if f.is_file():
            shutil.copy2(f, dst / f.name)
    lib = src / "fp-lib-table"
    if lib.is_file():
        shutil.copy2(lib, dst / lib.name)
    return dst / f"{name}.kicad_pcb"


def mutate_board_file(ctx: BoardCtx, op: str) -> str | None:
    """Apply board operator *op* to ``ctx.pcb`` in place; project rules survive pcbnew's save."""
    import pcbnew

    from openhac.compiler.fab_design_settings import fill_copper_zones_file

    pro, dru = ctx.pcb.with_suffix(".kicad_pro"), ctx.pcb.with_suffix(".kicad_dru")
    keep = {p: p.read_bytes() for p in (pro, dru) if p.is_file()}

    def restore() -> None:
        for p, data in keep.items():
            p.write_bytes(data)

    b = pcbnew.LoadBoard(str(ctx.pcb))
    has_zones = any(not z.GetIsRuleArea() for z in b.Zones())
    desc = BOARD_OPS[op](ctx, b, pcbnew)
    if desc is None:
        return None
    pcbnew.SaveBoard(str(ctx.pcb), b)
    restore()
    if has_zones:
        fill_copper_zones_file(str(ctx.pcb))
        restore()
    for fn in ctx.after_fill:
        fn()
    return desc


def signoff(board: Any, pcb: Path, name: str) -> list[dict]:
    """Run the compile's delivered-board gates on *pcb* as a fabrication compile would. One
    record per gate that refused it (empty: the board would have been released)."""
    from openhac.compiler import compile_pipeline as cp

    board.compile_goal = "fabrication"
    board._last_autoroute_path = "freerouting"
    state = cp.CompileState(board=board, project_name=name, generate_bom=False, auto_route=True,
                            export_schematic=False, allow_risky_part_lookups=False, kicad_sch_erc=False,
                            kicad_sch_erc_format="json", source_script_path=None, output_dir=str(pcb.parent),
                            release_zip_path=None)
    for fn in cp.DESIGN_STATE_PHASES:
        fn(state)
    caught = []
    for gate in cp.DELIVERED_BOARD_GATES:
        try:
            gate(state)
        except Exception as e:  # noqa: BLE001
            caught.append({"gate": gate.__name__, **_catcher(e)})
    return caught


def apply_design_edits(board: Any, edits: dict) -> None:
    for net, amps in (edits.get("net_current_a") or {}).items():
        board.set_net_current(net, float(amps), note="fault injection")
    volts = edits.get("net_voltage_v") or {}
    if volts:
        board.declared_supply_voltages_v = dict(getattr(board, "declared_supply_voltages_v", None) or {})
    for net, v in volts.items():
        board.declared_supply_voltages_v[net] = float(v)
        try:
            _net(net).voltage_v = float(v)
        except KeyError:
            pass


def run_mutate(script: str, name: str, op: str, src: Path, out: Path) -> int:
    """Copy the passing project to *out* and apply board operator *op* (child process: pcbnew
    boards edited in a process cannot be reliably reloaded by the gates in the same process)."""
    from openhac.compiler.elaborator import elaborate

    board = _load(script)
    pcb = copy_project(src, name, out)
    ncj = src / f"{name}.openhac-netclasses.json"
    ctx = BoardCtx(pcb=pcb, board=board, cir=elaborate(board=board),
                   netclasses=json.loads(ncj.read_text()) if ncj.is_file() else {}, after_fill=[])
    desc = mutate_board_file(ctx, op)
    (out / "mutation.json").write_text(json.dumps({"mutation": desc, "design_edits": ctx.design_edits}, indent=2))
    return 0


def run_board(script: str, name: str, op: str, src: Path, out: Path) -> int:
    import subprocess

    rec: dict[str, Any] = {"op": op, "tier": "board", "board": name, **asdict(OPERATORS[op])}
    r = subprocess.run([sys.executable, "-m", "openhac.compiler.fault_inject", "mutate", "--script", script,
                        "--name", name, "--op", op, "--from", str(src), "-o", str(out)],
                       capture_output=True, text=True)
    mfile = out / "mutation.json"
    if r.returncode != 0 or not mfile.is_file():
        rec.update(status="harness_error", error=(r.stdout + r.stderr)[-2000:])
        _write(out, rec)
        return 1
    m = json.loads(mfile.read_text())
    rec["mutation"] = m["mutation"]
    if rec["mutation"] is None:
        rec["status"] = "n/a"
        _write(out, rec)
        return NOT_APPLICABLE_EXIT
    rec["design_edits"] = m["design_edits"]
    board = _load(script)
    apply_design_edits(board, m["design_edits"])
    pcb = out / f"{name}.kicad_pcb"
    try:
        caught = signoff(board, pcb, name)
    except Exception as e:  # noqa: BLE001
        caught = [{"gate": "signoff", **_catcher(e)}]
    real = [c for c in caught if c.get("openhac_error")]
    rec.update(caught=bool(caught), catchers=caught,
               status="caught" if real else ("crashed" if caught else "missed"))
    if caught:
        rec["catcher"] = (real or caught)[0]
    _write(out, rec)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("tier", choices=("design", "board", "mutate", "list"))
    ap.add_argument("--script")
    ap.add_argument("--name")
    ap.add_argument("--op")
    ap.add_argument("--from", dest="src", help="board tier: directory of the passing compile")
    ap.add_argument("-o", "--output")
    ap.add_argument("extra", nargs="*", help="design tier: extra compile arguments (after --)")
    a = ap.parse_args(argv)
    if a.tier == "list":
        for o in OPERATORS.values():
            print(f"{o.tier:6} {o.name:26} {o.fault:24} {o.expect}")
        return 0
    if a.tier == "mutate":
        return run_mutate(a.script, a.name, a.op, Path(a.src), Path(a.output))
    if OPERATORS[a.op].tier != a.tier:
        ap.error(f"{a.op} is a {OPERATORS[a.op].tier} operator")
    out = Path(a.output)
    if a.tier == "design":
        return run_design(a.script, a.name, a.op, out, list(a.extra))
    return run_board(a.script, a.name, a.op, Path(a.src), out)


if __name__ == "__main__":
    sys.exit(main())
