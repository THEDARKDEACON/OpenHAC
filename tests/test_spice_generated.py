"""L4-ANA-001: SPICE models generated from datasheet parameters, and the checks around them.

Covers ``openhac.compiler.spice_generated`` (model builders, provenance, refusals, supply-range
checks), the ``*@dc`` / ``RHIZ_`` handling in ``floating_nodes_in_netlist``, the SPS-062
non-convergence detector, and (with ngspice installed) that the generated decks actually solve
to the datasheet numbers.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from openhac.compiler.ngspice_runner import (
    floating_nodes_in_netlist,
    op_did_not_converge,
    parse_ngspice_op_voltages,
    run_ngspice_headless,
)
from openhac.compiler.spice_generated import (
    DC_DIRECTIVE,
    HIZ_PREFIX,
    NotGenerated,
    datasheet_record,
    generate_model,
    range_violations,
    try_generate,
)

needs_ngspice = pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")


def fake_part(mpn: str, pins: list[tuple[str, str]]):
    return SimpleNamespace(
        fields={"MPN": mpn},
        pins=[SimpleNamespace(num=n, name=nm) for n, nm in pins],
    )


SOT223_LDO = [("1", "GND"), ("2", "VO"), ("3", "VI"), ("4", "VO")]
SOT23_5_LDO_EN = [("1", "VIN"), ("2", "GND"), ("3", "ON/OFF"), ("4", "BYPASS"), ("5", "VOUT")]
SOIC8_DUAL_OPAMP = [("1", "OUT1"), ("2", "IN1-"), ("3", "IN1+"), ("4", "GND"),
                    ("5", "IN2+"), ("6", "IN2-"), ("7", "OUT2"), ("8", "VCC")]
SOT23_FET = [("1", "G"), ("2", "S"), ("3", "D")]
TJA1051_PINS = [("1", "TXD"), ("2", "GND"), ("3", "VCC"), ("4", "RXD"),
                ("5", "VIO"), ("6", "CANL"), ("7", "CANH"), ("8", "S")]
STM32_SUBSET = [("1", "VBAT"), ("7", "NRST"), ("23", "VSS"), ("24", "VDD"),
                ("10", "PA0"), ("35", "VSS_1"), ("36", "VDD_1")]


# --------------------------------------------------------------------------------------
# Datasheet records
# --------------------------------------------------------------------------------------


def test_record_lookup_ignores_case_and_punctuation():
    assert datasheet_record("tja1051t/3,118")["mpn"] == "TJA1051T/3,118"
    assert datasheet_record("TJA1051T3")["mpn"] == "TJA1051T/3,118"
    assert datasheet_record("lmv358")["mpn"] == "LMV358IDR"
    assert datasheet_record("NOT-A-REAL-PART") is None
    assert datasheet_record("") is None


def test_every_record_cites_its_source():
    from openhac.compiler.spice_generated import _records

    recs = _records()
    assert recs, "datasheet_params.json did not load"
    for rec in recs:
        src = rec.get("source") or {}
        assert src.get("doc") and src.get("rev"), rec["mpn"]
        for name, p in (rec.get("params") or {}).items():
            assert p.get("where"), f"{rec['mpn']}.{name} has no page/table reference"


# --------------------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------------------


def test_fixed_ldo_model_drives_its_output_and_cites_the_datasheet():
    m = generate_model(fake_part("NCP1117LPST33T3G", SOT223_LDO))
    assert m.subckt == "OH_NCP1117LPST33T3G"
    assert m.family == "regulator_linear"
    assert ".subckt OH_NCP1117LPST33T3G P1 P2 P3 P4" in m.text
    assert "min(3.3, V(P3,P1)" in m.text  # vout clamp, VIN-GND headroom
    assert "onsemi NCP1117LP/D" in m.text and "p.3" in m.text
    assert m.drives == ["2"]
    assert sorted(m.dc_groups[0]) == ["1", "2", "3"]
    assert m.hiz == ["4"]  # second VO tab pin is not modelled
    assert any("current limit" in a for a in m.assumptions)


def test_ldo_enable_pin_uses_datasheet_thresholds():
    m = generate_model(fake_part("LP2985-33DBVR", SOT23_5_LDO_EN))
    assert "tanh((V(P3,P2)-" in m.text
    assert "REN P3 P2" in m.text  # ON/OFF input current at 5 V gives a resistance
    assert "3" in m.dc_groups[0]
    assert "4" in m.hiz  # BYPASS has no DC model
    assert any("enable switches at" in a for a in m.assumptions)


def test_ldo_without_output_pin_is_refused_with_reason():
    model, why = try_generate(fake_part("NCP1117LPST33T3G", [("1", "GND"), ("3", "VI")]))
    assert model is None
    assert "VOUT" in why


def test_dual_opamp_gets_both_channels_and_hiz_inputs():
    m = generate_model(fake_part("LMV358IDR", SOIC8_DUAL_OPAMP))
    assert "BO1 no1" in m.text and "BO2 no2" in m.text
    assert "RO1 no1 P1" in m.text and "RO2 no2 P7" in m.text
    assert sorted(m.hiz) == ["2", "3", "5", "6"]
    assert sorted(m.dc_groups[0]) == ["1", "4", "7", "8"]
    assert any("offset" in a for a in m.assumptions)


def test_opamp_without_complete_channel_is_refused():
    with pytest.raises(NotGenerated, match="op-amp channel"):
        generate_model(fake_part("LMV358IDR", [("4", "GND"), ("8", "VCC"), ("1", "OUT1")]))


def test_p_channel_mosfet_level1_from_vth_and_rds_on():
    m = generate_model(fake_part("FDN340P", SOT23_FET))
    assert "M1 P3 P1 P2 P2 MOD_PMOS" in m.text
    vto = float(re.search(r"VTO=(-?[\d.e+-]+)", m.text).group(1))
    assert vto < 0
    assert "DBODY P3 P2" in m.text  # P-channel body diode: anode drain, cathode source
    assert sorted(m.dc_groups[0]) == ["2", "3"]
    assert m.hiz == ["1"]


def test_can_transceiver_recessive_bias_and_ranges():
    m = generate_model(fake_part("TJA1051T/3,118", TJA1051_PINS))
    assert "EBIAS nbias P2" in m.text
    assert "RIH P7 nbias" in m.text and "RIL P6 nbias" in m.text
    assert any("recessive" in a for a in m.assumptions)
    labels = {r[4] for r in m.ranges}
    assert labels == {"VCC supply", "VIO supply"}
    assert m.hiz == []


def test_mcu_is_a_supply_load_with_reset_pullup_and_hiz_io():
    m = generate_model(fake_part("STM32F103C8T6", STM32_SUBSET))
    assert "BICC P24 P23" in m.text
    assert "RRST P7 P24" in m.text
    assert sorted(m.dc_groups[0], key=int) == ["7", "23", "24"]
    assert set(m.hiz) == {"1", "10", "35", "36"}


def test_unknown_part_and_part_without_pins_are_refused():
    assert try_generate(fake_part("XYZ123", SOT23_FET)) == (
        None, "no datasheet parameters on record for MPN XYZ123")
    model, why = try_generate(fake_part("FDN340P", []))
    assert model is None and "no pins" in why


def test_generation_is_deterministic():
    a = generate_model(fake_part("LMV358IDR", SOIC8_DUAL_OPAMP)).text
    b = generate_model(fake_part("LMV358IDR", list(reversed(SOIC8_DUAL_OPAMP)))).text
    assert a == b


def test_range_violation_reports_input_over_absolute_maximum():
    m = generate_model(fake_part("NCP1117LPST33T3G", SOT223_LDO))
    pin_node = {"1": "0", "2": "V3V3", "3": "VIN"}
    assert range_violations(m, pin_node, {"VIN": 12.0}) == []
    (msg,) = range_violations(m, pin_node, {"VIN": 24.0})
    assert "input voltage is 24 V" in msg and "18" in msg


def test_range_violation_skips_undeclared_nodes():
    m = generate_model(fake_part("TJA1051T/3,118", TJA1051_PINS))
    assert range_violations(m, {"3": "V5", "2": "0"}, {}) == []


# --------------------------------------------------------------------------------------
# Floating-node analysis and convergence detection
# --------------------------------------------------------------------------------------


def test_dc_directive_limits_subckt_connectivity():
    deck = "\n".join([
        ".subckt M a b c", "R1 a b 1k", ".ends M",
        "V1 vin 0 DC 5",
        "X1 vin out sense M",
        f"{DC_DIRECTIVE} X1 vin out",
        ".op", ".end",
    ])
    floating = floating_nodes_in_netlist(deck)
    assert "sense" in floating  # listed on the instance but outside every DC group
    assert "out" not in floating and "vin" not in floating
    assert "a" not in floating  # subckt body nodes are not top-level nodes


def test_subckt_without_directive_joins_all_terminals():
    deck = "V1 vin 0 DC 5\nX1 vin out sense M\n.op\n.end\n"
    assert floating_nodes_in_netlist(deck) == []


def test_ignore_prefixes_exposes_nodes_held_only_by_hiz_ties():
    deck = "\n".join([
        "V1 vin 0 DC 5",
        "R1 vin io 10k",
        "XU1 vin 0 pa0 io MCU",
        f"{DC_DIRECTIVE} XU1 vin 0",
        f"{HIZ_PREFIX}U1_5 pa0 0 1G",
        f"{HIZ_PREFIX}U1_6 io 0 1G",
        ".op", ".end",
    ])
    assert floating_nodes_in_netlist(deck) == []
    assert floating_nodes_in_netlist(deck, ignore_prefixes=(HIZ_PREFIX,)) == ["pa0"]


@pytest.mark.parametrize("log,expected", [
    ("Warning: source stepping failed\n", "source stepping failed"),
    ("doAnalyses: iteration limit reached\nrun simulation(s) aborted", "simulation(s) aborted"),
    ("Note: gmin stepping failed\nNote: Transient op finished successfully\n", None),
    ("", None),
])
def test_op_did_not_converge(log, expected):
    assert op_did_not_converge(log) == expected


# --------------------------------------------------------------------------------------
# The generated models solve to the datasheet numbers (ngspice)
# --------------------------------------------------------------------------------------


def _solve(tmp_path: Path, lines: list[str]) -> tuple[dict[str, float], str]:
    cir = tmp_path / "deck.cir"
    cir.write_text("\n".join(["* generated-model check", *lines, ".op",
                              ".control", "op", "print all", ".endc", ".end", ""]), encoding="utf-8")
    log = Path(run_ngspice_headless(cir, log_path=tmp_path / "ng.log", timeout_s=30)).read_text(
        encoding="utf-8", errors="replace")
    assert op_did_not_converge(log) is None, log[-2000:]
    return {k.lower(): v for k, v in parse_ngspice_op_voltages(log).items()}, log


@needs_ngspice
@pytest.mark.parametrize("vin,expected", [(5.0, 3.3), (4.0, 2.7)])
def test_ldo_regulates_and_drops_out(tmp_path, vin, expected):
    """3.3 V out with headroom; VIN - dropout (1.3 V at 1 A on record) below it."""
    m = generate_model(fake_part("NCP1117LPST33T3G", SOT223_LDO))
    v, _ = _solve(tmp_path, [m.text, f"VIN vin 0 DC {vin}", "XU1 0 vout vin vout OH_NCP1117LPST33T3G",
                             "RLOAD vout 0 33"])
    assert v["vout"] == pytest.approx(expected, abs=0.02)


@needs_ngspice
def test_opamp_follower_tracks_input_and_clamps_at_swing(tmp_path):
    m = generate_model(fake_part("LMV358IDR", SOIC8_DUAL_OPAMP))
    v, _ = _solve(tmp_path, [m.text, "VCC vcc 0 DC 5", "VA ina 0 DC 2", "VB inb 0 DC 6",
                             # pins: OUT1 IN1- IN1+ GND IN2+ IN2- OUT2 VCC
                             "XU1 outa outa ina 0 inb outb outb vcc OH_LMV358IDR",
                             "RLA outa 0 10k", "RLB outb 0 10k"])
    assert v["outa"] == pytest.approx(2.0, abs=0.01)
    assert 4.0 < v["outb"] < 5.0  # clamped below VCC by the stated output swing


@needs_ngspice
def test_pmos_load_switch_on_and_off(tmp_path):
    m = generate_model(fake_part("FDN340P", SOT23_FET))
    on, _ = _solve(tmp_path, [m.text, "VS src 0 DC 5", "VG g 0 DC 0",
                              "XQ1 g src drn OH_FDN340P", "RL drn 0 100"])
    assert on["drn"] == pytest.approx(5.0, abs=0.1)
    (tmp_path / "off").mkdir()
    off, _ = _solve(tmp_path / "off", [m.text, "VS src 0 DC 5", "VG g 0 DC 5",
                                       "XQ1 g src drn OH_FDN340P", "RL drn 0 100"])
    assert abs(off["drn"]) < 0.01


@needs_ngspice
def test_can_bus_recessive_level_is_half_vcc(tmp_path):
    m = generate_model(fake_part("TJA1051T/3,118", TJA1051_PINS))
    v, _ = _solve(tmp_path, [m.text, "VCC vcc 0 DC 5", "VIO vio 0 DC 3.3",
                             # pins: TXD GND VCC RXD VIO CANL CANH S
                             "XU1 txd 0 vcc rxd vio canl canh s OH_TJA1051T_3_118",
                             "RTERM canh canl 120", "RS s 0 10k", "RTX txd vio 10k"])
    assert v["canh"] == pytest.approx(v["canl"], abs=1e-3)
    assert v["canh"] == pytest.approx(2.5, abs=0.3)
    assert v["rxd"] == pytest.approx(3.3, abs=0.1)


# --------------------------------------------------------------------------------------
# generate_spice wiring
# --------------------------------------------------------------------------------------


def _ldo_board(vin_volts: float):
    import skidl
    from skidl import Net, Part, Pin

    import openhac.core  # noqa: F401

    vin, v33, gnd = Net("VIN"), Net("3V3"), Net("GND")
    u = Part(tool=skidl.SKIDL, name="LDO", ref_prefix="U",
             pins=[Pin(num=n, name=nm) for n, nm in SOT223_LDO])
    u.fields["MPN"] = "NCP1117LPST33T3G"
    u["GND"] += gnd
    u[2] += v33
    u[4] += v33
    u["VI"] += vin
    r = Part("Device", "R", value="330", ref="R1")
    r[1] += v33
    r[2] += gnd
    return {"VIN": vin_volts, "3V3": 3.3}


def test_generate_spice_uses_generated_model_instead_of_rail_source(tmp_path, monkeypatch):
    from openhac.compiler.spice_gen import generate_spice

    monkeypatch.setenv("OPENHAC_LEGACY_SKIDL", "1")
    rails = _ldo_board(5.0)
    out = tmp_path / "ldo.cir"
    generate_spice(str(out), analysis_lines=[".op"], rails=rails)
    text = out.read_text(encoding="utf-8")
    assert ".subckt OH_NCP1117LPST33T3G" in text
    inst = [ln for ln in text.splitlines() if ln.endswith(" OH_NCP1117LPST33T3G") and ln.startswith("X")]
    assert len(inst) == 1
    assert any(ln.startswith(f"{DC_DIRECTIVE} {inst[0].split()[0]} ") for ln in text.splitlines())
    assert "produced by U" in text  # 3V3 is set by the regulator, not an ideal source
    assert not re.search(r"(?m)^V\S*3V3\S* ", text)
    assert "datasheet-range" not in text
    assert floating_nodes_in_netlist(text) == []


def test_generate_spice_flags_rail_outside_datasheet_range(tmp_path, monkeypatch):
    from openhac.compiler.spice_gen import generate_spice

    monkeypatch.setenv("OPENHAC_LEGACY_SKIDL", "1")
    out = tmp_path / "ldo.cir"
    generate_spice(str(out), analysis_lines=[".op"], rails=_ldo_board(24.0))
    text = out.read_text(encoding="utf-8")
    assert re.search(r"(?m)^\* datasheet-range U\S*: NCP1117LPST33T3G input voltage is 24 V", text)


@needs_ngspice
def test_generated_deck_solves_to_regulated_rail(tmp_path, monkeypatch):
    from openhac.compiler.spice_gen import generate_spice

    monkeypatch.setenv("OPENHAC_LEGACY_SKIDL", "1")
    out = tmp_path / "ldo.cir"
    generate_spice(str(out), analysis_lines=[".op"], rails=_ldo_board(5.0))
    log = Path(run_ngspice_headless(out, log_path=tmp_path / "ng.log", timeout_s=30)).read_text(
        encoding="utf-8", errors="replace")
    assert op_did_not_converge(log) is None
    volts = {k.lower(): v for k, v in parse_ngspice_op_voltages(log).items()}
    v33 = next(v for k, v in volts.items() if "3v3" in k)
    assert v33 == pytest.approx(3.3, abs=0.02)


# --------------------------------------------------------------------------------------
# Records added for the benchmark corpus; supply-range enforcement
# --------------------------------------------------------------------------------------


def test_ams1117_record_generates_a_fixed_regulator():
    m = generate_model(fake_part("AMS1117-3.3", [("1", "GND"), ("2", "VO"), ("3", "VI")]))
    assert m.subckt == "OH_AMS1117_3_3" and m.drives == ["2"]
    assert "Advanced Monolithic Systems" in m.text
    assert any("clones" in a for a in m.assumptions)  # variant note carried into the model


@needs_ngspice
@pytest.mark.parametrize("vin,expected", [(5.0, 3.3), (4.0, 2.9)])
def test_ams1117_regulates_and_drops_out(tmp_path, vin, expected):
    """3.3 V with headroom; below it, VIN - 1.1 V (typical dropout at 0.8 A, the only row on record)."""
    m = generate_model(fake_part("AMS1117-3.3", [("1", "GND"), ("2", "VO"), ("3", "VI")]))
    v, _ = _solve(tmp_path, [m.text, f"VIN vin 0 DC {vin}", "XU1 0 vout vin OH_AMS1117_3_3", "RLOAD vout 0 100"])
    assert v["vout"] == pytest.approx(expected, abs=0.02)


EEPROM_PINS = [("1", "A0"), ("2", "A1"), ("3", "A2"), ("4", "GND"),
               ("5", "SDA"), ("6", "SCL"), ("7", "WP"), ("8", "VCC")]


def test_max_only_supply_current_is_used_as_worst_case_and_said_so():
    m = generate_model(fake_part("24LC256-I/SN", EEPROM_PINS))
    assert "BICC P8 P4 I = 1e-06" in m.text
    assert any("no typical value" in a and "maximum" in a for a in m.assumptions)
    assert "(max)" in m.text  # provenance line names the column used


def test_digital_part_supply_range_is_checked():
    m = generate_model(fake_part("24LC256-I/SN", EEPROM_PINS))
    pin_node = {"8": "V3V3", "4": "0"}
    assert range_violations(m, pin_node, {"V3V3": 3.3}) == []
    (msg,) = range_violations(m, pin_node, {"V3V3": 1.8})
    assert "supply is 1.8 V" in msg and "2.5 to 5.5" in msg


def test_opamp_supply_range_is_checked():
    m = generate_model(fake_part("LMV358IDR", SOIC8_DUAL_OPAMP))
    assert range_violations(m, {"8": "V12", "4": "0"}, {"V12": 12.0})


def test_signoff_refuses_a_rail_outside_the_datasheet_range(tmp_path, monkeypatch):
    from openhac.compiler.spice_gen import generate_spice
    from openhac.core.base import OpenHaCError

    monkeypatch.setenv("OPENHAC_LEGACY_SKIDL", "1")
    rails = _ldo_board(24.0)
    with pytest.raises(OpenHaCError, match="SPS-063"):
        generate_spice(str(tmp_path / "s.cir"), signoff=True, allow_behavioral=True, rails=rails)


def test_benchmark_fails_spice_on_datasheet_range_breach(tmp_path, monkeypatch):
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "bench_mod", Path(__file__).resolve().parents[1] / "scripts" / "benchmark.py")
    bench = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bench)
    deck = "\n".join(["V1 vin 0 DC 24", "R1 vin 0 1k",
                      "* datasheet-range U1: X input voltage is 24 V, outside the datasheet range - to 15 V",
                      ".op", ".end", ""])

    def fake_run(cmd, **kw):
        (tmp_path / "b.cir").write_text(deck)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(bench.subprocess, "run", fake_run)
    res = bench._run_spice({"name": "b", "script": "x.py"}, tmp_path, {}, timeout=5)
    assert res["spice_state"] == "fail"
    assert "outside the datasheet range" in res["spice_reason"]
