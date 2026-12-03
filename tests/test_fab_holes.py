"""Footprint holes below the fab minimum are enlarged where safe (ESP32-C3-WROOM-02 thermal vias)."""

from __future__ import annotations

from openhac.compiler.fab_holes import Hole, PadArea, plan_hole_fixes


def test_thermal_via_inside_its_exposed_pad_is_enlarged():
    ep = PadArea("U1", "19", True, (0.0, 0.0, 4.0, 4.0))
    pin = PadArea("U1", "1", True, (5.0, 0.0, 6.0, 1.0))
    via = Hole("U1", "19", 2.0, 2.0, 0.2, 0.6)
    (fix,) = plan_hole_fixes([via], [ep, pin], min_drill=0.35, ring=0.15)
    assert fix.ok and fix.drill == 0.35 and fix.size == 0.65


def test_hole_that_would_crowd_another_pad_is_left_and_reported():
    near = PadArea("J1", "2", False, (0.6, -0.3, 1.2, 0.3))  # 0.6 mm away; needs 0.325 + 0.4
    hole = Hole("J1", "1", 0.0, 0.0, 0.2, 0.6)
    (fix,) = plan_hole_fixes([hole], [near], min_drill=0.35, ring=0.15, clearance=0.4)
    assert not fix.ok and fix.drill == 0.2 and "crowd" in fix.reason


def test_holes_already_at_the_floor_are_untouched():
    assert plan_hole_fixes([Hole("J1", "1", 0.0, 0.0, 1.0, 1.7)], [], min_drill=0.35, ring=0.15) == []
