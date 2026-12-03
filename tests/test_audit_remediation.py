"""Numeric tests for audit-remediation workstreams (physics, thermal, HV, SI, SPICE)."""

from __future__ import annotations

from pathlib import Path

import pytest

from openhac.compiler.context_gen import i2c_pullup_ohms, validate_i2c_pullup_value
from openhac.compiler.design_report import generate_design_report
from openhac.compiler.impedance import solve_diff_pair_mm, solve_microstrip_width_mm
from openhac.compiler.ngspice_runner import (
    floating_nodes_in_netlist,
    tran_stats,
)
from openhac.compiler.spice_gen import extract_passive_spice_value
from openhac.compiler.thermal import check_thermal, estimate_tj
from openhac.core.base import OpenHaCError
from openhac.core.board import Board
from openhac.core.circuit import default_circuit, reset_default_circuit
from openhac.core.net import Net
from openhac.core.part import Part, Pin
from openhac.core.physics import ipc2221_width_mm, via_current_capacity_a, vias_required
from openhac.core.safety_tables import clearance_mm_ipc2221, creepage_mm_iec60664
from openhac.stdlib.power import ldo_dissipation_w


@pytest.mark.parametrize(
    "text,kind,expected",
    [
        ("1M", "R", "1meg"),
        ("10M", "R", "10meg"),
        ("4M7", "R", "4.7meg"),
        ("2.2MEG", "R", "2.2meg"),
        ("1m", "R", "1m"),
        ("1mH", "L", "1m"),
        ("100mR", "R", "100m"),
        ("1MΩ", "R", "1meg"),
    ],
)
def test_sps050_si_prefix(text, kind, expected):
    assert extract_passive_spice_value(text, kind=kind) == expected


def test_pwr020_internal_wider_than_external():
    ext = ipc2221_width_mm(5.0, layer="external")
    inn = ipc2221_width_mm(5.0, layer="internal")
    assert inn > ext
    assert ext >= 0.25


def test_pwr023_via_ampacity():
    cap = via_current_capacity_a(0.3, plating_um=25.0)
    assert cap > 0
    assert vias_required(6.0) >= 2


def test_thm001_ldo_overstress():
    reset_default_circuit()
    p = ldo_dissipation_w(12.0, 3.3, 1.0)
    assert p == pytest.approx(8.7, rel=1e-3)
    part = Part(
        "U1",
        "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        {
            "OpenHaC_Power_W": str(p),
            "OpenHaC_ThetaJA": "60",
            "OpenHaC_MaxTj": "125",
        },
        [Pin("1", "1", "passive"), Pin("2", "2", "passive"), Pin("3", "3", "passive")],
    )
    default_circuit.add_part(part)
    b = Board((40, 40))
    b.ambient_c = 25.0
    tj = estimate_tj(25.0, p, 60.0)
    assert tj > 125.0
    with pytest.raises(OpenHaCError, match="THM-001"):
        check_thermal(b, fabrication=True)


def test_hv001_tables_monotonic():
    assert clearance_mm_ipc2221(300) > clearance_mm_ipc2221(50)
    assert creepage_mm_iec60664(300, insulation="reinforced") > creepage_mm_iec60664(
        300, insulation="basic"
    )


def test_sig010_microstrip_and_diffpair():
    w = solve_microstrip_width_mm(50.0)
    assert 0.05 < w < 5.0
    d = solve_diff_pair_mm(90.0)
    assert d["width_mm"] > 0 and d["gap_mm"] > 0


def test_sps058_floating_node_precheck():
    cir = "*x\nR1 in mid 1k\nR2 mid out 1k\n.op\n.end\n"
    floats = floating_nodes_in_netlist(cir)
    assert "in" in floats or "out" in floats or "mid" in floats
    cir2 = "*x\nR1 in 0 1k\nV1 in 0 DC 1\n.op\n.end\n"
    assert floating_nodes_in_netlist(cir2) == []


def test_sps055_tran_stats():
    s = tran_stats([1.0, 1.1, 0.9, 1.05])
    assert s["max"] == 1.1
    assert s["ripple_pp"] == pytest.approx(0.2)


def test_ctx003_i2c_pullup():
    lim = i2c_pullup_ohms(mode="fast", bus_capacitance_pf=100.0, vdd=3.3)
    assert lim["rp_min"] < lim["rp_max"]
    assert validate_i2c_pullup_value(lim["recommended"], lim)


def test_doc001_design_report(tmp_path: Path):
    reset_default_circuit()
    n = Net("VCC")
    n.set_current(1.0)
    b = Board((30, 30))
    b.set_net_current(n, 1.0)
    b.waive("FAB-021", "test open nets")
    path = generate_design_report(b, output_path=tmp_path / "board.design-report.md")
    text = path.read_text(encoding="utf-8")
    assert "Power tree" in text
    assert "Waivers" in text
    assert "FAB-021" in text


def test_fab068_fiducials():
    b = Board((100, 80))
    intents = b.add_fiducials(count=3)
    assert len([i for i in intents if i.get("kind") == "global"]) == 3


def test_hv_board_always_carries_the_table_warning():
    """L4-STD-002: until the tables are rebuilt from the standards, HV output says so."""
    from openhac.compiler.hv_checks import HV_TABLE_WARNING, check_hv_declarations
    from openhac.core.board import Board

    b = Board(size_mm=(50, 50), strict=False, declared_supply_voltages_v={"HV": 230.0, "3V3": 3.3})
    check_hv_declarations(b)
    assert getattr(b, "_hv_table_warning", "") == HV_TABLE_WARNING
    low = Board(size_mm=(50, 50), strict=False, declared_supply_voltages_v={"5V": 5.0, "3V3": 3.3})
    check_hv_declarations(low)
    assert not getattr(low, "_hv_table_warning", "")
