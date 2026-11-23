"""Engineer-quality schematic conventions: values, supply chains, ladders, root sheet layout."""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from openhac.schematic.ir import SchematicIR
from openhac.schematic.layout import _layout_root_sheets, _wire_power_chains, _wire_power_ladders
from openhac.schematic.values import _parse_token, format_eng


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [(100e-9, "F", "100nF"), (10e-6, "F", "10µF"), (15e-12, "F", "15pF"), (4700, "Ω", "4.7kΩ"),
     (27, "Ω", "27Ω"), (1e6, "Ω", "1MΩ"), (0.1, "Ω", "100mΩ"), (10e-6, "H", "10µH")],
)
def test_format_eng(value, unit, text):
    assert format_eng(value, unit) == text


@pytest.mark.parametrize(
    ("tok", "kind", "value"),
    [("100N", "C", 100e-9), ("10U", "C", 10e-6), ("4u7", "C", 4.7e-6), ("15pF", "C", 15e-12),
     ("4K7", "R", 4700), ("27R", "R", 27), ("120", "R", 120), ("0R1", "R", 0.1), ("1M", "R", 1e6),
     ("120", "C", None), ("MCU", "C", None), ("A", "R", None)],
)
def test_parse_value_tokens(tok, kind, value):
    got = _parse_token(tok, kind)
    assert (got is None) if value is None else got == pytest.approx(value)


def _pin(ref: str, num: str, n_pins: int, sheet: str = ""):
    part = SimpleNamespace(ref=ref, refdes=ref, pins=[object()] * n_pins,
                           fields={"OpenHaC_SchSheet": sheet} if sheet else {})
    return SimpleNamespace(part=part, num=num, number=num)


def test_regulator_output_line_runs_through_its_capacitors():
    ir = SchematicIR()
    vo = _pin("U1", "2", 3)
    c1, c2 = _pin("C1", "1", 2), _pin("C2", "1", 2)
    entries = [
        (vo, ("U1", "2"), (10.16, 20.32), (1, 0)),     # VO faces right
        (c1, ("C1", "1"), (20.32, 20.32), (0, -1)),    # caps' rail pins on the same line, up
        (c2, ("C2", "1"), (30.48, 20.32), (0, -1)),
    ]
    rest = _wire_power_chains(ir, entries, "3V3")
    assert [e[1] for e in rest] == [("C2", "1")]  # only the last cap keeps a rail symbol
    assert {(w.x1, w.x2) for w in ir.wires} == {(10.16, 20.32), (20.32, 30.48)}
    assert [(j.x, j.y) for j in ir.junctions] == [(20.32, 20.32)]


def test_side_by_side_caps_share_one_rail_line():
    ir = SchematicIR()
    caps = [_pin(f"C{i}", "1", 2) for i in range(1, 4)]
    entries = [(c, (c.part.ref, "1"), (10.16 * i, 30.48), (0, -1)) for i, c in enumerate(caps, start=1)]
    far = _pin("C9", "1", 2)
    entries.append((far, ("C9", "1"), (200.0, 30.48), (0, -1)))  # too far: keeps its own symbol
    rest = _wire_power_ladders(ir, entries, "3V3")
    assert sorted(e[1][0] for e in rest) == ["C1", "C9"]
    assert len(ir.wires) == 2 and len(ir.junctions) == 2


def test_root_sheets_face_the_hub_with_aligned_pins():
    specs = [
        ("Mcu", "u1", [(f"GPIO{i}", "bidirectional") for i in range(4)] + [("SCK", "output"), ("MOSI", "output")]),
        ("Headers", "u2", [(f"GPIO{i}", "bidirectional") for i in range(4)]),
        ("Flash", "u3", [("SCK", "input"), ("MOSI", "input")]),
    ]
    boxes = {b.name: b for b in _layout_root_sheets(specs)}
    hub, left, right = boxes["Mcu"], boxes["Headers"], boxes["Flash"]
    assert left.x + left.w < hub.x < hub.x + hub.w < right.x  # hub in the middle
    hub_y = {p.name: (p.y, p.rot) for p in hub.pins}
    for side, box in ((180, left), (0, right)):
        for p in box.pins:
            # The peer pin faces the hub at exactly the same height: one straight wire.
            assert p.rot == (0 if side == 180 else 180)
            assert hub_y[p.name] == (p.y, side)


def test_emitter_writes_junction_dots():
    from openhac.schematic.emit_kicad import _write_sheet_body
    from openhac.schematic.ir import Junction

    ir = SchematicIR()
    ir.junctions.append(Junction(20.32, 20.32))
    buf = io.StringIO()
    _write_sheet_body(buf, ir, file_uuid="00000000-0000-0000-0000-000000000000", extra_power="")
    assert "(junction (at 20.32 20.32)" in buf.getvalue()


def _geom(pins):
    from openhac.schematic.structured import PartGeom

    return PartGeom(object(), (-2.0, -3.0, 2.0, 3.0), [(object(), x, y, d) for x, y, d in pins], "R1", "1k")


def test_resistor_pack_turns_so_its_labels_stack():
    from openhac.schematic.structured import _label_friendly_rotation

    pack = _geom([(x, 5.08, (0, 1)) for x in (-3.81, -1.27, 1.27, 3.81)]
                 + [(x, -5.08, (0, -1)) for x in (-3.81, -1.27, 1.27, 3.81)])
    assert _label_friendly_rotation(pack) == 90.0
    resistor = _geom([(0.0, 3.81, (0, 1)), (0.0, -3.81, (0, -1))])  # one pin per edge
    assert _label_friendly_rotation(resistor) == 0.0
    ic = _geom([(-7.62, 2.54, (-1, 0)), (-7.62, 0.0, (-1, 0)), (0.0, 7.62, (0, 1)), (2.54, 7.62, (0, 1))])
    assert _label_friendly_rotation(ic) == 0.0  # has side pins: leave it to the layout


def test_left_facing_label_is_not_measured_onto_its_own_pin(tmp_path):
    """A right-justified label's flag padding used to point toward the pin it connects to."""
    from openhac.schematic.quality import assess_schematic

    sch = tmp_path / "t.kicad_sch"
    sch.write_text(
        '(kicad_sch (version 20231120) (generator test) (paper "A4")\n'
        '  (lib_symbols (symbol "Device:LED" (symbol "LED_0_1" (polyline (pts (xy -4.572 -2.286) (xy 1.27 1.27))))))\n'
        '  (symbol (lib_id "Device:LED") (at 151.13 86.36 0) (unit 1)\n'
        '    (property "Reference" "D4" (at 151.13 82 0) (effects (font (size 1.27 1.27)) hide))\n'
        '    (property "Value" "LED" (at 151.13 90 0) (effects (font (size 1.27 1.27)) hide)))\n'
        '  (hierarchical_label "RX_LED_K" (shape passive) (at 144.78 86.36 180)\n'
        '    (effects (font (size 1.27 1.27)) (justify right)))\n'
        ')\n'
    )
    q = assess_schematic(sch)
    assert q.text_over_symbols == 0, q.details
