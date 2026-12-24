"""IPC-2221B Table 6-1 clearance and IEC 60664-1 creepage lookups (HV-001, L4-STD-002)."""

from __future__ import annotations

import pytest

from openhac.core.safety_tables import clearance_mm_ipc2221, creepage_mm_iec60664, spacing_mm_for_voltage


@pytest.mark.parametrize(("volts", "b1", "b2", "b4"), [
    (5, 0.05, 0.1, 0.05),
    (15, 0.05, 0.1, 0.05),
    (30, 0.05, 0.1, 0.05),
    (40, 0.1, 0.6, 0.13),  # the old interpolated external column asked 0.225 mm here
    (100, 0.1, 0.6, 0.13),
    (150, 0.2, 0.6, 0.4),
    (170, 0.2, 1.25, 0.4),
    (300, 0.2, 1.25, 0.4),
    (500, 0.25, 2.5, 0.8),
])
def test_ipc2221b_table_6_1_rows(volts, b1, b2, b4):
    assert clearance_mm_ipc2221(volts, location="internal") == pytest.approx(b1)
    assert clearance_mm_ipc2221(volts, location="external") == pytest.approx(b2)
    assert clearance_mm_ipc2221(volts, location="coated") == pytest.approx(b4)


def test_ipc2221b_is_a_step_table_not_interpolated():
    # 31 V belongs to the 31-50 V row in full, not part way between 30 V and 50 V.
    assert clearance_mm_ipc2221(31, location="external") == pytest.approx(0.6)
    assert clearance_mm_ipc2221(30, location="external") == pytest.approx(0.1)


def test_ipc2221b_above_500v_adds_per_volt():
    assert clearance_mm_ipc2221(700, location="external") == pytest.approx(2.5 + 200 * 0.005)
    assert clearance_mm_ipc2221(700, location="internal") == pytest.approx(0.25 + 200 * 0.0025)
    assert clearance_mm_ipc2221(700, location="coated") == pytest.approx(0.8 + 200 * 0.00305)


def test_clearance_never_decreases_with_voltage():
    for loc in ("internal", "external", "coated"):
        vals = [clearance_mm_ipc2221(v, location=loc) for v in range(0, 1200, 5)]
        assert all(b >= a for a, b in zip(vals, vals[1:])), loc


def test_creepage_grows_with_voltage_and_material_group():
    assert creepage_mm_iec60664(250) == pytest.approx(2.5)  # basic, PD2, group III (FR4)
    assert creepage_mm_iec60664(250, material_group="I") < creepage_mm_iec60664(250, material_group="III")
    vals = [creepage_mm_iec60664(v) for v in range(50, 1000, 10)]
    assert all(b >= a for a, b in zip(vals, vals[1:]))


def test_spacing_for_voltage_covers_the_external_clearance():
    for v in (5, 24, 40, 48, 100, 325, 600):
        assert spacing_mm_for_voltage(v) >= clearance_mm_ipc2221(v, location="external") - 1e-9
