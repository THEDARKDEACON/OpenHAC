"""L4-VER-002: the delivered copper re-checked against rules derived from the design and the fab."""

from __future__ import annotations

import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from types import SimpleNamespace

import pytest

from openhac.compiler.independent_rules import build_rules, check_independent_rules, describe, fab_minimums
from openhac.core.physics import ipc2221_width_mm
from openhac.core.safety_tables import spacing_mm_for_voltage


def _board(**kw):
    return SimpleNamespace(_high_current_nets=kw.get("amps", {}), declared_supply_voltages_v=kw.get("volts", {}),
                           modules=[], fab_profile=kw.get("fab"))


def test_fab_minimums_default_to_the_most_permissive_bundled_profile():
    fab = fab_minimums(_board(), 2)
    assert fab["profile"] and "no fab profile declared" in fab["why"]
    assert 0.05 < fab["clearance_mm"] <= 0.2 and 0.05 < fab["track_mm"] <= 0.2


def test_rules_follow_currents_and_voltages_not_the_layout():
    fab = {"profile": "t", "why": "t", "clearance_mm": 0.127, "track_mm": 0.127, "hole_mm": 0.3,
           "annular_mm": 0.13, "edge_mm": 0.2}
    layers = ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    cu = {"F.Cu": 0.035, "In1.Cu": 0.0175, "In2.Cu": 0.0175, "B.Cu": 0.035}
    dru, summary = build_rules(_board(amps={"VBUS": 3.0, "LOW": 0.05}, volts={"VHV": 120.0, "3V3": 3.3}),
                               layers=layers, cu_mm=cu, fab=fab)
    assert '(rule "fab_minimum"' in dru
    # 3 A needs more than the fab minimum, on every layer, thicker on the half-ounce inner layers.
    w = summary["width"]["VBUS"]
    assert w["F.Cu"]["min_mm"] == pytest.approx(ipc2221_width_mm(3.0, temp_rise_c=10.0, min_width_mm=0.0), rel=1e-3)
    assert w["In1.Cu"]["min_mm"] > w["F.Cu"]["min_mm"]
    assert "LOW" not in summary["width"]  # a 50 mA net is held to the fab minimum only
    assert summary["spacing"]["VHV"]["outer"]["min_mm"] == pytest.approx(spacing_mm_for_voltage(120.0))
    assert "3V3" not in summary["spacing"]  # 0.1 mm external is below the fab minimum
    # KiCad applies the last matching rule, so the widest spacing must come last.
    assert dru.index("spacing_VHV_outer") > dru.index("fab_minimum")


_MAKE_BOARD = textwrap.dedent("""
    import sys, pcbnew
    b = pcbnew.BOARD()
    b.SetCopperLayerCount(2)
    mm = pcbnew.FromMM
    for (x0, y0, x1, y1) in ((0, 0, 20, 0), (20, 0, 20, 10), (20, 10, 0, 10), (0, 10, 0, 0)):
        s = pcbnew.PCB_SHAPE(b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetStart(pcbnew.VECTOR2I(mm(x0), mm(y0)))
        s.SetEnd(pcbnew.VECTOR2I(mm(x1), mm(y1)))
        b.Add(s)
    for name, y in (("PWR", 3.0), ("OTHER", 3.6)):
        net = pcbnew.NETINFO_ITEM(b, name)
        b.Add(net)
        t = pcbnew.PCB_TRACK(b)
        t.SetStart(pcbnew.VECTOR2I(mm(2), mm(y)))
        t.SetEnd(pcbnew.VECTOR2I(mm(18), mm(y)))
        t.SetWidth(mm(0.25))
        t.SetLayer(pcbnew.F_Cu)
        t.SetNet(net)
        b.Add(t)
    pcbnew.SaveBoard(sys.argv[1], b)
""")


@pytest.fixture(scope="module")
def two_tracks(tmp_path_factory) -> Path:
    """A 2-layer board: tracks PWR and OTHER, 0.25 mm wide, 0.35 mm apart."""
    if not shutil.which("kicad-cli"):
        pytest.skip("kicad-cli not installed")
    pcb = tmp_path_factory.mktemp("indep") / "t.kicad_pcb"
    r = subprocess.run([sys.executable, "-c", _MAKE_BOARD, str(pcb)], capture_output=True, text=True)
    if r.returncode != 0 or not pcb.is_file():
        pytest.skip(f"pcbnew bindings unavailable: {r.stderr[-200:]}")
    return pcb


def test_clean_board_passes(two_tracks):
    rep = check_independent_rules(two_tracks, _board())
    assert rep["checked"] and rep["violations"] == []


def test_current_the_copper_was_not_sized_for_is_caught(two_tracks, tmp_path):
    rep = check_independent_rules(two_tracks, _board(amps={"PWR": 2.0}), tmp_path / "r.json")
    assert rep["by_type"].get("track_width", 0) >= 1
    assert "L4-VER-002" in describe(rep) and (tmp_path / "r.json").is_file()


def test_voltage_the_spacing_was_not_drawn_for_is_caught(two_tracks):
    rep = check_independent_rules(two_tracks, _board(volts={"PWR": 120.0}))
    assert rep["by_type"].get("clearance", 0) >= 1
