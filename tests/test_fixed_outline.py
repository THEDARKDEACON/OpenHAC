"""Declared board outlines: the legalizer keeps parts inside, holes stay where declared."""

from __future__ import annotations

from types import SimpleNamespace

from openhac.compiler.global_place import fixed_outline_mm, global_place_supported, placement_obstacles
from openhac.compiler.legalize import legalize_aabbs_within
from openhac.core.board import Board


def test_declared_size_is_remembered_and_autosize_is_not_fixed(monkeypatch):
    monkeypatch.delenv("OPENHAC_PCB_FIXED_OUTLINE", raising=False)
    assert fixed_outline_mm(Board(size_mm=(68.58, 53.34), strict=False)) == (68.58, 53.34)
    assert fixed_outline_mm(Board(size_mm=None, strict=False)) is None
    monkeypatch.setenv("OPENHAC_PCB_FIXED_OUTLINE", "0")
    assert fixed_outline_mm(Board(size_mm=(68.58, 53.34), strict=False)) is None


def test_holes_block_placement_but_track_keepouts_do_not(monkeypatch):
    monkeypatch.delenv("OPENHAC_PCB_FIXED_OUTLINE", raising=False)
    b = Board(size_mm=(60.0, 40.0), strict=False)
    b.declare_mounting_hole(10.0, 10.0, 3.2)
    b.declare_keepout_rect(20.0, 20.0, 5.0, 5.0)  # tracks/vias only
    b.declare_rf_module_keepout(30.0, 0.0, 10.0, 8.0)  # the module sits over it
    b.declare_keepout_rect(0.0, 30.0, 5.0, 5.0, purpose="no_components")
    obs = placement_obstacles(b)
    assert len(obs) == 2
    assert obs[0][0] < 10.0 - 1.6 and obs[0][2] > 10.0 + 1.6  # hole plus its pad ring
    assert obs[1] == (0.0, 30.0, 5.0, 35.0)
    assert global_place_supported(b) == (True, "")
    loose = Board(size_mm=None, strict=False)
    loose.declare_mounting_hole(10.0, 10.0, 3.2)
    assert global_place_supported(loose)[0] is False


def test_bounded_legalizer_moves_only_the_smaller_part_of_a_conflict():
    items = [("U1", 10.0, 10.0, 10.0, 10.0), ("C1", 12.0, 12.0, 2.0, 1.0), ("R1", 30.0, 5.0, 2.0, 1.0)]
    pos, problems = legalize_aabbs_within(items, gap=0.5, bounds=(0.0, 0.0, 40.0, 30.0))
    assert problems == 0
    assert pos["U1"] == (10.0, 10.0) and pos["R1"] == (30.0, 5.0)  # untouched
    x, y = pos["C1"]
    assert x >= 20.5 - 1e-6 or x + 2.0 <= 9.5 + 1e-6 or y >= 20.5 - 1e-6 or y + 1.0 <= 9.5 + 1e-6


def test_bounded_legalizer_respects_bounds_and_obstacles():
    items = [("C1", 38.5, 1.0, 3.0, 2.0)]  # sticks out of the right edge
    pos, problems = legalize_aabbs_within(items, gap=0.5, bounds=(0.0, 0.0, 40.0, 30.0),
                                          obstacles=[(35.0, 0.0, 40.0, 6.0)])
    assert problems == 0
    x, y = pos["C1"]
    assert x + 3.0 <= 40.0 and (x + 3.0 <= 34.5 + 1e-6 or y >= 6.5 - 1e-6)


def test_bounded_legalizer_reports_parts_that_do_not_fit():
    items = [("A", 0.0, 0.0, 9.0, 9.0), ("B", 0.0, 0.0, 9.0, 9.0)]
    _pos, problems = legalize_aabbs_within(items, gap=0.5, bounds=(0.0, 0.0, 10.0, 10.0))
    assert problems == 1


def test_mounting_hole_footprints_are_not_legalized():
    from openhac.compiler.pcb_postprocess import _is_mounting_hole_fp

    def fp(name):
        return SimpleNamespace(GetFPID=lambda: SimpleNamespace(GetLibItemName=lambda: name))

    assert _is_mounting_hole_fp(fp("MountingHole_3.2mm_M3"))
    assert not _is_mounting_hole_fp(fp("R_0603_1608Metric"))


def test_place_at_validates_and_replaces():
    from openhac.core.part import Part, Pin

    p = Part("J1", "", {}, [Pin("1", "1", "passive")], value="HDR")
    loose = Board(size_mm=None, strict=False)
    try:
        loose.place_at(p, 1.0, 1.0)
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    b = Board(size_mm=(68.58, 53.34), strict=False)
    try:
        b.place_at(p, 80.0, 1.0)
        raise AssertionError("expected ValueError")
    except ValueError:
        pass
    b.place_at(p, 66.04, 2.54, 270)
    b.place_at(p, 66.04, 2.54, -90)  # same part again: replaces, angle normalised
    assert b._fixed_part_intents == [{"part": p, "x_mm": 66.04, "y_mm": 2.54, "rotation_deg": 270.0}]


def test_pinned_parts_are_obstacles_for_everything_else():
    from openhac.compiler.global_place import GlobalPlacer, PlacePlan
    from tests.test_pin_affinity import FakeBoard

    b = FakeBoard()
    b.add("J1", 15.0, 2.0, 12.0, 1.25, [("1", "A", -11.0, 0.0), ("2", "B", 11.0, 0.0)])
    b.add("U1", 0.0, 0.0, 3.0, 3.0, [("1", "A", -2.5, 0.0), ("2", "B", 2.5, 0.0)])
    b.add("R1", 0.0, 0.0, 1.0, 0.5, [("1", "A", -0.8, 0.0), ("2", "B", 0.8, 0.0)])
    plan = PlacePlan(connectors={"J1"}, frozen={"J1"})
    GlobalPlacer(b, plan, gap=1.0, outline=(0.0, 0.0, 30.0, 20.0)).run()
    assert b.pose("J1") == (15.0, 2.0, 0.0)  # untouched
    j = b.rect("J1")
    for ref in ("U1", "R1"):
        r = b.rect(ref)
        assert not (r[0] < j[2] and j[0] < r[2] and r[1] < j[3] and j[1] < r[3]), ref
