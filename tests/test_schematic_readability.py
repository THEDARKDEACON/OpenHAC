"""Schematic readability: structured placement, field orientation, wiring safety, quality metric.

The orientation tables here were measured from kicad-cli 10 SVG output (field angle and
justification compose with the parent symbol's rotation).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from openhac.compiler.kicad_sym_pinpos import find_symbol_library_file
from openhac.schematic.emit_kicad import horizontal_field
from openhac.schematic.ir import SchematicIR, SymbolInstance
from openhac.schematic.layout import _paper_for_ir, _power_pin_runs, _sheet_outward, _stub_delta_from_rot
from openhac.schematic.passive_wires import _add_ortho_wire, segment_crosses_body
from openhac.schematic.quality import (
    _drawn_orientation,
    _leaves_pin,
    _pin_exits,
    _text_box,
    assess_schematic,
)
from openhac.schematic.structured import _column_height, field_layout, text_box
from openhac.util.sexpr import child, children, parse, xy

_HAS_DEVICE_LIB = find_symbol_library_file("Device") is not None


# --- S-expression reader ---------------------------------------------------------------


def test_sexpr_parse_and_helpers():
    root = parse('(kicad_sch (paper "A4") (wire (pts (xy 1 2) (xy 3.5 -4))) (wire (pts (xy 0 0) (xy 1 0))))')
    assert child(root, "paper")[1] == "A4"
    wires = list(children(root, "wire"))
    assert len(wires) == 2
    pts = [xy(p) for p in children(child(wires[0], "pts"), "xy")]
    assert pts == [(1.0, 2.0), (3.5, -4.0)]


def test_sexpr_keeps_escaped_quotes_in_strings():
    root = parse(r'(label "A \"quoted\" name" (at 1 2 0))')
    assert "quoted" in root[1]


# --- KiCad field orientation -----------------------------------------------------------

# (symbol rot, field angle, justify) -> (drawn horizontal?, text runs right of anchor?)
# Measured with kicad-cli 10 `sch export svg`.
_MEASURED = {
    (0, 0, "left"): (True, True),
    (0, 0, "right"): (True, False),
    (90, 90, "left"): (True, False),
    (90, 90, "right"): (True, True),
    (180, 0, "left"): (True, False),
    (180, 0, "right"): (True, True),
    (270, 90, "left"): (True, True),
    (270, 90, "right"): (True, False),
    (90, 0, "left"): (False, None),
    (270, 0, "left"): (False, None),
    (0, 90, "left"): (False, None),
}


@pytest.mark.parametrize(("key", "expect"), sorted(_MEASURED.items()))
def test_drawn_orientation_matches_kicad(key, expect):
    rot, angle, just = key
    drawn_angle, drawn_just = _drawn_orientation(angle, rot, {just})
    horizontal, runs_right = expect
    assert (drawn_angle == 0) == horizontal
    if horizontal:
        assert ("left" in drawn_just) == runs_right


@pytest.mark.parametrize("rot", [0, 90, 180, 270])
@pytest.mark.parametrize("want", ["left", "right", "center"])
def test_horizontal_field_draws_horizontally_with_requested_justify(rot, want):
    angle, just = horizontal_field(rot, want)
    drawn_angle, drawn_just = _drawn_orientation(angle, rot, {just})
    assert drawn_angle == 0
    if want != "center":
        assert drawn_just == {want}


def test_text_box_extents_follow_justify():
    left = _text_box("ABCD", (10.0, 10.0, 0.0), 1.27, {"left"})
    right = _text_box("ABCD", (10.0, 10.0, 0.0), 1.27, {"right"})
    assert left[0] == pytest.approx(10.0) and left[2] > 10.0
    assert right[2] == pytest.approx(10.0) and right[0] < 10.0
    # Glyph advance is ~1x the text height in KiCad's stroke font.
    assert left[2] - left[0] >= 4 * 1.27 * 0.95


# --- Field placement around a body -----------------------------------------------------


def test_fields_go_above_and_below_when_pins_are_left_and_right():
    body = (0.0, 0.0, 10.0, 20.0)
    ref, val = field_layout(body, {"left", "right"}, "U1", "MCU")
    assert ref.y < body[1] and val.y > body[3]


def test_fields_avoid_every_pin_side():
    body = (0.0, 0.0, 10.0, 20.0)
    for sides in ({"top", "bottom"}, {"left", "right", "top"}, {"left", "right", "top", "bottom"}):
        ref, val = field_layout(body, sides, "U12", "SOME_LONG_VALUE")
        for f, text in ((ref, "U12"), (val, "SOME_LONG_VALUE")):
            tb = text_box(text, f.x, f.y, f.just)
            inside = tb[0] < body[2] and body[0] < tb[2] and tb[1] < body[3] and body[1] < tb[3]
            assert not inside, (sides, f)


# --- Stubs, power pins, paper ----------------------------------------------------------


@pytest.mark.parametrize(
    ("prot", "outward"),
    [(0, (-1, 0)), (180, (1, 0)), (90, (0, 1)), (270, (0, -1))],
)
def test_stub_points_away_from_body(prot, outward):
    """KiCad pin angle points toward the body (Y up); the stub goes the other way (sheet Y down)."""
    dx, dy = _stub_delta_from_rot(prot)
    assert (round(dx / 2.54), round(dy / 2.54)) == outward
    assert _sheet_outward(prot) == outward


def test_adjacent_same_net_power_pins_share_one_run():
    ir = SchematicIR()
    right = (1, 0)
    for n, y in (("1", 0.0), ("2", 2.54), ("3", 5.08), ("4", 7.62)):
        ir.pin_xy[("U1", n)] = (10.0, y)
        ir.pin_rot[("U1", n)] = 180.0
    # Pins 1, 2, 4 are VDD; pin 3 (another net) sits between 2 and 4.
    entries = [(None, ("U1", n), ir.pin_xy[("U1", n)], right) for n in ("1", "2", "4")]
    runs = _power_pin_runs(ir, entries)
    assert sorted(len(r) for r in runs) == [1, 2]


def _inst(ref: str, x: float, y: float) -> SymbolInstance:
    return SymbolInstance(part=None, lib_id="Device:R", x=x, y=y, rot=0.0, uuid=ref, ref=ref,
                          value="1k", footprint="")


def test_paper_grows_to_landscape_size_that_holds_content():
    ir = SchematicIR()
    ir.instances.append(_inst("R1", 50.0, 50.0))
    assert _paper_for_ir(ir) == "A4"
    ir.instances.append(_inst("R2", 330.0, 50.0))
    assert _paper_for_ir(ir) == "A3"
    # Content in the title-block corner of an otherwise fitting sheet forces the next size.
    ir2 = SchematicIR()
    ir2.instances.append(_inst("R1", 270.0, 185.0))
    assert _paper_for_ir(ir2) != "A4"


def test_column_height_targets_landscape_layout():
    blocks = [(1, f"m{i}", {}, (0.0, 0.0, 40.0, 40.0)) for i in range(9)]
    h = _column_height(blocks)
    # Nine 40 mm blocks should wrap into ~3-4 columns rather than one 9-high strip.
    assert 40.0 <= h < 9 * 52.7 / 2


# --- Wiring must not create shorts -----------------------------------------------------


def test_wire_bend_never_lands_on_a_foreign_pin():
    ir = SchematicIR()
    # Resistor R3 pins stacked vertically; route from R3.2 to R4.1 must not bend on R3.1.
    ir.pin_xy[("R3", "1")] = (60.96, 35.56)
    ir.pin_xy[("R3", "2")] = (60.96, 40.64)
    ir.pin_xy[("R4", "1")] = (76.2, 35.56)
    ir.body_boxes["R3"] = ("", (59.9, 36.0, 62.0, 40.2))
    ok = _add_ortho_wire(ir, 60.96, 40.64, 76.2, 35.56, sheet="", net="N3")
    pins = set(ir.pin_xy.values())
    for w in ir.wires:
        for end in ((w.x1, w.y1), (w.x2, w.y2)):
            if end in pins:
                assert end in {(60.96, 40.64), (76.2, 35.56)}
    if ok:
        for w in ir.wires:
            assert not segment_crosses_body(ir, w.x1, w.y1, w.x2, w.y2)


def test_segment_crosses_body_is_sheet_aware_and_allows_pin_contact():
    ir = SchematicIR(multi_sheet=True)
    ir.body_boxes["U1"] = ("A", (0.0, 0.0, 10.0, 10.0))
    assert segment_crosses_body(ir, -5, 5, 15, 5)
    assert not segment_crosses_body(ir, -5, 5, 15, 5, sheet="B")
    ir.multi_sheet = False  # one page: every module's bodies are obstacles
    assert segment_crosses_body(ir, -5, 5, 15, 5, sheet="B")
    assert not segment_crosses_body(ir, -5, 5, 0, 5)  # ends on the body edge (a pin)


# --- Quality metric --------------------------------------------------------------------


def test_stub_leaving_a_pin_outward_is_not_a_body_crossing():
    # Pin at local (-3.81, 0) pointing toward the body (+x); symbol at (100, 50), unrotated.
    exits = _pin_exits([(-3.81, 0.0, 0.0)], (100.0, 50.0, 0.0), None)
    assert _leaves_pin(((96.19, 50.0), (93.65, 50.0)), exits)
    assert not _leaves_pin(((96.19, 50.0), (98.0, 50.0)), exits)


@pytest.mark.skipif(not _HAS_DEVICE_LIB, reason="KiCad Device symbol library not installed")
def test_generated_resistor_chain_is_readable_and_short_free(tmp_path: Path, monkeypatch):
    from openhac.compiler.schematic_gen import generate_schematic
    from openhac.core.board import Board
    from openhac.core.circuit import reset_default_circuit
    from openhac.core.net import Net
    from openhac.core.part import Part, Pin

    monkeypatch.setenv("OPENHAC_NO_NETWORK", "1")
    reset_default_circuit()
    from openhac.core.circuit import default_circuit

    def res(ref):
        return Part(ref, "Resistor_SMD:R_0603_1608Metric", {"kicad_symbol": "Device:R"},
                    [Pin("1", "1", "passive"), Pin("2", "2", "passive")], value="1k")

    rs = [res(f"R{i}") for i in range(1, 6)]
    for p in rs:
        default_circuit.add_part(p)
    nets = [Net(f"N{i}") for i in range(1, 5)]
    for i, n in enumerate(nets):
        rs[i]["2"] += n
        rs[i + 1]["1"] += n
    out = tmp_path / "chain.kicad_sch"
    generate_schematic(str(out), Board((20, 20)), circuit=default_circuit)

    q = assess_schematic(out)
    assert q.defects == 0, q.details
    assert q.symbols == 5

    # No wire may join two different nets: walk wire connectivity and map pins onto it.
    root = parse(out.read_text())
    segs = [tuple(xy(p)[:2] for p in children(child(w, "pts"), "xy")) for w in children(root, "wire")]
    labels = {xy(child(lb, "at"))[:2]: lb[1] for lb in children(root, "label")}
    parent: dict = {}

    def find(a):
        while parent.setdefault(a, a) != a:
            a = parent[a]
        return a

    for a, b in segs:
        parent[find(a)] = find(b)
    names_by_group: dict = {}
    for pt, name in labels.items():
        names_by_group.setdefault(find(pt), set()).add(name)
    assert all(len(v) == 1 for v in names_by_group.values()), names_by_group
