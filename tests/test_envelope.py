"""L4-MEA-001 / L4-STD-006: fabrication refuses boards beyond the active envelope, and says why."""

from __future__ import annotations

import copy
import json
from types import SimpleNamespace

import pytest

from openhac.compiler.envelope import OutOfEnvelopeError, check_design, check_layout, load_envelope, refusal
from openhac.ir.circuit_ir import CircuitIR, ComponentNode, NetNode, PinNode


def _board(**kw):
    waived = set(kw.pop("waived", ()))
    base = dict(declared_supply_voltages_v={}, layers=2, modules=[], _high_current_nets={}, _diff_pairs=[],
                _power_rail_intents=[], has_waiver=lambda rule: rule in waived)
    return SimpleNamespace(**{**base, **kw})


def _part(ref, symbol="Device:R", footprint="Resistor_SMD:R_0603_1608Metric", nets=("A", "GND"), types=("passive", "passive"), **kw):
    return ComponentNode(ref, ref, "", "", footprint, symbol, **kw,
                         pins={str(i): PinNode(str(i), str(i), connected_net_id=n, pin_type=t)
                               for i, (n, t) in enumerate(zip(nets, types), 1)})


def _cir(*parts, power=(), volts=None):
    names = {p.connected_net_id for c in parts for p in c.pins.values()}
    return CircuitIR("t", components={c.refdes: c for c in parts},
                     nets={n: NetNode(n, n, connected_pin_paths=("X.1",), is_ground=n == "GND", is_power=n in power,
                                      voltage=(volts or {}).get(n)) for n in names})


def _rules(rep):
    return {r.rule for r in rep.broken}


def test_small_low_voltage_board_is_inside():
    rep = check_design(_board(declared_supply_voltages_v={"A": 24.0}), _cir(_part("R1")))
    assert not rep.broken
    assert rep.state == "incomplete"  # the layout half has not run yet


@pytest.mark.parametrize("volts,broken", [(24.0, False), (24.1, True), (-48.0, True), (230.0, True)])
def test_voltage_limit(volts, broken):
    rep = check_design(_board(declared_supply_voltages_v={"A": volts}), _cir(_part("R1")))
    assert ("ENV-VOLTAGE" in _rules(rep)) is broken
    if broken:
        assert rep.state == "out_of_envelope" and "net A" in refusal(rep)


def test_mains_part_is_refused_whatever_voltage_is_declared():
    psu = _part("PS1", "Converter_ACDC:HLK-PM03", "Converter_ACDC:Converter_ACDC_HiLink_HLK-PMxx")
    assert "ENV-MAINS" in _rules(check_design(_board(), _cir(psu)))
    dcdc = _part("PS1", "Converter_DCDC:TSR_1-2450", "Converter_DCDC:Converter_DCDC_TRACO_TSR-1")
    assert "ENV-MAINS" not in _rules(check_design(_board(), _cir(dcdc)))


def test_power_net_without_a_voltage_is_unknown_not_safe():
    """An inverter welder with no declarations measured as a 3.3 V board."""
    cir = _cir(_part("R1", nets=("WELD", "GND")))
    rep = check_design(_board(_high_current_nets={"WELD": {"current_a": 1.0}}), cir)
    assert _rules(rep) == {"ENV-VOLTAGE-UNKNOWN"} and rep.state == "incomplete"
    assert not check_design(_board(_high_current_nets={"WELD": {"current_a": 1.0}}, declared_supply_voltages_v={"WELD": 12}), cir).broken


def test_supply_output_pin_needs_a_voltage_but_signals_and_tied_grounds_do_not():
    reg = _part("U1", "Regulator_Linear:X", "SOT", nets=("N7", "SIG"), types=("power_out", "output"))
    rep = check_design(_board(), _cir(reg))
    assert [r.measured for r in rep.broken] == [["N7"]]
    tie = _part("NT1", "Device:NetTie_2", "NetTie:NetTie-2_SMD_Pad2.0mm", nets=("AGND", "GND"))
    assert not check_design(_board(_power_rail_intents=[{"net": "AGND"}]), _cir(tie)).broken


def test_current_parts_layers_bga_and_pair_limits():
    many = _cir(*[_part(f"R{i}") for i in range(51)])
    assert _rules(check_design(_board(), many)) == {"ENV-PARTS"}
    unfitted = _cir(*[_part(f"R{i}", dnp=i > 49) for i in range(60)])
    assert not check_design(_board(), unfitted).broken
    one = _cir(_part("R1"))
    b = _board(_high_current_nets={"A": {"current_a": 3.5}}, declared_supply_voltages_v={"A": 5}, layers=6,
               _diff_pairs=[{"name": "USB", "standard": "usb2-hs"}])
    assert _rules(check_design(b, one)) == {"ENV-CURRENT", "ENV-LAYERS", "ENV-SIGNALS"}
    bga = _cir(_part("U1", "FPGA_Lattice:ICE40", "Package_BGA:BGA-256_14.0x14.0mm_Layout16x16_P0.8mm"))
    assert "ENV-BGA" in _rules(check_design(_board(), bga))


def test_undeclared_pair_speed_is_reported_as_not_checked():
    rep = check_design(_board(_diff_pairs=[{"name": "ETH", "standard": None}]), _cir(_part("R1")))
    assert not rep.broken and any("ETH" in n for n in rep.not_checked)


def test_named_waiver_lifts_one_limit_only():
    b = _board(declared_supply_voltages_v={"A": 48}, layers=6, waived=["ENV-VOLTAGE"])
    rep = check_design(b, _cir(_part("R1")))
    assert _rules(rep) == {"ENV-LAYERS"}
    assert [r.rule for r in rep.results if r.waived] == ["ENV-VOLTAGE"]


def _pcb(tmp_path, fps, w=50, h=50):
    """*fps*: (ref, layer, [(pad, type, x, y, net)])"""
    body = "".join(
        f'(footprint "X" (layer "{layer}") (at 5 5) (property "Reference" "{ref}" (at 0 0)) '
        + "".join(f'(pad "{n}" {t} rect (at {x} {y}) (size 0.2 0.2)' + (f' (net "{net}")' if net else "") + ")"
                  for n, t, x, y, net in pads) + ")"
        for ref, layer, pads in fps)
    p = tmp_path / "b.kicad_pcb"
    p.write_text(f'(kicad_pcb (version 20241229) (gr_rect (start 0 0) (end {w} {h}) (layer "Edge.Cuts")) {body})')
    return p


def _layout_rules(tmp_path, fps, *, layers=2, parts=(), **size):
    cir = _cir(*(parts or [_part("R1")]))
    b = _board(layers=layers)
    rep = check_layout(check_design(b, cir), b, cir, _pcb(tmp_path, fps, **size))
    return _rules(rep), rep


def _row(pitch, n=4):
    return [(str(i), "smd", i * pitch, 0, f"N{i}") for i in range(n)]


@pytest.mark.parametrize("pitch,layers,broken", [(0.5, 2, False), (0.4, 2, True), (0.4, 4, False), (0.35, 4, True)])
def test_pin_pitch_limit_depends_on_layers(tmp_path, pitch, layers, broken):
    rules, rep = _layout_rules(tmp_path, [("U1", "F.Cu", _row(pitch))], layers=layers)
    assert ("ENV-PITCH" in rules) is broken
    assert rep.state == ("out_of_envelope" if broken else "pass")


def test_one_pad_with_two_names_is_not_a_fine_pitch(tmp_path):
    usb = [("A1", "smd", 0, 0, "GND"), ("B12", "smd", 0, 0, "GND"), ("A4", "smd", 0.8, 0, "VBUS")]
    assert "ENV-PITCH" not in _layout_rules(tmp_path, [("J1", "F.Cu", usb)])[0]


def test_chip_size_limit_is_for_resistors_capacitors_and_inductors(tmp_path):
    def two(d):
        return [("1", "smd", -d / 2, 0, "A"), ("2", "smd", d / 2, 0, "GND")]

    assert "ENV-CHIP-SIZE" not in _layout_rules(tmp_path, [("R1", "F.Cu", two(1.65))])[0]  # 0603
    assert "ENV-CHIP-SIZE" in _layout_rules(tmp_path, [("R1", "F.Cu", two(1.02))])[0]  # 0402
    diode = [_part("D1", "Device:D", "Diode_SMD:D_SOD-523")]
    assert "ENV-CHIP-SIZE" not in _layout_rules(tmp_path, [("D1", "F.Cu", two(1.02))], parts=diode)[0]


def test_density_counts_connected_pads_only(tmp_path):
    dense = [("U1", "F.Cu", _row(1.0, 41))]
    assert "ENV-DENSITY" in _layout_rules(tmp_path, dense, w=20, h=50)[0]
    unused = [("U1", "F.Cu", [(a, b, x, y, "unconnected-(U1-x)") for a, b, x, y, _n in _row(1.0, 41)])]
    assert "ENV-DENSITY" not in _layout_rules(tmp_path, unused, w=20, h=50)[0]


def test_size_either_way_round_and_back_side(tmp_path):
    env = copy.deepcopy(load_envelope())
    env["limits"].update(board_w_mm=160, board_h_mm=100)
    cir, b = _cir(_part("R1")), _board()
    for w, h, broken in ((100, 160, False), (120, 120, True)):
        rep = check_layout(check_design(b, cir, env), b, cir, _pcb(tmp_path, [], w=w, h=h), env)
        assert ("ENV-SIZE" in _rules(rep)) is broken
    assert "ENV-BACK-SIDE" in _layout_rules(tmp_path, [("U1", "B.Cu", _row(1.0))])[0]


def test_every_envelope_loads_and_none_is_narrower_than_the_last():
    e0, e1, e2 = (load_envelope(n)["limits"] for n in ("e0", "e1", "e2"))
    for key in ("parts", "netted_pads", "voltage_v", "current_a"):
        assert e0[key] <= e1[key] <= e2[key]


# --- through the compiler ---------------------------------------------------------------------


def _state(tmp_path, goal, volts):
    from openhac.compiler import compile_pipeline as cp

    board = _board(declared_supply_voltages_v={"A": volts})
    return cp, SimpleNamespace(board=board, cir=_cir(_part("R1")), compile_goal=goal, output_dir=tmp_path, project_name="b",
                               envelope=None, used_waivers=[], fab_audit={}, suppressed_errors=[])


def test_fabrication_refuses_and_still_writes_the_report(tmp_path):
    cp, st = _state(tmp_path, "fabrication", 230.0)
    with pytest.raises(OutOfEnvelopeError, match="230 V"):
        cp.phase_envelope_design(st)
    data = json.loads((tmp_path / "b.openhac-envelope.json").read_text())
    assert data["state"] == "out_of_envelope" and data["envelope"] == "E0"


def test_handoff_builds_it_but_records_the_same_result(tmp_path):
    cp, st = _state(tmp_path, "handoff", 230.0)
    cp.phase_envelope_design(st)
    assert json.loads((tmp_path / "b.openhac-envelope.json").read_text())["state"] == "out_of_envelope"


def test_refusal_is_not_retried(tmp_path):
    cp, st = _state(tmp_path, "fabrication", 230.0)
    calls = []

    def phase(state):
        calls.append(1)
        raise OutOfEnvelopeError("no")

    st.phase_ms = {}
    with pytest.raises(OutOfEnvelopeError):
        cp.run_compile_loop(st, generate_phases=(phase,), max_attempts=2)
    assert len(calls) == 1
