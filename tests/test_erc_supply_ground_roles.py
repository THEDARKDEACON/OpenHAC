"""ERC-001b: a part's own supply and ground pins wired to the wrong nets (shorted or swapped)."""

from __future__ import annotations

from openhac.compiler.ir_erc import supply_ground_role_conflicts
from openhac.ir.circuit_ir import CircuitIR, ComponentNode, NetNode, PinNode


def _ir(parts: dict[str, dict[str, tuple[str, str, str | None]]], nets: dict[str, dict]) -> CircuitIR:
    """parts: ref -> {pin number: (name, pin_type, net)}; nets: name -> NetNode kwargs."""
    comps = {}
    paths: dict[str, list[str]] = {n: [] for n in nets}
    for ref, pins in parts.items():
        pn = {}
        for num, (name, ptype, net) in pins.items():
            pn[num] = PinNode(number=num, name=name, pin_type=ptype, connected_net_id=net, is_connected=net is not None)
            if net in paths:
                paths[net].append(f"{ref}.{num}")
        comps[ref] = ComponentNode(fq_path=f"root.{ref}", refdes=ref, mpn="X", value="X", footprint="X", pins=pn)
    nodes = {n: NetNode(net_id=n, name=n, connected_pin_paths=tuple(paths[n]), **kw) for n, kw in nets.items()}
    return CircuitIR(name="t", components=comps, nets=nodes)


NETS = {"GND": {"is_ground": True}, "3V3": {"is_power": True, "voltage": 3.3}, "VIN": {"is_power": True, "voltage": 5.0},
        "SIG": {}}


def _ldo(vin: str, gnd: str, vout: str) -> dict:
    return {"1": ("GND", "power_in", gnd), "2": ("VOUT", "power_out", vout), "3": ("VIN", "power_in", vin)}


def test_correct_wiring_is_clean():
    ir = _ir({"U1": _ldo("VIN", "GND", "3V3"),
              "U2": {"1": ("VDD", "power_in", "3V3"), "2": ("VSS", "power_in", "GND"), "3": ("PA0", "bidirectional", "SIG")}},
             NETS)
    assert supply_ground_role_conflicts(ir) == []


def test_supply_shorted_to_ground_on_one_part():
    ir = _ir({"U2": {"1": ("VDD", "power_in", "GND"), "2": ("VSS", "power_in", "GND"), "3": ("PA0", "bidirectional", "SIG")}},
             NETS)
    out = supply_ground_role_conflicts(ir)
    assert len(out) == 1 and "U2" in out[0] and "shorted" in out[0]


def test_swapped_supply_and_ground():
    ir = _ir({"U1": _ldo(vin="GND", gnd="VIN", vout="3V3")}, NETS)
    out = supply_ground_role_conflicts(ir)
    assert len(out) == 1 and "swapped" in out[0] and "U1.1 (GND)" in out[0]


def test_vbat_tied_to_ground_is_allowed():
    # RTCs and MCUs ask for an unused backup-battery pin to be grounded.
    ir = _ir({"U3": {"1": ("VBAT", "power_in", "GND"), "2": ("GND", "power_in", "GND"), "3": ("VCC", "power_in", "3V3")}},
             NETS)
    assert supply_ground_role_conflicts(ir) == []


def test_split_supply_part_on_a_negative_rail_is_not_called_swapped():
    nets = dict(NETS, VNEG={"is_power": True, "voltage": -5.0})
    ir = _ir({"U4": {"1": ("VDD", "power_in", "GND"), "2": ("VSS", "power_in", "VNEG"), "3": ("OUT", "output", "SIG")}}, nets)
    assert supply_ground_role_conflicts(ir) == []


def test_connectors_and_unconnected_pins_are_skipped():
    ir = _ir({"J1": {"1": ("VCC", "power_in", "GND"), "2": ("GND", "power_in", "GND"), "3": ("D", "passive", "SIG")},
              "U5": {"1": ("VCC", "power_in", "__NOCONNECT"), "2": ("GND", "power_in", "__NOCONNECT"),
                     "3": ("A", "input", "SIG")}},
             NETS)
    assert supply_ground_role_conflicts(ir) == []


def test_signal_pins_named_like_supplies_are_ignored():
    # Only pins the symbol marks as power count: an input called "VIN_SENSE" is a signal.
    ir = _ir({"U6": {"1": ("VIN", "input", "GND"), "2": ("GND", "power_in", "GND"), "3": ("VCC", "power_in", "3V3")}},
             NETS)
    assert supply_ground_role_conflicts(ir) == []
