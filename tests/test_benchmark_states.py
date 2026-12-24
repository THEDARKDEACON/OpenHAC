"""L4-MEA-007 / L4-VER-008: results are states; a phase that did not finish is never a pass."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location("bench", Path(__file__).parents[1] / "scripts" / "benchmark.py")
bench = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(bench)  # type: ignore[union-attr]


def test_crash_after_placement_is_not_run_not_zero_errors(tmp_path):
    """The UNO once reported drc_errors=0 from a compile that crashed in routing."""
    res = {"drc_errors": 0, "unconnected": 140, "vias": 0}
    assert bench._not_run(res, "routing", ("unconnected", "drc_errors", "vias"), bench._phases_done(tmp_path, "b"))
    assert res["routing_state"] == "not_run" and res["drc_errors"] is None and "phase_autoroute" in res["routing_reason"]


def test_completed_phases_come_from_the_manifest(tmp_path):
    (tmp_path / "b.openhac-manifest.json").write_text(json.dumps(
        {"compile_pipeline_phase_ms": {"phase_layout": 1, "phase_autoroute": 2, "phase_kicad_pcb_drc": 3}}))
    res = {"drc_errors": 0}
    assert not bench._not_run(res, "routing", ("drc_errors",), bench._phases_done(tmp_path, "b"))
    assert res["drc_errors"] == 0


def test_state_regressions():
    base = {"routing_state": "pass", "spice_state": "incomplete", "drc_errors": 0}
    assert bench._regressions({"routing_state": "pass", "spice_state": "pass", "drc_errors": 0}, base) == []
    msgs = bench._regressions({"routing_state": "not_run", "spice_state": "incomplete", "drc_errors": None}, base)
    assert any("routing_state not_run < pass" in m for m in msgs)
    assert any("drc_errors None" in m for m in msgs)  # an unmeasured count is a regression


def _scope(*rules, state="out_of_envelope"):
    return {"state": state, "limits": [{"rule": r, "ok": False, "waived": False} for r in rules]
            + [{"rule": "ENV-PARTS", "ok": True, "waived": False}]}


def test_out_of_range_board_must_be_refused_for_the_expected_limits():
    assert bench._refusal(["ENV-PITCH"], 1, _scope("ENV-PITCH"))["refusal_ok"]
    assert not bench._refusal(["ENV-PITCH"], 0, _scope("ENV-PITCH"))["refusal_ok"]  # built it anyway
    assert not bench._refusal(["ENV-PITCH"], 1, _scope("ENV-SIZE"))["refusal_ok"]  # refused for something else
    assert not bench._refusal(["ENV-PITCH"], 1, _scope("ENV-PITCH", "ENV-SIZE"))["refusal_ok"]
    crashed = bench._refusal(["ENV-PITCH"], 1, {})  # failed for another reason: no scope report
    assert not crashed["refusal_ok"] and "not_run" in crashed["refusal_reason"]


def test_losing_a_refusal_or_the_fabrication_goal_is_a_regression():
    assert bench._regressions({"refusal_ok": False}, {"refusal_ok": True})
    assert bench._regressions({"goal": "handoff"}, {"goal": "fabrication"})
    assert not bench._regressions({"goal": "fabrication", "refusal_ok": True}, {"goal": "fabrication", "refusal_ok": True})
