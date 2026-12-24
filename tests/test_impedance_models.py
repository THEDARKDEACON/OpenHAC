"""SIG-010 impedance models checked against closed-form references and limiting cases.

The previous CPW solver returned the same geometry for 50 Ω and 75 Ω (pinned to its
search bound) while reporting the target as achieved; these tests pin the physics.
"""

from __future__ import annotations

import math

import pytest

from openhac.compiler.impedance import (
    ImpedanceTargetError,
    _k_ratio,
    cpw_z0,
    diff_microstrip_zdiff,
    gcpw_z0,
    microstrip_z0,
    solve_cpw_mm,
    solve_diff_pair_mm,
    solve_gcpw_mm,
    solve_microstrip_width_mm,
    solve_stripline_width_mm,
    stripline_z0,
)
from openhac.rf.geometry import Substrate

FR4_THIN = Substrate(er=4.4, h_mm=0.2, t_mm=0.035)


def test_microstrip_textbook_widths():
    # 50 Ω on 1.6 mm FR-4 is ~3.0 mm; on 0.2 mm prepreg ~0.37 mm.
    assert solve_microstrip_width_mm(50, Substrate(4.4, 1.6, 0.035)) == pytest.approx(3.04, abs=0.05)
    assert solve_microstrip_width_mm(50, FR4_THIN) == pytest.approx(0.367, abs=0.01)


@pytest.mark.parametrize("w", [0.1, 0.2, 0.4])
def test_stripline_matches_cohn_exact_at_zero_thickness(w):
    sub = Substrate(4.4, 0.2, 0.0)
    b = 0.4
    k = 1.0 / math.cosh(math.pi * w / (2 * b))
    cohn = 30 * math.pi / math.sqrt(4.4) * _k_ratio(k)
    assert stripline_z0(w, sub) == pytest.approx(cohn, rel=0.005)


def test_air_cpw_closed_form():
    # k = 0.5 in air: Z0 = 30π · K(k')/K(k) = 120.57 Ω, independent of a thick substrate.
    assert cpw_z0(1.0, 0.5, Substrate(1.0, 1e4, 0.0)) == pytest.approx(120.57, abs=0.05)


def test_gcpw_limits():
    # Ground plane far away -> plain CPW; very wide strip -> microstrip-like.
    assert gcpw_z0(1.0, 0.5, Substrate(1.0, 1e4, 0.0)) == pytest.approx(120.57, abs=0.05)
    assert gcpw_z0(10.0, 0.15, FR4_THIN) == pytest.approx(microstrip_z0(10.0, Substrate(4.4, 0.2, 0.0)), rel=0.03)


@pytest.mark.parametrize("solver", [solve_cpw_mm, solve_gcpw_mm])
def test_coplanar_solvers_hit_distinct_targets(solver):
    d50, d75 = solver(50, FR4_THIN), solver(75, FR4_THIN)
    assert d50["z0_ohm"] == pytest.approx(50, abs=0.05)
    assert d75["z0_ohm"] == pytest.approx(75, abs=0.05)
    assert d50["width_mm"] > d75["width_mm"]


def test_unreachable_target_raises_instead_of_returning_bound():
    with pytest.raises(ImpedanceTargetError, match="outside the reachable range"):
        solve_cpw_mm(50, FR4_THIN, width_mm=0.16)


def test_reported_impedance_is_achieved_not_echoed():
    d = solve_diff_pair_mm(90, FR4_THIN)
    assert d["zdiff_ohm"] == pytest.approx(diff_microstrip_zdiff(d["width_mm"], d["gap_mm"], FR4_THIN))
    assert d["zdiff_ohm"] == pytest.approx(90, abs=0.05)
    assert "field solve" in d["model"]
    assert d["in_validated_range"] is (d["width_mm"] >= FR4_THIN.h_mm and d["gap_mm"] >= FR4_THIN.h_mm)
    assert stripline_z0(solve_stripline_width_mm(50, FR4_THIN), FR4_THIN) == pytest.approx(50, abs=0.05)
