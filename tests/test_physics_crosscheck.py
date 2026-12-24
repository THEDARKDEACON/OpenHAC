"""The physics models against independent closed-form references (``scripts/physics_crosscheck.py``,
quick sweep). Bands are the measured ones with a little headroom; a regression past them is a bug."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("physics_crosscheck",
                                               Path(__file__).parents[1] / "scripts" / "physics_crosscheck.py")
pc = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(pc)


@pytest.fixture(scope="module")
def rep():
    return pc.run(quick=True, only=["microstrip", "stripline", "current", "resistance", "clearance"])


def test_impedance_models_match_pozar_and_cohn(rep):
    assert rep["microstrip"]["compile_hj_vs_pozar"]["max_abs_pct"] < 1.5
    assert rep["microstrip"]["field2d_vs_pozar"]["max_abs_pct"] < 3.0
    assert rep["stripline"]["compile_wheeler_vs_cohn"]["max_abs_pct"] < 1.0
    assert rep["stripline"]["field2d_vs_cohn"]["max_abs_pct"] < 2.5


def test_track_width_is_ipc2221_and_resistance_matches_rho_l_over_a(rep):
    assert rep["current"]["compile_width_vs_ipc2221"]["max_abs_pct"] < 1e-6
    assert rep["resistance"]["track_mesh_vs_analytic"]["max_abs_pct"] < 0.5
    assert rep["resistance"]["zone_mesh_vs_analytic"]["max_abs_pct"] < 3.0


def test_clearance_is_never_below_ipc2221b(rep):
    assert rep["clearance"]["most_unsafe_external_pct"] == 0.0
    assert rep["clearance"]["most_unsafe_internal_pct"] == 0.0


def test_reference_formulas_themselves():
    # The design-chart value: 50 ohm microstrip on er 4.3 is w/h ~ 1.9.
    assert pc.pozar_microstrip(1.9, 1.0, 4.3) == pytest.approx(50.0, abs=1.5)
    # Cohn: stripline impedance falls as the strip widens.
    assert pc.cohn_stripline(0.5, 1.0, 1.0) > pc.cohn_stripline(1.0, 1.0, 1.0) > pc.cohn_stripline(2.0, 1.0, 1.0)
    assert pc.ipc2221b_clearance(40, "B2") == pytest.approx(0.6)
