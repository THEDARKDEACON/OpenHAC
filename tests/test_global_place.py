"""Part-level global placement on a fake board (no KiCad needed)."""

from __future__ import annotations

import math

from openhac.compiler.global_place import GlobalPlacer, PlacePlan
from tests.test_pin_affinity import FakeBoard


def _bbox(b, refs):
    rs = [b.rect(r) for r in refs]
    return min(r[0] for r in rs), min(r[1] for r in rs), max(r[2] for r in rs), max(r[3] for r in rs)


def _no_overlaps(b, gap):
    refs = b.refs()
    for i, a in enumerate(refs):
        ra = b.rect(a)
        for c in refs[i + 1:]:
            rc = b.rect(c)
            assert not (ra[0] < rc[2] + gap - 1e-6 and rc[0] < ra[2] + gap - 1e-6
                        and ra[1] < rc[3] + gap - 1e-6 and rc[1] < ra[3] + gap - 1e-6), (a, c)


def _mcu_board():
    """An MCU with signals on its left and right, two ICs and a header, all far apart."""
    b = FakeBoard()
    b.add("U1", 100.0, 100.0, 4.0, 4.0, [
        ("1", "A", -3.5, -2.0), ("2", "B", -3.5, 2.0), ("3", "C", 3.5, -2.0), ("4", "D", 3.5, 2.0),
        ("5", "GND", 0.0, 0.0),
    ])
    b.add("U2", 0.0, 0.0, 2.5, 2.5, [("1", "A", 2.0, -1.0), ("2", "B", 2.0, 1.0), ("3", "GND", -2.0, 0.0)])
    b.add("U3", 300.0, 0.0, 2.5, 2.5, [("1", "C", -2.0, -1.0), ("2", "D", -2.0, 1.0), ("3", "GND", 2.0, 0.0)])
    # 1x4 header: long axis horizontal at rotation 0.
    b.add("J1", 0.0, 300.0, 5.0, 1.25, [("1", "A", -3.81, 0.0), ("2", "B", -1.27, 0.0),
                                        ("3", "C", 1.27, 0.0), ("4", "GND", 3.81, 0.0)])
    return b


def test_parts_cluster_by_connectivity_without_overlap():
    b = _mcu_board()
    GlobalPlacer(b, PlacePlan(connectors={"J1"}, ground_nets={"GND"}), gap=1.0).run()
    _no_overlaps(b, 1.0)
    x0, y0, x1, y1 = _bbox(b, b.refs())
    assert (x1 - x0) < 40 and (y1 - y0) < 40  # was spread over 300 mm
    u1x = b.pose("U1")[0]
    assert b.pose("U2")[0] < u1x < b.pose("U3")[0]  # each IC on the side its signals leave from


def test_connector_goes_on_the_perimeter_along_the_edge():
    b = _mcu_board()
    GlobalPlacer(b, PlacePlan(connectors={"J1"}, ground_nets={"GND"}), gap=1.0).run()
    jx0, jy0, jx1, jy1 = b.rect("J1")
    others = _bbox(b, ["U1", "U2", "U3"])
    on_edge = jy1 <= others[1] + 1e-6 or jy0 >= others[3] - 1e-6 or jx1 <= others[0] + 1e-6 or jx0 >= others[2] - 1e-6
    assert on_edge
    horizontal_edge = jy1 <= others[1] + 1e-6 or jy0 >= others[3] - 1e-6
    assert (jx1 - jx0 >= jy1 - jy0) == horizontal_edge  # long axis along the edge


def test_forced_edge_and_minimum_distance_are_respected():
    b = _mcu_board()
    plan = PlacePlan(connectors={"J1"}, ground_nets={"GND"}, edge_of={"J1": "LEFT"},
                     min_dist=[({"U3"}, {"U1"}, 15.0)])
    GlobalPlacer(b, plan, gap=1.0).run()
    others = _bbox(b, ["U1", "U2", "U3"])
    assert b.rect("J1")[2] <= others[0] + 1e-6
    a, c = b.rect("U3"), b.rect("U1")
    gap = max(a[0] - c[2], c[0] - a[2], a[1] - c[3], c[1] - a[3])
    assert gap >= 15.0 - 1e-6


def test_ic_halo_leaves_room_for_its_satellites():
    b = _mcu_board()
    for i in range(6):
        b.add(f"C{i + 1}", 200.0 + 3 * i, 200.0, 0.8, 0.4, [("1", "VDD", -0.75, 0.0), ("2", "GND", 0.75, 0.0)])
    plan = PlacePlan(connectors={"J1"}, ground_nets={"GND"}, power_nets={"VDD"},
                     satellite_of={f"C{i + 1}": "U1" for i in range(6)})
    GlobalPlacer(b, plan, gap=1.0).run()
    u = b.rect("U1")
    # Nothing but its satellites within the reserved ring around U1.
    for r in ("U2", "U3", "J1"):
        o = b.rect(r)
        d = max(o[0] - u[2], u[0] - o[2], o[1] - u[3], u[1] - o[3])
        assert d > 1.5, r
    assert all(math.isfinite(b.pose(f"C{i + 1}")[0]) for i in range(6))


def test_placement_is_deterministic():
    a, c = _mcu_board(), _mcu_board()
    GlobalPlacer(a, PlacePlan(connectors={"J1"}, ground_nets={"GND"})).run()
    GlobalPlacer(c, PlacePlan(connectors={"J1"}, ground_nets={"GND"})).run()
    assert {r: a.pose(r) for r in a.refs()} == {r: c.pose(r) for r in c.refs()}


def test_connector_keeps_its_minimum_distance_from_the_mcu():
    b = _mcu_board()
    plan = PlacePlan(connectors={"J1"}, ground_nets={"GND"}, min_dist=[({"J1"}, {"U1"}, 8.0)])
    GlobalPlacer(b, plan, gap=1.0).run()
    a, c = b.rect("J1"), b.rect("U1")
    assert max(a[0] - c[2], c[0] - a[2], a[1] - c[3], c[1] - a[3]) >= 8.0 - 1e-6


# --- Fixed outline ------------------------------------------------------------------------


def _inside(rect, outline):
    return (rect[0] >= outline[0] - 1e-6 and rect[1] >= outline[1] - 1e-6
            and rect[2] <= outline[2] + 1e-6 and rect[3] <= outline[3] + 1e-6)


def _hits(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def test_declared_outline_keeps_parts_inside_and_off_mounting_holes():
    b = _mcu_board()
    outline = (0.0, 0.0, 30.0, 20.0)
    holes = [(0.0, 0.0, 6.0, 6.0), (24.0, 14.0, 30.0, 20.0)]
    plan = PlacePlan(connectors={"J1"}, ground_nets={"GND"}, edge_of={"J1": "BOTTOM"})
    placer = GlobalPlacer(b, plan, gap=1.0, outline=outline, obstacles=holes)
    placer.run()
    assert placer.overflow == []
    _no_overlaps(b, 1.0)
    for ref in b.refs():
        assert _inside(b.rect(ref), outline), ref
        assert not any(_hits(b.rect(ref), h) for h in holes), ref
    assert abs(b.rect("J1")[3] - outline[3]) < 1e-6  # on the board's own bottom edge


def test_part_that_cannot_fit_is_reported_not_hidden():
    b = _mcu_board()
    placer = GlobalPlacer(b, PlacePlan(connectors={"J1"}, ground_nets={"GND"}), gap=1.0,
                          outline=(0.0, 0.0, 12.0, 9.0))
    placer.run()
    assert placer.overflow  # the caller warns and the legalizer grows the board


def test_plug_in_connector_points_its_mouth_off_the_board():
    """A barrel jack has its pads at the back: the long axis runs into the board."""
    b = FakeBoard()
    b.add("J1", 50.0, 50.0, 7.0, 4.5, [("1", "VIN", 5.0, 0.0), ("2", "GND", 5.0, 3.0), ("3", "GND", 2.0, 0.0)])
    b.add("U1", 0.0, 0.0, 2.0, 2.0, [("1", "VIN", -1.5, 0.0)])
    outline = (0.0, 0.0, 40.0, 30.0)
    GlobalPlacer(b, PlacePlan(connectors={"J1"}, edge_of={"J1": "LEFT"}), gap=1.0, outline=outline).run()
    r = b.rect("J1")
    assert abs(r[0] - outline[0]) < 1e-6
    assert (r[2] - r[0]) > (r[3] - r[1])  # long axis perpendicular to the left edge
    pads_x = [p[2] for p in b.pads("J1")]
    assert min(pads_x) > (r[0] + r[2]) / 2  # pads inboard, mouth at the edge


def test_two_connectors_share_an_edge_when_they_fit():
    b = FakeBoard()
    b.add("J1", 0.0, 0.0, 12.0, 1.25, [(str(i), f"A{i}", -11.0 + 2.54 * i, 0.0) for i in range(9)])
    b.add("J2", 0.0, 9.0, 9.0, 1.25, [(str(i), f"B{i}", -8.0 + 2.54 * i, 0.0) for i in range(7)])
    plan = PlacePlan(connectors={"J1", "J2"}, edge_of={"J1": "TOP", "J2": "TOP"})
    # 24 + 18 + 1 mm gap = 43 mm on a 43.2 mm edge: only flush packing finds it.
    placer = GlobalPlacer(b, plan, gap=1.0, outline=(0.0, 0.0, 43.2, 20.0))
    placer.run()
    assert placer.overflow == []
    assert b.rect("J1")[1] == 0.0 and b.rect("J2")[1] == 0.0
