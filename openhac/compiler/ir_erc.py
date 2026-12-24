"""Connectivity ERC on the elaborated :class:`CircuitIR` (ERC-001 / ERC-003).

These checks used to walk the mutable global circuit. Running them on the frozen IR
means ERC sees exactly the graph that the netlist and BOM are written from, so a part
cannot pass ERC and then be dropped (or vice versa).

Pins are reported as ``REF.PIN`` strings.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from openhac.ir.circuit_ir import CircuitIR, ComponentNode, PinNode

_GROUND_NAME_TOKENS = ("GND", "VSS", "GROUND", "VREFN", "COM")
_SUPPLY_NAME_TOKENS = ("OUT", "VCC", "VDD", "3V3", "5V", "12V", "VIN", "VBUS", "BATT")
_RAIL_VOLTAGE_RE = re.compile(r"(\d+)[Vv](\d+)?")
_NUMBER_RE = re.compile(r"[-+]?\d*\.?\d+")


@dataclass
class PinTypeFindings:
    contention: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)


def _net_pins(cir: CircuitIR, connected: tuple[str, ...]) -> list[tuple[str, ComponentNode, PinNode]]:
    out = []
    for path in connected:
        if "." not in path:
            continue
        ref, num = path.rsplit(".", 1)
        comp = cir.components.get(ref)
        if comp is None or comp.virtual:  # PWR_FLAG anchors are not drivers or loads
            continue
        pin = comp.pins.get(num)
        if pin is not None:
            out.append((path, comp, pin))
    return out


def _refined_pin_type(pin: PinNode) -> str:
    """Split generic ``power`` pins into ground / source / sink by name (ERC-001 heuristic)."""
    ptype = (pin.pin_type or "passive").lower()
    if ptype != "power":
        return ptype
    # Whole name tokens only: substring matching classed COMP (compensation) as ground.
    tokens = [t for t in re.split(r"[^A-Z0-9]+", (pin.name or "").upper()) if t]
    if any(t in _GROUND_NAME_TOKENS or re.fullmatch(r"[PAD]?GND\d*", t) for t in tokens):
        return "ground"
    if any(t in _SUPPLY_NAME_TOKENS or re.fullmatch(r"(VCC|VDD|VIN|VOUT)\d*", t) for t in tokens):
        return "power_out" if any(t.startswith("OUT") or t == "VOUT" for t in tokens) else "power_in"
    return ptype


def pin_type_findings(cir: CircuitIR) -> PinTypeFindings:
    """ERC-001 driver contention and power-source-on-ground shorts."""
    findings = PinTypeFindings()
    for net in cir.nets.values():
        drivers: list[str] = []
        sources: list[str] = []
        grounds: list[str] = []
        for path, _comp, pin in _net_pins(cir, net.connected_pin_paths):
            ptype = _refined_pin_type(pin)
            if ptype in ("output", "power_out"):
                drivers.append(path)
            if ptype == "power_out":
                sources.append(path)
            if ptype == "ground":
                grounds.append(path)
        if len(drivers) > 1 and len(sources) <= 1:
            msg = f"ERC-001: Driver contention on net '{net.name}': Multiple output pins detected {drivers}"
            findings.contention.append(msg)
            findings.other.append(msg)
        if sources and grounds:
            findings.other.append(
                f"CRITICAL SHORT on net '{net.name}': Power source {sources} connected to Ground {grounds}!"
            )
    return findings


# Supply-input pin names (whole tokens). VBAT is left out on purpose: RTCs and MCUs ask for
# an unused backup-battery pin to be grounded.
_SUPPLY_ROLE_RE = re.compile(r"(?:[ADP]?V(?:CC|DD)[A-Z]?(?:IO)?\d*|VCCIO\d*|VDDIO\d*|VIN\d*|VS\d*|V\+)$")
_GROUND_ROLE_RE = re.compile(r"(?:[ADP]?GND\d*|V(?:SS|EE)[A-Z]?\d*|GROUND|V-)$")
_CONNECTOR_PREFIXES = ("J", "P", "CN", "X", "TP", "JP", "SW", "H", "MH", "FID")


def _pin_role(pin: PinNode) -> str | None:
    """``supply`` / ``ground`` from the pin's own name, for pins the symbol marks as power."""
    if (pin.pin_type or "").lower() not in ("power", "power_in", "pwr", "power_input"):
        return None
    tokens = [t for t in re.split(r"[^A-Z0-9+\-]+", (pin.name or "").upper()) if t]
    if not tokens:
        return None
    if any(_GROUND_ROLE_RE.fullmatch(t) for t in tokens):
        return "ground"
    if any(_SUPPLY_ROLE_RE.fullmatch(t) for t in tokens):
        return "supply"
    return None


def supply_ground_role_conflicts(cir: CircuitIR) -> list[str]:
    """ERC-001b: a part's supply-input pin and ground pin wired wrongly.

    Checked per part, from its own pin names, so it does not depend on how a net is named:

    * a supply pin and a ground pin of the same part on one net (the part's supply shorted);
    * a ground pin on a net that carries a positive voltage while one of the part's supply
      pins sits on a ground net (supply and ground swapped).

    Connectors, jumpers, test points and two-pin parts are skipped: their pin names do not
    describe what the pin must be connected to. Parts whose ground pin sits on a negative
    rail (split-supply parts) are skipped for the second rule.
    """
    nets = {n.net_id: n for n in cir.nets.values()}
    out: list[str] = []
    for comp in cir.components.values():
        if comp.virtual or comp.dnp or len(comp.pins) <= 2 or _ref_prefix(comp) in _CONNECTOR_PREFIXES:
            continue
        supply: list[tuple[str, str]] = []  # (pin number, net id)
        ground: list[tuple[str, str]] = []
        for num, pin in comp.pins.items():
            role = _pin_role(pin)
            # Pins left unconnected (SKiDL ``NC``) have no net in the IR.
            if role and pin.connected_net_id in nets:
                (supply if role == "supply" else ground).append((num, pin.connected_net_id))
        if not supply or not ground:
            continue
        shared = {n for _p, n in supply} & {n for _p, n in ground}
        for nid in sorted(shared):
            name = nets[nid].name
            sp = [f"{comp.refdes}.{p} ({comp.pins[p].name})" for p, n in supply if n == nid]
            gp = [f"{comp.refdes}.{p} ({comp.pins[p].name})" for p, n in ground if n == nid]
            out.append(f"ERC-001b: {comp.refdes} supply pin(s) {sp} and ground pin(s) {gp} are on the same net "
                       f"'{name}': the part's supply is shorted.")
        if shared:
            continue
        g_volts = [float(v) for _p, n in ground if (v := nets[n].voltage) is not None]
        if any(v < 0 for v in g_volts):
            continue
        hot_ground = [(p, n) for p, n in ground if not nets[n].is_ground and (nets[n].voltage or 0) > 0]
        grounded_supply = [(p, n) for p, n in supply if nets[n].is_ground]
        if hot_ground and grounded_supply:
            g = ", ".join(f"{comp.refdes}.{p} ({comp.pins[p].name}) on '{nets[n].name}' ({nets[n].voltage:g} V)"
                          for p, n in hot_ground)
            sup = ", ".join(f"{comp.refdes}.{p} ({comp.pins[p].name}) on '{nets[n].name}'" for p, n in grounded_supply)
            out.append(f"ERC-001b: {comp.refdes} supply and ground look swapped: ground pin {g}; supply pin {sup}.")
    return out


def multiple_source_nets(cir: CircuitIR) -> list[tuple[str, list[str]]]:
    """Nets with more than one ``power_out`` pin (allowed, but worth a warning)."""
    out = []
    for net in cir.nets.values():
        sources = [p for p, _c, pin in _net_pins(cir, net.connected_pin_paths) if _refined_pin_type(pin) == "power_out"]
        if len(sources) > 1:
            out.append((net.name, sources))
    return out


def _rated_voltage(comp: ComponentNode) -> float | None:
    raw = comp.attributes.get("Voltage_Rating") if comp.attributes else None
    if raw in (None, ""):
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    m = _NUMBER_RE.search(str(raw))
    return float(m.group(0)) if m else None


def _nominal_net_voltage(name: str, declared: dict[str, float]) -> float | None:
    v = declared.get(name.lower())
    if v is not None:
        return v
    m = _RAIL_VOLTAGE_RE.search(name.lower())
    if not m:
        return None
    try:
        return float(m.group(1) + ("." + m.group(2) if m.group(2) else ""))
    except ValueError:
        return None


def voltage_safety_violations(cir: CircuitIR, declared_supply_voltages_v: dict | None) -> list[str]:
    """ERC-003: net voltage above a pin's domain maximum or a part's catalog voltage rating."""
    declared = {str(k).lower(): float(v) for k, v in (declared_supply_voltages_v or {}).items()}
    violations: list[str] = []
    for net in cir.nets.values():
        nom_v = _nominal_net_voltage(net.name, declared)
        if nom_v is None:
            continue
        for _path, comp, pin in _net_pins(cir, net.connected_pin_paths):
            dom = pin.domain
            if dom is not None and getattr(dom, "nominal_voltage", None) is not None:
                _, p_max = dom.effective_voltage_range()
                if p_max is not None and nom_v > p_max + 0.3:
                    violations.append(
                        f"ERC-003: VOLTAGE MISMATCH on net '{net.name}': Net voltage {nom_v}V exceeds "
                        f"pin {comp.refdes}.{pin.name} domain max {p_max:.2f}V!"
                    )
            v_max = _rated_voltage(comp)
            if v_max is not None and nom_v > v_max:
                violations.append(
                    f"ERC-003: VOLTAGE MISMATCH on net '{net.name}': Net voltage {nom_v}V exceeds "
                    f"component {comp.refdes} ({comp.value}) rating of {v_max}V!"
                )
    return violations


# ---- Component classes from symbol / designator (data), not from part-name strings ----

_REF_PREFIX = re.compile(r"^([A-Za-z]+)\d")


def _ref_prefix(comp: ComponentNode) -> str:
    m = _REF_PREFIX.match(comp.refdes or "")
    return m.group(1).upper() if m else ""


def _symbol(comp: ComponentNode) -> str:
    return str(comp.symbol or comp.attributes.get("kicad_symbol") or comp.attributes.get("kiCad_symbol") or "")


def is_capacitor(comp: ComponentNode) -> bool:
    sym = _symbol(comp)
    return sym.startswith(("Device:C", "Device:CP")) or (_ref_prefix(comp) == "C" and len(comp.pins) == 2)


def is_crystal(comp: ComponentNode) -> bool:
    return _symbol(comp).startswith(("Device:Crystal", "Device:Resonator")) or _ref_prefix(comp) == "Y"


def _ground_nets(cir: CircuitIR) -> set[str]:
    return {n.name for n in cir.nets.values() if n.is_ground}


def _caps_to_ground(cir: CircuitIR) -> dict[str, list[str]]:
    """net name -> capacitors with one terminal on it and the other on a ground net."""
    grounds = _ground_nets(cir)
    out: dict[str, list[str]] = {}
    for comp in cir.physical_components().values():
        if not is_capacitor(comp) or comp.dnp:
            continue
        nets = [p.connected_net_id for p in comp.pins.values() if p.connected_net_id]
        if len(nets) == 2 and (nets[0] in grounds) != (nets[1] in grounds):
            sig = nets[1] if nets[0] in grounds else nets[0]
            out.setdefault(sig, []).append(comp.refdes)
    return out


def missing_decoupling(cir: CircuitIR) -> list[str]:
    """SIG-012: each IC supply-pin net needs at least one capacitor to ground."""
    grounds = _ground_nets(cir)
    caps = _caps_to_ground(cir)
    out = []
    for comp in sorted(cir.physical_components().values(), key=lambda c: c.refdes):
        if comp.dnp or len(comp.pins) <= 2 or is_capacitor(comp):
            continue
        supply_nets = sorted(
            {p.connected_net_id for p in comp.pins.values()
             if p.pin_type in ("power_in", "power") and p.connected_net_id and p.connected_net_id not in grounds}
        )
        for net in supply_nets:
            if net not in caps:
                out.append(f"SIG-012: {comp.refdes} ({comp.value}) supply net '{net}' has no decoupling capacitor to ground.")
    return out


def crystals_without_load_caps(cir: CircuitIR) -> list[str]:
    """Each crystal signal terminal needs a load capacitor to ground."""
    grounds = _ground_nets(cir)
    caps = _caps_to_ground(cir)
    out = []
    for comp in cir.physical_components().values():
        if comp.dnp or not is_crystal(comp):
            continue
        # A three-terminal ceramic resonator with its middle pin grounded has the load
        # capacitors built in (Murata CSTCE and similar): nothing to add.
        if _symbol(comp).startswith("Device:Resonator") and any(
            p.connected_net_id in grounds for p in comp.pins.values()
        ):
            continue
        for pin in comp.pins.values():
            net = pin.connected_net_id
            if net and net not in grounds and net not in caps:
                out.append(f"Crystal {comp.refdes} pin {pin.number} (net '{net}') has no load capacitor to ground.")
    return out
