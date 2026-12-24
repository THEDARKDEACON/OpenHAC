"""L4-PLA-002: connectors reach the board edge on boards the compiler sizes."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openhac.compiler.constraint_verify import check_plug_access, footprint_boxes, pad_centres
from openhac.compiler.global_place import GlobalPlacer, PlacePlan, recessed_connectors, trim_outline
from tests.test_pin_affinity import FakeBoard

SIZE = (50.0, 40.0)


def _usb(b, ref="J1", x=25.0, y=20.0, rot=0.0, net="VBUS"):
    """9 x 7 mm, pads along its lower side: the plug enters from the top at rotation 0."""
    b.add(ref, x, y, 4.5, 3.5, [("1", net, -2.0, 3.0), ("2", "GND", 0.0, 3.0), ("3", "CC", 2.0, 3.0)])
    b.parts[ref]["rot"] = rot


def _header(b, ref="J2", x=25.0, y=20.0):
    b.add(ref, x, y, 5.0, 1.25, [(str(i), f"N{i}", -3.81 + 2.54 * i, 0.0) for i in range(4)])


@pytest.mark.parametrize("y,rot,bad", [
    (4.0, 0, False),     # open side 0.5 mm from the top edge
    (9.3, 0, True),      # 5.8 mm inside: what every auto-sized board had
    (4.0, 180, True),    # at the edge, but facing into the board
    (36.0, 180, False),  # facing out of the bottom edge
])
def test_side_entry_connector_must_open_at_the_edge(y, rot, bad):
    b = FakeBoard()
    _usb(b, y=y, rot=rot)
    assert (recessed_connectors(b, {"J1"}, SIZE) == ["J1"]) is bad


def test_vertical_headers_need_no_edge():
    b = FakeBoard()
    _header(b)
    assert recessed_connectors(b, {"J2"}, SIZE) == []


def test_helper_parts_neither_push_a_connector_off_the_edge_nor_turn_it_round():
    b = FakeBoard()
    b.add("U1", 0.0, 0.0, 4.0, 4.0, [("1", "VBUS", -3.5, 0.0), ("2", "CC", 3.5, 0.0), ("3", "GND", 0.0, 3.5)])
    _usb(b)
    for i in range(4):
        b.add(f"C{i}", 0.0, 0.0, 1.7, 1.0, [("1", "VBUS", -0.9, 0.0), ("2", "GND", 0.9, 0.0)])
    plan = PlacePlan(connectors={"J1"}, ground_nets={"GND"}, satellite_of={f"C{i}": "J1" for i in range(4)})
    GlobalPlacer(b, plan, gap=1.0, outline=(0.5, 0.5, 49.5, 39.5), inset=0.0).run()
    assert recessed_connectors(b, {"J1"}, SIZE) == []
    x0, y0, x1, y1 = b.rect("J1")
    assert min(x0, y0, SIZE[0] - x1, SIZE[1] - y1) == pytest.approx(0.5, abs=0.01)


def _loose(pads=4):
    b = FakeBoard()
    _usb(b, x=25.0, y=4.0)
    b.add("U1", 25.0, 15.0, 4.0, 4.0, [(str(i), f"N{i}", 0.0, 0.0) for i in range(pads)])
    return b


def test_trim_cuts_empty_sides_and_keeps_the_connector_at_its_edge():
    b = _loose()
    w, h = trim_outline(b, {"J1"}, SIZE)
    assert w < SIZE[0] and h < SIZE[1]
    assert recessed_connectors(b, {"J1"}, (w, h)) == []
    for r in b.refs():
        x0, y0, x1, y1 = b.rect(r)
        assert x0 >= 0 and y0 >= 0 and x1 <= w and y1 <= h
    u = b.rect("U1")
    assert h - u[3] == pytest.approx(4.0, abs=0.05)


def test_trim_leaves_the_area_the_pads_need_to_route():
    b = _loose(pads=60)
    w, h = trim_outline(b, {"J1"}, SIZE)
    assert w * h >= 63 / 3.5 * 100 - 1
    assert trim_outline(_loose(pads=80), {"J1"}, SIZE) == SIZE


def test_trim_does_not_move_parts_pinned_to_coordinates():
    b = _loose()
    before = {r: b.pose(r) for r in b.refs()}
    w, h = trim_outline(b, {"J1"}, SIZE, may_shift=False)
    assert {r: b.pose(r) for r in b.refs()} == before
    assert w < SIZE[0] and h < SIZE[1]  # right and bottom can still go


def _board_file(y, rot=0):
    pads = "".join(f'(pad "{i}" smd rect (at {x} 3 {rot}) (size 0.5 1))' for i, x in enumerate((-2, 0, 2)))
    return (f'(kicad_pcb (gr_rect (start 0 0) (end 50 40) (layer "Edge.Cuts")) (footprint "U" (layer "F.Cu") (at 25 {y} {rot})'
            f' (property "Reference" "J1" (at 0 0)) (fp_rect (start -4.5 -3.5) (end 4.5 3.5) (layer "F.CrtYd")) {pads}))')


@pytest.mark.parametrize("y,rot,state,side", [(4, 0, "pass", "TOP"), (9.3, 0, "fail", "TOP"), (36, 180, "pass", "BOTTOM"),
                                              (4, 180, "fail", "BOTTOM")])
def test_delivered_board_is_remeasured(y, rot, state, side):
    text = _board_file(y, rot)
    boxes, edge = footprint_boxes(text)
    (res,) = check_plug_access(["J1"], boxes, pad_centres(text), edge)
    assert res.state == state and side in res.label


def test_routing_failure_gets_more_room_only_when_the_size_is_ours_to_choose():
    from openhac.compiler.compile_pipeline import _repair_after_failure
    from openhac.core.base import AutorouterFailedError

    for autosize, expected in ((True, 1.12), (False, 1.0)):
        board = SimpleNamespace(quality_gates={}, size_mm=SIZE, constraints=[], _outline_headroom=1.0)
        _repair_after_failure(SimpleNamespace(board=board, started_with_autosize=autosize, suppressed_errors=[]),
                              AutorouterFailedError("FAB-021: unrouted_net_count=1"))
        assert board._outline_headroom == pytest.approx(expected)
        assert board.constraints == []  # a retry adds no rules of its own
