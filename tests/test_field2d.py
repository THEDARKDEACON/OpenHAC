"""2D field solver against exact results: Cohn's stripline and coupled-stripline formulas,
Hammerstad-Jensen microstrip (thin conductors, where it is ~1 %), and TEM identities."""

from __future__ import annotations

import math

import pytest

pytest.importorskip("scipy")

from openhac.compiler.field2d import EPS0, MU0, microstrip, solve, stripline  # noqa: E402
from openhac.compiler.impedance import ellipk as K  # noqa: E402
from openhac.compiler.impedance import microstrip_z0  # noqa: E402
from openhac.rf.geometry import Substrate  # noqa: E402


def cohn_stripline(w, b, er):
    k, kp = 1 / math.cosh(math.pi * w / (2 * b)), math.tanh(math.pi * w / (2 * b))
    return 30 * math.pi / math.sqrt(er) * K(k) / K(kp)


def cohn_coupled(w, s, b, er):
    a, c = math.tanh(math.pi * w / (2 * b)), math.tanh(math.pi * (w + s) / (2 * b))

    def z(k):
        return 30 * math.pi / math.sqrt(er) * K(math.sqrt(1 - k * k)) / K(k)

    return z(a * c), z(a / c)


@pytest.mark.parametrize("w,b", [(0.2, 0.5), (0.5, 1.0), (0.1, 0.4)])
def test_stripline_matches_cohn(w, b):
    assert solve(stripline(w, b, 0.0005, 4.4)).z0() == pytest.approx(cohn_stripline(w, b, 4.4), rel=0.015)


@pytest.mark.parametrize("w,s,b", [(0.2, 0.2, 0.5), (0.1, 0.15, 0.4), (0.15, 0.5, 0.5)])
def test_coupled_stripline_matches_cohn(w, s, b):
    p = solve(stripline(w, b, 0.0005, 4.4, gap=s, n=2))
    ze, zo = cohn_coupled(w, s, b, 4.4)
    assert p.z_even() == pytest.approx(ze, rel=0.015)
    assert p.z_odd() == pytest.approx(zo, rel=0.015)


@pytest.mark.parametrize("w,h", [(0.1, 0.1), (0.2, 1.51), (1.0, 0.5), (0.3, 0.2)])
def test_thin_microstrip_matches_hammerstad_jensen(w, h):
    hj = microstrip_z0(w, Substrate(er=4.4, h_mm=h, t_mm=0.001))
    assert solve(microstrip(w, h, 0.001, 4.4)).z0() == pytest.approx(hj, rel=0.015)


def test_homogeneous_line_obeys_tem_identities():
    p = solve(stripline(0.2, 0.5, 0.0005, 4.4, gap=0.2, n=2))
    for i in range(2):
        assert p.L[i][i] * p.C[i][i] - p.L[i][1 - i] * p.C[1 - i][i] == pytest.approx(MU0 * EPS0 * 4.4, rel=1e-6)
    assert p.C[0][1] == pytest.approx(p.C[1][0], rel=1e-9)
    assert abs(p.fext_coefficient_s_per_m(0, 1)) < 1e-15  # no far-end crosstalk in a homogeneous line


def test_coupling_falls_with_spacing_and_microstrip_has_fext():
    near = solve(microstrip(0.2, 0.2, 0.035, 4.4, gap=0.2, n=2))
    far = solve(microstrip(0.2, 0.2, 0.035, 4.4, gap=0.6, n=2))
    assert near.next_coefficient(0, 1) > far.next_coefficient(0, 1) > 0
    assert near.fext_coefficient_s_per_m(0, 1) < 0  # inductive coupling dominates in microstrip
    assert near.z_diff() < far.z_diff()


def test_coplanar_ground_lowers_impedance():
    plain = solve(microstrip(0.3, 1.51, 0.035, 4.5, gap=0.2, n=2)).z_diff()
    cpw = solve(microstrip(0.3, 1.51, 0.035, 4.5, gap=0.2, n=2, coplanar_gap=0.2)).z_diff()
    assert cpw < plain
