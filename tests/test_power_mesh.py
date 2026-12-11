"""L4-ANA-008: post-layout DC voltage drop. The mesh is checked against hand calculations."""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from openhac.compiler.power_mesh import (
    R_CONTACT,
    Copper,
    Fill,
    Pad,
    PartInfo,
    Track,
    Via,
    analyze,
    build_mesh,
    components,
    insert_pin_ammeters,
    parse_branch_currents,
    raster_cells,
    report_markdown,
    rho_cu,
    stackup_copper_mm,
    subckt_ports,
)

needs_ngspice = pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
T = 0.035  # mm


def _pad(ref, num, net, x, y, w=1.0, h=1.0, layers=("F.Cu",)):
    return Pad(ref, num, net, (x, y), (x - w / 2, y - h / 2, x + w / 2, y + h / 2), layers)


def _two_layer(**kw) -> Copper:
    return Copper(layers=["F.Cu", "B.Cu"], cu_mm={"F.Cu": T, "B.Cu": T}, board_mm=1.6, **kw)


def _solve_two_pads(cu: Copper, net: str, src: tuple[str, str], load: tuple[str, str], amps: float,
                    tmp_path: Path) -> float:
    from openhac.compiler.power_mesh import solve_meshes

    m = build_mesh(cu, net)
    refs = m.pad_nodes[src]
    node = m.pad_nodes[load][0]
    volts = solve_meshes([(m, refs, {node: -amps})], [(0, node)], tmp_path)
    return -volts[(0, node)]


# --------------------------------------------------------------------------------------
# Geometry and mesh structure
# --------------------------------------------------------------------------------------


def test_stackup_copper_thickness_is_read_when_declared():
    text = '(setup (stackup (layer "F.Cu" (type "copper") (thickness 0.07)) (layer "B.Cu" (type "copper") (thickness 0.035))))'
    assert stackup_copper_mm(text) == {"F.Cu": 0.07, "B.Cu": 0.035}
    assert stackup_copper_mm("(setup (pad_to_mask_clearance 0))") == {}


def test_raster_area_and_holes():
    sq = Fill("GND", "F.Cu", ((0, 0), (10, 0), (10, 10), (0, 10)), holes=(((4, 4), (6, 4), (6, 6), (4, 6)),))
    cells = raster_cells(sq, 0.25)
    assert len(cells) * 0.25 ** 2 == pytest.approx(100 - 4, rel=1e-9)
    assert (20, 20) not in cells  # centre (5.125, 5.125) is in the hole


def test_track_resistance_matches_formula():
    cu = _two_layer(tracks=[Track("V", "F.Cu", (0, 0), (20, 0), 0.25)])
    m = build_mesh(cu, "V")
    (_, _, ohms), = m.res
    assert ohms == pytest.approx(rho_cu(25) * 1e3 * 20 / (0.25 * T), rel=1e-9)


def test_track_is_split_where_another_track_tees_into_it():
    cu = _two_layer(tracks=[Track("V", "F.Cu", (0, 0), (20, 0), 0.25), Track("V", "F.Cu", (10, 0), (10, 5), 0.25)])
    m = build_mesh(cu, "V")
    assert len(m.res) == 3
    assert len(set(components(m))) == 1


def test_via_barrel_resistance():
    cu = _two_layer(vias=[Via("V", (0, 0), 0.3, 0.6, ("F.Cu", "B.Cu"))])
    (_, _, ohms), = build_mesh(cu, "V", via_plating_mm=0.02).res
    area = math.pi * ((0.15 + 0.02) ** 2 - 0.15 ** 2)
    assert ohms == pytest.approx(rho_cu(25) * 1e3 * 1.6 / area, rel=1e-9)


def test_unconnected_copper_is_a_separate_component():
    cu = _two_layer(tracks=[Track("V", "F.Cu", (0, 0), (5, 0), 0.25), Track("V", "F.Cu", (10, 0), (15, 0), 0.25)])
    assert len(set(components(build_mesh(cu, "V")))) == 2


# --------------------------------------------------------------------------------------
# Deck handling
# --------------------------------------------------------------------------------------

DECK = """* test
.subckt OH_X P1 P2 P3
R1 P1 P2 1k
.ends OH_X
V_VIN VIN 0 DC 5
XU1 VIN OUT 0 OH_X
R2 OUT 0 1k
RHIZ_U1_2 OUT 0 1G
.control
run
.endc
.end
"""


def test_ammeters_go_on_power_terminals_only_outside_subckts():
    deck, meta = insert_pin_ammeters(DECK, {"VIN", "0"})
    assert "R1 P1 P2 1k" in deck  # subckt body untouched
    assert "XU1 VIN__am1 OUT 0__am2 OH_X" in deck
    assert "VAM1 VIN VIN__am1 DC 0" in deck
    assert "RHIZ_U1_2 OUT 0 1G" in deck  # high-impedance ties are not loads
    assert meta["vam1"] == ("XU1", "vin", 1) and meta["vam3"] == ("R2", "0", 2)
    assert deck.count(".control") == 1 and "print all" in deck
    assert subckt_ports(DECK)["oh_x"] == ["P1", "P2", "P3"]


def test_branch_current_parsing():
    log = "vam1#branch = 1.234e-03\n  i(vam2#branch) = -5.0e-03\nv(vin) = 5\n"
    assert parse_branch_currents(log) == {"vam1": 1.234e-3, "vam2": -5e-3}


# --------------------------------------------------------------------------------------
# Solved against hand calculations (ngspice)
# --------------------------------------------------------------------------------------


@needs_ngspice
def test_drop_along_a_track(tmp_path):
    cu = _two_layer(tracks=[Track("V", "F.Cu", (0, 0), (30, 0), 0.3)],
                    pads=[_pad("J1", "1", "V", 0, 0), _pad("U1", "1", "V", 30, 0)])
    drop = _solve_two_pads(cu, "V", ("J1", "1"), ("U1", "1"), 0.5, tmp_path)
    assert drop == pytest.approx(0.5 * rho_cu(25) * 1e3 * 30 / (0.3 * T), rel=1e-3)


@needs_ngspice
def test_drop_across_a_pour_matches_sheet_resistance(tmp_path):
    """A 40 x 10 mm pour fed across one short edge and drawn from the other: R = rho/t * L/W."""
    fill = Fill("V", "F.Cu", ((0, 0), (40, 0), (40, 10), (0, 10)))
    cu = _two_layer(fills=[fill], pads=[_pad("J1", "1", "V", 0.25, 5, w=0.5, h=10),
                                        _pad("U1", "1", "V", 39.75, 5, w=0.5, h=10)])
    drop = _solve_two_pads(cu, "V", ("J1", "1"), ("U1", "1"), 1.0, tmp_path)
    expected = 1.0 * rho_cu(25) * 1e3 / T * (39.5 / 10)
    assert drop == pytest.approx(expected, rel=0.03)


@needs_ngspice
def test_two_layers_through_a_via(tmp_path):
    cu = _two_layer(tracks=[Track("V", "F.Cu", (0, 0), (10, 0), 0.5), Track("V", "B.Cu", (10, 0), (20, 0), 0.5)],
                    vias=[Via("V", (10, 0), 0.3, 0.6, ("F.Cu", "B.Cu"))],
                    pads=[_pad("J1", "1", "V", 0, 0), _pad("U1", "1", "V", 20, 0, layers=("B.Cu",))])
    drop = _solve_two_pads(cu, "V", ("J1", "1"), ("U1", "1"), 1.0, tmp_path)
    r_track = rho_cu(25) * 1e3 * 10 / (0.5 * T)
    r_via = rho_cu(25) * 1e3 * 1.6 / (math.pi * (0.17 ** 2 - 0.15 ** 2))
    assert drop == pytest.approx(2 * r_track + r_via, rel=1e-3)


def _board(tmp_path, *, budget=None, extra_deck="", extra_pads=()):
    """J1 feeds VIN; R1 (100 ohm) loads it through 20 mm of 0.25 mm track; GND returns alike."""
    pads = [_pad("J1", "1", "VIN", 0, 0), _pad("J1", "2", "GND", 0, 5),
            _pad("R1", "1", "VIN", 20, 0), _pad("R1", "2", "GND", 20, 5), *extra_pads]
    tracks = [Track("VIN", "F.Cu", (0, 0), (20, 0), 0.25), Track("GND", "F.Cu", (0, 5), (20, 5), 0.25)]
    tracks += [Track(p.net, "F.Cu", (20, 0 if p.net == "VIN" else 5), p.pos, 0.25) for p in extra_pads]
    cu = _two_layer(tracks=tracks, pads=pads)
    deck = "\n".join(["* t", "* skipped J1: connector/mechanical (not a SPICE device; nets stay as nodes)",
                      "V_VIN VIN 0 DC 5", "R1 VIN 0 100", extra_deck, ".op", ".end", ""])
    return analyze(cu, deck, rails={"VIN": 5.0}, ground_nets={"GND"},
                   budgets={"VIN": budget} if budget is not None else {},
                   parts={"R1": PartInfo("R1")}, work=tmp_path)


@needs_ngspice
def test_analyze_end_to_end_against_hand_calculation(tmp_path):
    rep = _board(tmp_path)
    r = rho_cu(25) * 1e3 * 20 / (0.25 * T)
    assert rep["state"] == "pass"
    assert rep["nets"]["VIN"]["entry"] == "connector J1"
    assert rep["nets"]["GND"]["entry"].startswith("return to J1")
    # Currents come from the ideal-deck OP (5 V / 100 ohm); the mesh then gives the drop.
    assert rep["nets"]["VIN"]["current_a"] == pytest.approx(0.05, rel=1e-4)
    assert rep["nets"]["VIN"]["worst_drop_mv"] == pytest.approx(0.05 * r * 1000, rel=1e-3)
    assert rep["nets"]["GND"]["worst_rise_mv"] == pytest.approx(0.05 * r * 1000, rel=1e-3)
    assert "Power integrity" in report_markdown(rep)
    assert rep["power_w"]["R1"] == pytest.approx(5.0 ** 2 / 100, rel=1e-4)  # V * I over its terminals


@needs_ngspice
def test_unmodelled_part_uses_the_remaining_budget(tmp_path):
    extra = (_pad("U9", "1", "VIN", 20, 2), _pad("U9", "2", "GND", 20, 7))
    rep = _board(tmp_path, budget=0.15, extra_deck="* skipped U9: digital core (SIM-003; not analog SPICE)",
                 extra_pads=extra)
    assert rep["state"] == "pass"
    assert rep["nets"]["VIN"]["current_a"] == pytest.approx(0.15, rel=1e-3)
    assert any("U9" in n and "split evenly" in n for n in rep["nets"]["VIN"]["notes"])


@needs_ngspice
def test_unmodelled_part_without_budget_is_incomplete(tmp_path):
    extra = (_pad("U9", "1", "VIN", 20, 2), _pad("U9", "2", "GND", 20, 7))
    rep = _board(tmp_path, extra_deck="* skipped U9: digital core (SIM-003; not analog SPICE)", extra_pads=extra)
    assert rep["state"] == "incomplete"
    assert any("no declared current budget" in n for n in rep["nets"]["VIN"]["notes"])


@needs_ngspice
def test_supply_below_datasheet_minimum_fails(tmp_path):
    """A part whose supply pins see less than its datasheet minimum after the drop fails the check."""
    model = SimpleNamespace(ranges=[("1", "2", 4.999, 5.5, "supply")], drives=[])
    cu = _two_layer(tracks=[Track("VIN", "F.Cu", (0, 0), (20, 0), 0.25), Track("GND", "F.Cu", (0, 5), (20, 5), 0.25)],
                    pads=[_pad("J1", "1", "VIN", 0, 0), _pad("J1", "2", "GND", 0, 5),
                          _pad("R1", "1", "VIN", 20, 0), _pad("R1", "2", "GND", 20, 5)])
    deck = "* t\n* skipped J1: connector/mechanical\nV_VIN VIN 0 DC 5\nR1 VIN 0 10\n.op\n.end\n"
    rep = analyze(cu, deck, rails={"VIN": 5.0}, ground_nets={"GND"}, budgets={},
                  parts={"R1": PartInfo("R1", model)}, work=tmp_path)
    (row,) = rep["parts"]
    assert not row["ok"] and row["at_pins_v"] < 4.999
    assert rep["state"] == "fail"


@needs_ngspice
def test_two_connectors_need_a_declared_entry(tmp_path):
    cu = _two_layer(tracks=[Track("VIN", "F.Cu", (0, 0), (20, 0), 0.25)],
                    pads=[_pad("J1", "1", "VIN", 0, 0), _pad("J2", "1", "VIN", 20, 0), _pad("R1", "1", "VIN", 10, 0)])
    deck = "* t\n* skipped J1: connector/mechanical\n* skipped J2: connector/mechanical\nV_VIN VIN 0 DC 5\nR1 VIN 0 100\n.op\n.end\n"
    rep = analyze(cu, deck, rails={"VIN": 5.0}, ground_nets=set(), budgets={}, parts={}, work=tmp_path)
    assert rep["nets"]["VIN"]["state"] == "incomplete"
    rep = analyze(cu, deck, rails={"VIN": 5.0}, ground_nets=set(), budgets={}, parts={}, work=tmp_path,
                  entries={"VIN": ["J2"]})
    assert rep["nets"]["VIN"]["state"] == "pass" and rep["nets"]["VIN"]["entry"] == "declared: J2"


def test_contact_resistance_is_negligible():
    assert R_CONTACT < 1e-3 * rho_cu(25) * 1e3 * 1 / (1 * T)


@needs_ngspice
def test_scipy_and_ngspice_solvers_agree(tmp_path):
    pytest.importorskip("scipy")
    from openhac.compiler.power_mesh import solve_meshes

    fill = Fill("V", "F.Cu", ((0, 0), (12, 0), (12, 6), (0, 6)), holes=(((4, 2), (8, 2), (8, 4), (4, 4)),))
    cu = _two_layer(fills=[fill], pads=[_pad("J1", "1", "V", 0.5, 3), _pad("U1", "1", "V", 11.5, 1),
                                        _pad("U2", "1", "V", 11.5, 5)])
    m = build_mesh(cu, "V")
    refs = m.pad_nodes[("J1", "1")]
    a, b = m.pad_nodes[("U1", "1")][0], m.pad_nodes[("U2", "1")][0]
    job = [(m, refs, {a: -0.3, b: -0.7})]
    fast = solve_meshes(job, [(0, a), (0, b)], tmp_path, solver="scipy")
    slow = solve_meshes(job, [(0, a), (0, b)], tmp_path, solver="ngspice")
    for k in fast:
        assert fast[k] == pytest.approx(slow[k], rel=1e-4)


# --------------------------------------------------------------------------------------
# Board thermal (same copper)
# --------------------------------------------------------------------------------------


def _strip(length=200.0, width=10.0, heater_pads=10):
    ring = ((0, 0), (length, 0), (length, width), (0, width))
    fills = [Fill("GND", lay, ring) for lay in ("F.Cu", "B.Cu")]
    pads = [Pad("U1", str(k + 1), "GND", (0.5, k + 0.5), (0.0, k, 1.0, k + 1.0), ("F.Cu",)) for k in range(heater_pads)]
    return _two_layer(fills=fills, pads=pads), Fill("", "", ring)


def test_thermal_energy_balance(tmp_path):
    pytest.importorskip("scipy")
    from openhac.compiler.board_thermal import ThermalParams, solve_board_thermal

    cu, outline = _strip(length=40.0)
    P = ThermalParams()
    res = solve_board_thermal(cu, outline, {"U1": 0.2}, tmp_path, params=P)
    a = (P.pitch_mm * 1e-3) ** 2
    out = sum(P.h * a * v for (lay, _x, _y), v in res.rise_k.items() if lay in ("F.Cu", "B.Cu"))
    assert out == pytest.approx(0.2, rel=1e-6)  # every watt in leaves through the faces


def test_thermal_long_strip_matches_fin_equation(tmp_path):
    """A long strip heated across one end is a fin: T(x) = T0 * exp(-m x), T0 = P / (W sqrt(2 h sum(k t)))."""
    pytest.importorskip("scipy")
    from openhac.compiler.board_thermal import ThermalParams, solve_board_thermal

    cu, outline = _strip()
    P = ThermalParams()
    res = solve_board_thermal(cu, outline, {"U1": 0.1}, tmp_path, params=P)
    kt = 2 * (P.k_cu * T * 1e-3 + P.k_fr4_xy * 0.8e-3)  # both layers, each carrying half the FR4
    m = math.sqrt(2 * P.h / kt)
    t0 = 0.1 / (10e-3 * math.sqrt(2 * P.h * kt))

    def at(x_mm):
        return sum(res.rise_k[("F.Cu", math.floor(x_mm), iy)] for iy in range(10)) / 10

    assert at(50.5) == pytest.approx(t0 * math.exp(-m * 50.5e-3), rel=0.05)
    assert at(100.5) == pytest.approx(t0 * math.exp(-m * 100.5e-3), rel=0.05)
    assert res.parts[0]["board_temp_c"] == pytest.approx(25 + t0, rel=0.05)


def test_junction_estimate_uses_theta_jc_and_flags_tj_max(tmp_path):
    pytest.importorskip("scipy")
    from openhac.compiler.board_thermal import solve_board_thermal

    cu, outline = _strip(length=40.0)
    res = solve_board_thermal(cu, outline, {"U1": 1.0}, tmp_path,
                              records={"U1": {"theta_jc": 15.0, "theta_ja": 90.0, "tj_max": 125.0}})
    (row,) = res.parts
    assert row["tj_est_c"] == pytest.approx(row["board_temp_c"] + 15.0, abs=0.01)
    assert row["tj_theta_ja_c"] == pytest.approx(25 + 90.0)
    assert row["ok"] is (row["tj_est_c"] <= 125.0)


@needs_ngspice
def test_nonphysical_current_fails_with_the_culprit(tmp_path):
    """An LED straight across an ideal rail (no series resistor) is a circuit error, not a load."""
    cu = _two_layer(pads=[_pad("J1", "1", "VIN", 0, 0), _pad("D1", "2", "VIN", 5, 0), _pad("D1", "1", "GND", 5, 5)],
                    tracks=[Track("VIN", "F.Cu", (0, 0), (5, 0), 0.25)])
    deck = "* t\n* skipped J1: connector/mechanical\n.model DDEFAULT D\nV_VIN VIN 0 DC 3.3\nD1 VIN 0 DDEFAULT\n.op\n.end\n"
    rep = analyze(cu, deck, rails={"VIN": 3.3}, ground_nets={"GND"}, budgets={}, parts={}, work=tmp_path)
    assert rep["state"] == "fail" and rep["reason"].startswith("D1 carries")


@needs_ngspice
def test_budget_current_through_a_regulator_reaches_its_input_and_heats_it(tmp_path):
    """U9 (no model) draws the 3V3 budget; U1, the modelled LDO feeding 3V3 from VIN, passes it on."""
    ldo = SimpleNamespace(drives=["2"], ranges=[("1", "3", None, None, "input voltage")], mpn="")
    pads = [_pad("J1", "1", "VIN", 0, 0), _pad("J1", "2", "GND", 0, 10),
            _pad("U1", "1", "VIN", 10, 0), _pad("U1", "2", "V33", 12, 0), _pad("U1", "3", "GND", 11, 10),
            _pad("U9", "1", "V33", 30, 0), _pad("U9", "2", "GND", 30, 10)]
    tracks = [Track("VIN", "F.Cu", (0, 0), (10, 0), 0.5), Track("V33", "F.Cu", (12, 0), (30, 0), 0.5),
              Track("GND", "F.Cu", (0, 10), (30, 10), 0.5)]
    cu = _two_layer(pads=pads, tracks=tracks)
    deck = "\n".join(["* t", "* skipped J1: connector/mechanical", "* skipped U9: digital core",
                      "V_VIN VIN 0 DC 5", "V_V33 V33 0 DC 3.3", ".op", ".end", ""])
    rep = analyze(cu, deck, rails={"VIN": 5.0, "V33": 3.3}, ground_nets={"GND"}, budgets={"V33": 0.1},
                  parts={"U1": PartInfo("U1", ldo)}, work=tmp_path)
    assert rep["nets"]["V33"]["entry"].startswith("driven by U1")
    assert rep["nets"]["VIN"]["current_a"] == pytest.approx(0.1, rel=1e-6)
    assert rep["power_w"]["U1"] == pytest.approx(0.1 * (5.0 - 3.3), rel=1e-6)
    assert rep["power_w"]["U9"] == pytest.approx(0.1 * 3.3, rel=1e-6)
    assert "budget" in rep["power_basis"]["U9"] and "budget" in rep["power_basis"]["U1"]
