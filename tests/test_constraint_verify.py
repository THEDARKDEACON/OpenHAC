"""L4-VER-006: declared placement constraints are re-measured from the delivered board."""

from __future__ import annotations

import pytest

from openhac.compiler.constraint_verify import UnhandledConstraintError, check, footprint_boxes
from openhac.compiler.kicad_rules import constraint_node_to_kicad_dru
from openhac.ir.circuit_ir import ConstraintNode


def _fp(ref: str, x: float, y: float, rot: float = 0.0, w: float = 2.0, h: float = 1.0) -> str:
    return (f'(footprint "R" (layer "F.Cu") (at {x} {y} {rot})\n'
            f'  (property "Reference" "{ref}" (at 0 -2 0) (layer "F.SilkS"))\n'
            f'  (pad "1" smd rect (at {-w / 2} 0 {rot}) (size 1 {h}) (layers "F.Cu"))\n'
            f'  (pad "2" smd rect (at {w / 2} 0 {rot}) (size 1 {h}) (layers "F.Cu")))\n')


def _pcb(*fps: str) -> str:
    edge = "".join(f'(gr_line (start {a}) (end {b}) (layer "Edge.Cuts"))\n'
                   for a, b in (("0 0", "50 0"), ("50 0", "50 40"), ("50 40", "0 40"), ("0 40", "0 0")))
    return "(kicad_pcb (version 20240108)\n" + edge + "".join(fps) + ")\n"


def test_boxes_come_from_the_file_including_rotation():
    boxes, edge = footprint_boxes(_pcb(_fp("R1", 10, 10), _fp("R2", 20, 10, rot=90)))
    assert edge == (0.0, 0.0, 50.0, 40.0)
    assert boxes["R1"] == pytest.approx((8.5, 9.5, 11.5, 10.5))
    assert boxes["R2"] == pytest.approx((19.5, 8.5, 20.5, 11.5))  # turned: tall, not wide


def test_seeded_distance_min_violation_is_caught():
    boxes, edge = footprint_boxes(_pcb(_fp("U1", 10, 10), _fp("J1", 15, 10)))
    rec = {"kind": "distance_min", "label": "Usb / Core", "a": ["J1"], "b": ["U1"], "value_mm": 8.0}
    (res,) = check([rec], boxes, edge)
    assert res.state == "fail" and res.measured == "2.00 mm"


def test_edge_distance_max_centre_and_missing_parts():
    boxes, edge = footprint_boxes(_pcb(_fp("J1", 1.5, 20), _fp("U1", 25, 20), _fp("Y1", 30, 20)))
    recs = [
        {"kind": "edge", "label": "J1 left", "a": ["J1"], "edge": "LEFT"},
        {"kind": "edge", "label": "U1 left", "a": ["U1"], "edge": "LEFT"},
        {"kind": "distance_max", "label": "U1 / Y1", "a": ["U1"], "b": ["Y1"], "value_mm": 4.0},
        {"kind": "exact_center", "label": "U1", "a": ["U1"]},
        {"kind": "distance_min", "label": "gone", "a": ["Q9"], "b": ["U1"], "value_mm": 1.0},
    ]
    states = [r.state for r in check(recs, boxes, edge)]
    assert states == ["pass", "fail", "fail", "pass", "not_run"]


def test_unknown_constraint_kind_is_an_error_not_a_comment():
    assert constraint_node_to_kicad_dru(ConstraintNode(kind="edge", target_ids=("M",), parameters={"edge": "TOP"})) == ""
    with pytest.raises(UnhandledConstraintError):
        constraint_node_to_kicad_dru(ConstraintNode(kind="frobnicate", target_ids=(), parameters={}))
