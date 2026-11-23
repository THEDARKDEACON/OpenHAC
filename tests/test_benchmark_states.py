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
