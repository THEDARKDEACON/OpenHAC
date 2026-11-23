"""Decoupling capacitors are drawn beside the IC they serve (no KiCad libraries needed)."""

from __future__ import annotations

import pytest

from openhac.core.net import Net
from openhac.core.part import Part, Pin
from openhac.schematic.decoupling import Decap, assign_decoupling, capacitance, decap_pins
from openhac.schematic.structured import Cluster, PartGeom, _place_decap_row, overlaps
from openhac.schematic.util import iter_pins, pin_num


def _part(ref: str, module: str, pins: list[tuple[str, Net]], value: str = "", symbol: str = "") -> Part:
    fields = {"OpenHaC_Module": module}
    if symbol:
        fields["kicad_symbol"] = symbol
    p = Part(ref, "", fields, [Pin(n, n, "passive") for n, _ in pins], value=value or ref)
    for n, net in pins:
        p[n] += net
    return p


def _cap(ref: str, module: str, rail: Net, gnd: Net, value: str = "100nF", flip: bool = False) -> Part:
    a, b = (gnd, rail) if flip else (rail, gnd)
    return _part(ref, module, [("1", a), ("2", b)], value=value, symbol="Device:C")


@pytest.fixture
def nets():
    return {n: Net(n) for n in ("3V3", "VBUS", "GND", "SDA", "SCL", "SIG")}


def _by_cap(decaps) -> dict[str, str]:
    return {d.cap.ref: d.ic.ref for d in decaps}


def test_capacitor_goes_to_ic_in_its_own_module_then_named_parent(nets):
    mcu = _part("U1", "Mcu", [("VDD1", nets["3V3"]), ("VDD2", nets["3V3"]), ("VSS", nets["GND"]), ("PA0", nets["SDA"])])
    ldo = _part("U2", "LdoChip", [("VIN", nets["VBUS"]), ("VOUT", nets["3V3"]), ("GND", nets["GND"])])
    c_own = _cap("C1", "Mcu", nets["3V3"], nets["GND"])
    c_named = _cap("C2", "LdoCaps", nets["3V3"], nets["GND"])
    c_loose = _cap("C3", "McuLocalCaps", nets["3V3"], nets["GND"])  # no name match: most rail pins
    got = _by_cap(assign_decoupling([mcu, ldo, c_own, c_named, c_loose]))
    assert got == {"C1": "U1", "C2": "U2", "C3": "U1"}


def test_shared_signal_nets_pick_the_ic(nets):
    mcu = _part("U1", "Mcu", [("VDD1", nets["3V3"]), ("VDD2", nets["3V3"]), ("VSS", nets["GND"])])
    sensor = _part("U2", "Sensor", [("VDD", nets["3V3"]), ("GND", nets["GND"]), ("SDA", nets["SDA"])])
    pull = _part("R1", "SensorBits", [("1", nets["SDA"]), ("2", nets["3V3"])], symbol="Device:R")
    cap = _cap("C1", "SensorBits", nets["3V3"], nets["GND"])
    assert _by_cap(assign_decoupling([mcu, sensor, pull, cap])) == {"C1": "U2"}


def test_connectors_rank_after_ics(nets):
    usb = _part("J1", "Usb", [("A4", nets["VBUS"]), ("B4", nets["VBUS"]), ("A9", nets["VBUS"]), ("GND", nets["GND"])])
    ldo = _part("U1", "Power", [("VIN", nets["VBUS"]), ("VOUT", nets["3V3"]), ("GND", nets["GND"])])
    cap = _cap("C1", "Bulk", nets["VBUS"], nets["GND"], "10uF")
    assert _by_cap(assign_decoupling([usb, ldo, cap])) == {"C1": "U1"}


def test_only_rail_to_ground_capacitors_on_the_same_page(nets):
    mcu = _part("U1", "Mcu", [("VDD", nets["3V3"]), ("VSS", nets["GND"]), ("PA0", nets["SIG"])])
    signal_cap = _cap("C1", "Mcu", nets["SIG"], nets["GND"])
    resistor = _part("R1", "Mcu", [("1", nets["3V3"]), ("2", nets["GND"])], symbol="Device:R")
    other_page = _cap("C2", "Other", nets["3V3"], nets["GND"])
    pages = {"U1": "A", "C2": "B"}
    got = assign_decoupling([mcu, signal_cap, resistor, other_page], page=lambda p: pages.get(p.ref, "A"))
    assert got == []


def test_decap_pins_orders_rail_first(nets):
    cap = _cap("C1", "M", nets["3V3"], nets["GND"], flip=True)
    rail, gnd = decap_pins(cap)
    assert rail.net is nets["3V3"] and gnd.net is nets["GND"]


@pytest.mark.parametrize(
    ("value", "farads"),
    [("100nF", 100e-9), ("4u7", 4.7e-6), ("C_MCU_10U", 10e-6), ("C_RS485_100N", 100e-9), ("C_BULK", 0.0)],
)
def test_capacitance_reads_values_and_generated_names(value, farads):
    p = _part("C1", "M", [], value=value)
    assert capacitance(p) == pytest.approx(farads)


# --- Row geometry ------------------------------------------------------------------------


def _geoms(nets, *, vdd_up: bool, flip_cap: bool):
    ic = _part("U1", "M", [("VDD", nets["3V3"]), ("VSS", nets["GND"]), ("IO", nets["SIG"])])
    vdd, vss, io = iter_pins(ic)
    vdd_at = ((0.0, 10.16), (0.0, 1.0)) if vdd_up else ((-10.16, 2.54), (-1.0, 0.0))
    ic_geom = PartGeom(ic, (-7.62, -7.62, 7.62, 7.62), [
        (vdd, *vdd_at[0], vdd_at[1]),
        (vss, 0.0, -10.16, (0.0, -1.0)),
        (io, 10.16, 0.0, (1.0, 0.0)),
    ], "U1", "IC")
    caps, geoms = [], {ic: ic_geom}
    for i in range(4):
        c = _cap(f"C{i + 1}", "M", nets["3V3"], nets["GND"], flip=flip_cap)
        p1, p2 = iter_pins(c)
        geoms[c] = PartGeom(c, (-1.0, -2.0, 1.0, 2.0), [(p1, 0.0, 3.81, (0.0, 1.0)), (p2, 0.0, -3.81, (0.0, -1.0))],
                            c.ref, "100nF")
        rail, gnd = decap_pins(c)
        caps.append(Decap(c, ic, rail, gnd, "3V3"))
    return ic, geoms, caps


@pytest.mark.parametrize("vdd_up", [True, False])
@pytest.mark.parametrize("flip_cap", [False, True])
def test_decap_row_sits_beside_ic_with_rail_up(nets, vdd_up, flip_cap):
    ic, geoms, caps = _geoms(nets, vdd_up=vdd_up, flip_cap=flip_cap)
    c = Cluster()
    c.items[ic] = (0.0, 0.0, 0.0)
    c.boxes.append(geoms[ic].envelope((0.0, 0.0), 0.0))
    ic_env = c.boxes[0]
    _place_decap_row(c, ic, geoms, caps)

    ic_body, ic_pins = geoms[ic].world((0.0, 0.0), 0.0)
    vdd_y = next(y for p, _x, y, _d in ic_pins if pin_num(p) == "VDD")
    envs = []
    for d in caps:
        x, y, r = c.items[d.cap]
        g = geoms[d.cap]
        _body, pins = g.world((x, y), r)
        outward = {pin_num(p): dd for p, _x, _y, dd in pins}
        assert outward[pin_num(d.rail_pin)] == (0, -1)  # rail symbol on top
        env = g.envelope((x, y), r)
        if vdd_up:  # a row above the IC, on the side its supply pin faces
            assert env[3] <= ic_env[1]
        else:  # supply pin faces left with nothing below it: hung on the pin's line
            rail_y = next(py for p, _x, py, _d in pins if pin_num(p) == pin_num(d.rail_pin))
            assert rail_y == pytest.approx(vdd_y) and env[2] <= ic_body[0] + 1e-6
        envs.append(env)
    for i, a in enumerate(envs):
        for b in envs[i + 1:]:
            assert not overlaps(a, b)
    if vdd_up:
        assert all(not overlaps(e, ic_env) for e in envs)
        assert min(ic_env[1] - e[3] for e in envs) < 4 * 2.54  # kept close
