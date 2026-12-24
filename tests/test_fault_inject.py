"""The seeded-defect harness (L4-MEA-005): operator registry, result classification, matrix summary."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from openhac.compiler import fault_inject as fi
from openhac.core.base import OpenHaCError
from openhac.core.physics import ipc2221_width_mm

_SPEC = importlib.util.spec_from_file_location("fault_matrix", Path(__file__).parents[1] / "scripts" / "fault_injection.py")
fm = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(fm)


def test_every_operator_has_one_implementation_in_its_tier():
    assert set(fi.OPERATORS) == set(fi.DESIGN_OPS) | set(fi.BOARD_OPS)
    assert not set(fi.DESIGN_OPS) & set(fi.BOARD_OPS)
    for name, op in fi.OPERATORS.items():
        assert op.tier == ("design" if name in fi.DESIGN_OPS else "board")
        assert op.fault and op.expect and op.what


def test_catcher_counts_only_openhac_errors_as_a_diagnosis():
    assert fi._catcher(OpenHaCError("ERC-001: x"))["openhac_error"] is True
    assert fi._catcher(KeyError("x"))["openhac_error"] is False
    grp = ExceptionGroup("erc", [OpenHaCError("a"), OpenHaCError("b")])
    c = fi._catcher(grp)
    assert c["openhac_error"] is True and "a" in c["message"] and "b" in c["message"]
    assert fi._catcher(ExceptionGroup("mixed", [OpenHaCError("a"), ValueError("b")]))["openhac_error"] is False


def test_amps_for_width_inverts_ipc2221():
    for amps in (0.5, 1.0, 3.0):
        assert fi._amps_for_width(ipc2221_width_mm(amps, min_width_mm=0.0)) == pytest.approx(amps, rel=1e-6)


def test_segment_distance():
    assert fi._segseg((0, 0), (10, 0), (0, 1), (10, 1)) == pytest.approx(1.0)
    assert fi._segseg((0, 0), (10, 0), (5, -1), (5, 1)) == pytest.approx(0.0)  # crossing
    assert fi._segseg((0, 0), (1, 0), (3, 0), (4, 0)) == pytest.approx(2.0)


def test_removing_a_voltage_the_net_name_states_is_not_a_fault():
    # "3V3" still reads 3.3 V once its declaration is gone, so there is nothing to catch.
    board = SimpleNamespace(declared_supply_voltages_v={"3V3": 3.3})
    cir = SimpleNamespace(nets={"3V3": object()}, components={})
    assert fi.op_undeclared_rail_voltage(board, cir) is None
    assert board.declared_supply_voltages_v == {"3V3": 3.3}


def _rec(board, op, status):
    return {"board": board, "op": op, "status": status}


def test_summary_rate_counts_only_applicable_faults():
    results = [_rec("a", "copper_short", "caught"), _rec("b", "copper_short", "missed"),
               _rec("a", "delete_track", "n/a"), _rec("b", "delete_track", "crashed"),
               _rec("a", "short_signals", "harness_error"), _rec("b", "short_signals", "incidental")]
    s = fm.summarise(results)
    assert (s["applicable"], s["caught"], s["missed"], s["crashed"], s["incidental"]) == (4, 1, 1, 1, 1)
    assert s["rate"] == pytest.approx(1 / 4, abs=1e-3)
    assert s["by_fault"]["short"] == {"applicable": 3, "caught": 1}
    md = fm.markdown(results, ["a", "b"], ["copper_short", "delete_track"], s)
    assert "| copper_short | board | short | caught | **MISSED** |" in md
    assert "Detection rate: 1/4" in md


def test_summary_with_nothing_applicable():
    s = fm.summarise([_rec("a", "copper_short", "n/a")])
    assert s["applicable"] == 0 and s["rate"] is None
