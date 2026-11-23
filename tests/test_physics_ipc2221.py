"""PWR-020: IPC-2221 single width / via capacity model."""

from __future__ import annotations

import pytest

from openhac.core.physics import (
    calculate_trace_width_ipc2152,
    ipc2221_width_mm,
    via_current_capacity_a,
    vias_required,
)


def test_1a_external_1oz_10c_width_band():
    w = ipc2221_width_mm(1.0, temp_rise_c=10.0, thickness_oz=1.0, layer="external")
    assert 0.3 <= w <= 0.6


def test_internal_wider_than_external():
    ext = ipc2221_width_mm(2.0, layer="external")
    inn = ipc2221_width_mm(2.0, layer="internal")
    assert inn > ext


def test_via_capacity_positive_and_vias_required():
    cap = via_current_capacity_a(0.3)
    assert cap > 0
    assert vias_required(6.0) > 1


def test_zero_current_returns_min_width():
    assert ipc2221_width_mm(0.0) == pytest.approx(0.25)
    assert ipc2221_width_mm(-1.0, min_width_mm=0.15) == pytest.approx(0.15)


def test_compat_alias():
    assert calculate_trace_width_ipc2152 is ipc2221_width_mm
    assert calculate_trace_width_ipc2152(1.0) == ipc2221_width_mm(1.0)
