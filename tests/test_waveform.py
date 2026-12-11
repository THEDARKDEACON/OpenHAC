"""Transient waveforms on transmission-line chains, against lattice-diagram results."""

from __future__ import annotations

import shutil

import pytest

from openhac.compiler.waveform import Driver, Load, Section, eye, prbs7, step_response, track_resistance

pytestmark = pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")

LINE = [Section(length_mm=150.0, z0=50.0, eps_eff=4.0)]  # 1 ns one way


def test_matched_source_open_end_arrives_once_at_full_swing():
    r = step_response(LINE, Driver(v_high=1.0, edge_s=100e-12, r_out=50.0), Load(c_pf=0.01))
    assert r.metrics["overshoot_pct"] < 2
    assert r.metrics["delay_50_ps"] == pytest.approx(1000, abs=60)
    assert r.metrics["final_v"] == pytest.approx(1.0, abs=0.01)


def test_strong_driver_into_open_line_overshoots_by_the_reflection_coefficient():
    # 10 ohm into 50 ohm: first arrival 2 * 50/60 = 1.667 V, i.e. 66.7 % overshoot.
    r = step_response(LINE, Driver(v_high=1.0, edge_s=100e-12, r_out=10.0), Load(c_pf=0.01))
    assert r.metrics["overshoot_pct"] == pytest.approx(66.7, abs=2.5)
    assert r.metrics["undershoot_v"] == 0.0


def test_same_mismatch_on_an_electrically_short_line_barely_rings():
    short = [Section(length_mm=7.5, z0=50.0, eps_eff=4.0)]  # 50 ps one way, edge 2 ns
    r = step_response(short, Driver(v_high=1.0, edge_s=2e-9, r_out=10.0), Load(c_pf=0.01))
    assert r.metrics["overshoot_pct"] < 5


def test_parallel_termination_stops_ringing_and_divides_the_level():
    r = step_response(LINE, Driver(v_high=1.0, edge_s=100e-12, r_out=10.0), Load(c_pf=0.01, r_term=50.0))
    assert r.metrics["overshoot_pct"] < 2
    assert r.metrics["final_v"] == pytest.approx(50 / 60, abs=0.01)


def test_series_resistor_sections_are_in_the_path():
    chain = [Section(0, 0, 0, r_ohm=40.0, kind="resistor"), *LINE]
    r = step_response(chain, Driver(v_high=1.0, edge_s=100e-12, r_out=10.0), Load(c_pf=0.01))
    assert r.metrics["overshoot_pct"] < 2  # 10 + 40 = 50 ohm: source-matched


def test_track_resistance_of_a_hand_calculated_track():
    # 100 mm x 0.2 mm x 35 um copper: 1.72e-8 * 0.1 / (0.2e-3 * 35e-6) = 0.2457 ohm
    assert track_resistance(100, 0.2) == pytest.approx(0.2457, rel=1e-3)


def test_prbs7_repeats_every_127_bits_and_is_balanced():
    b = prbs7(254)
    assert b[:127] == b[127:] and sum(b[:127]) == 64


def test_eye_closes_when_the_line_rings_and_opens_when_matched():
    drv_bad = Driver(v_high=1.0, edge_s=100e-12, r_out=5.0)
    good = eye(LINE, Driver(v_high=1.0, edge_s=100e-12, r_out=50.0), Load(c_pf=0.01), bit_s=1.4e-9)
    bad = eye(LINE, drv_bad, Load(c_pf=0.01), bit_s=1.4e-9)
    assert good.metrics["eye_height_pct"] > 90 and good.metrics["eye_width_ui"] > 0.8
    assert bad.metrics["eye_height_pct"] < good.metrics["eye_height_pct"] - 20


def test_coalescing_short_pieces_keeps_total_delay_and_the_far_end_response():
    from openhac.compiler.waveform import coalesce

    pieces = [Section(3.0, 50.0 if k % 2 else 70.0, 4.0) for k in range(20)]
    merged = coalesce(pieces, 60e-12)
    assert len(merged) < 8
    assert sum(x.delay_s for x in merged) == pytest.approx(sum(x.delay_s for x in pieces), rel=0.02)
    drv, load = Driver(v_high=1.0, edge_s=1e-9, r_out=30.0), Load(c_pf=2.0)
    a, b = step_response(pieces, drv, load).metrics, step_response(merged, drv, load).metrics
    assert b["final_v"] == pytest.approx(1.0, abs=0.01)
    assert b["overshoot_pct"] == pytest.approx(a["overshoot_pct"], abs=2.0)
    assert b["delay_50_ps"] == pytest.approx(a["delay_50_ps"], abs=15)
