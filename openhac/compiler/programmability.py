"""Can each processor on the board be given its first firmware (L4-INT-002)?

``rs485_node`` passed every check with its debug pins unconnected and its boot pin tied to ground:
a perfectly routed board that can never run. For every processor this looks up the ways it can be
programmed (``database/programming.json``, read from datasheets; or debug pins the part names
itself) and follows the copper: a method works when all its pins reach a connector, a test point or
a USB-serial bridge, and its boot straps can be held at the level it needs at reset.

Processors are recognised by part number and symbol library, parts and nets never by the names the
design gives them.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from openhac.ir.circuit_ir import CircuitIR, ComponentNode, PinNode

RULE = "INT-002"
_RECORDS = Path(__file__).resolve().parent.parent / "database" / "programming.json"

#: Symbol libraries whose parts run firmware or hold a configuration that has to be loaded.
_PROCESSOR_LIB = re.compile(r"^(MCU|CPU|DSP|FPGA|CPLD)(_|$)", re.I)
#: The radio-module library mixes plain radios with modules that run firmware.
_PROCESSOR_MODULE = re.compile(r"^(RF_Module|RF_Bluetooth|RF_WiFi):(ESP|nRF5|MDBT|BL6|BMD|RAK|Particle|CMWX)", re.I)
_ACCESS_LIB = re.compile(r"^(Connector|TestPoint)", re.I)
_SWITCH_LIB = re.compile(r"^(Switch|Button_Switch|Jumper)", re.I)
_TRANSISTOR_LIB = re.compile(r"^Transistor", re.I)
_DRIVER_TYPES = frozenset({"output", "bidirectional", "inout", "tri_state", "tristate", "open_collector", "open_drain",
                           "open_emitter"})

#: Debug ports recognised from the part's own pin names, whatever the part.
_SELF_NAMED: tuple[dict[str, Any], ...] = (
    {"name": "SWD", "pins": [["SWDIO"], ["SWCLK", "SWDCLK"]]},
    {"name": "JTAG", "pins": [["TMS", "JTMS"], ["TCK", "JTCK"], ["TDI", "JTDI"], ["TDO", "JTDO"]]},
    {"name": "UPDI", "pins": [["UPDI"]]},
)


@dataclass
class ProcessorResult:
    ref: str
    mpn: str
    state: str  # "pass", "fail" or "incomplete" (no record of how it is programmed)
    method: str = ""
    reasons: list[str] = field(default_factory=list)

    def message(self) -> str:
        if self.state == "incomplete":
            return (f"{RULE}: {self.ref} ({self.mpn}) is a processor with no record of how it is programmed, so this "
                    "was not checked. Add it to openhac/database/programming.json")
        return (f"{RULE}: {self.ref} ({self.mpn}) cannot be programmed. " + "; ".join(self.reasons)
                + ". Bring one method's pins to a header or test points")


@lru_cache(maxsize=1)
def _families() -> tuple[dict[str, Any], ...]:
    return tuple(json.loads(_RECORDS.read_text(encoding="utf-8"))["families"])


def _norm(token: str) -> str:
    t = token.upper()
    m = re.fullmatch(r"(?:GP)?IO(\d+)", t)
    return f"GPIO{int(m.group(1))}" if m else t


def _pin_names(pin: PinNode) -> set[str]:
    """A pin's own name, its alternates (``PA13/JTMS``) and their pieces (``IO20_RXD``)."""
    raw = pin.name or ""
    parts = [raw, *re.split(r"[\s/(),~{}]+", raw)]
    parts += [x for p in parts for x in re.split(r"[_-]+", p)]
    return {_norm(p) for p in parts if p}


def _pins_named(comp: ComponentNode, names: list[str]) -> list[PinNode]:
    want = {_norm(n) for n in names}
    return [p for p in comp.pins.values() if _pin_names(p) & want]


def _lib(comp: ComponentNode) -> str:
    return (comp.symbol or "").split(":")[0]


def _is(rx: re.Pattern[str], comp: ComponentNode) -> bool:
    return bool(rx.match(_lib(comp)) or rx.match((comp.footprint or "").split(":")[0]))


def _partner(comp: ComponentNode, num: str) -> str | None:
    """The other end of a series resistor, ferrite or fuse; resistor packs pair 1-8, 2-7, ..."""
    if not re.search(r"(^|[:_])(R|L|Ferrite|Fuse|Polyfuse)($|_|\d)", comp.symbol or "", re.I):
        return None
    pins = sorted(comp.pins, key=lambda n: (len(n), n))
    if len(pins) == 2:
        return pins[1] if num == pins[0] else pins[0]
    if "pack" in comp.symbol.lower() and len(pins) % 2 == 0 and num in pins:
        return pins[len(pins) - 1 - pins.index(num)]
    return None


class _Graph:
    def __init__(self, cir: CircuitIR):
        self.parts = {r: c for r, c in cir.components.items() if not c.virtual and not c.dnp}
        self.rails = {n.name: ("low" if n.is_ground else "high") for n in cir.nets.values()
                      if n.is_ground or (n.is_power and n.voltage)}
        self.on_net: dict[str, list[tuple[ComponentNode, PinNode]]] = {}
        for c in self.parts.values():
            for p in c.pins.values():
                # Unused pins all share one "no connect" net that is not a net on the board.
                if p.connected_net_id in cir.nets and p.pin_type != "no_connect":
                    self.on_net.setdefault(p.connected_net_id, []).append((c, p))

    def net_of(self, pin: PinNode) -> str | None:
        """The pin's net when something else is on it."""
        net = pin.connected_net_id
        return net if net and len(self.on_net.get(net, [])) > 1 else None

    def reach(self, net: str) -> tuple[list[tuple[ComponentNode, PinNode]], set[str]]:
        """Pins joined to *net* directly or through series parts, and the rails such parts end on."""
        seen, todo, rails = {net}, [net], set()
        pins: list[tuple[ComponentNode, PinNode]] = []
        while todo:
            for comp, pin in self.on_net.get(todo.pop(), []):
                pins.append((comp, pin))
                other = _partner(comp, pin.number)
                far = comp.pins[other].connected_net_id if other else None
                if not far or far in seen:
                    continue
                if far in self.rails:
                    rails.add(self.rails[far])
                    continue
                seen.add(far)
                todo.append(far)
        return pins, rails

    def accessible(self, pin: PinNode, own_ref: str, *, bridges: bool = True) -> bool:
        net = self.net_of(pin)
        if net is None or net in self.rails:
            return False
        pins, _ = self.reach(net)
        if any(_is(_ACCESS_LIB, c) for c, _p in pins):
            return True
        return bridges and any(c.refdes != own_ref and self._is_bridge(c, p) for c, p in pins)

    def _is_bridge(self, comp: ComponentNode, pin: PinNode) -> bool:
        """*pin* is the serial side of a USB-serial bridge whose USB side reaches a connector."""
        if not _pin_names(pin) & {"TXD", "RXD", "TX", "RX", "TXD1", "RXD1"} or _is(_PROCESSOR_LIB, comp):
            return False
        usb = [p for p in comp.pins.values()
               if (p.name or "").upper().replace("USB", "").strip("_ ") in ("D+", "D-", "DP", "DM", "DN", "UD+", "UD-")]
        return len(usb) >= 2 and all(self.accessible(p, comp.refdes, bridges=False) for p in usb)

    def strap_problem(self, comp: ComponentNode, strap: dict[str, Any]) -> str | None:
        pins = _pins_named(comp, strap["names"])
        need, label = strap["level"], strap["names"][0]
        if not pins:
            return f"{label} is not among its pins"
        pin = pins[0]
        net = self.net_of(pin)
        if net is None:
            if strap.get("default") == need:
                return None
            return f"{label} is unconnected and has to be {need} at reset"
        if net in self.rails:
            return None if self.rails[net] == need else f"{label} is tied {self.rails[net]} and has to be {need} at reset"
        others, pulls = self.reach(net)
        for c, p in others:
            if c.refdes == comp.refdes:
                continue
            if (_is(_ACCESS_LIB, c) or _is(_SWITCH_LIB, c) or _is(_TRANSISTOR_LIB, c)
                    or (len(c.pins) > 2 and (p.pin_type or "") in _DRIVER_TYPES)):
                return None
        level = next(iter(pulls)) if len(pulls) == 1 else (strap.get("default") if not pulls else None)
        if level == need:
            return None
        held = f"only pulled {level}" if level else "not held at a known level"
        return f"{label} is {held} and has to be {need} at reset, with no button, header or driver on it"


def _methods(comp: ComponentNode) -> list[dict[str, Any]]:
    found = [m for f in _families() if re.match(f["mpn"], comp.mpn or "", re.I) for m in f["methods"]]
    names = {m["name"] for m in found}
    return found + [m for m in _SELF_NAMED if m["name"] not in names and all(_pins_named(comp, p) for p in m["pins"])]


def check_processors(cir: CircuitIR) -> list[ProcessorResult]:
    """One result per fitted processor."""
    g = _Graph(cir)
    out: list[ProcessorResult] = []
    for ref, comp in sorted(g.parts.items()):
        if _is(_ACCESS_LIB, comp):  # a debug header's own SWDIO / SWCLK pins
            continue
        methods = _methods(comp)
        if not methods:
            if _PROCESSOR_LIB.match(_lib(comp)) or _PROCESSOR_MODULE.match(comp.symbol or ""):
                out.append(ProcessorResult(ref, comp.mpn, "incomplete"))
            continue
        res = ProcessorResult(ref, comp.mpn, "fail")
        for m in methods:
            missing = [names[0] for names in m["pins"]
                       if not any(g.accessible(p, ref) for p in _pins_named(comp, names))]
            why = [f"{', '.join(missing)} reach{'es' if len(missing) == 1 else ''} no connector or test point"] if missing else []
            why += [w for w in (g.strap_problem(comp, s) for s in m.get("straps", [])) if w]
            if not why:
                res.state, res.method, res.reasons = "pass", m["name"], []
                break
            res.reasons.append(f"{m['name']}: {' and '.join(why)}")
        out.append(res)
    return out


__all__ = ["ProcessorResult", "RULE", "check_processors"]
