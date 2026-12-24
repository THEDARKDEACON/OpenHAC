"""L4-PLA-007: printed reference labels are readable, and parts' courtyards decide overlap."""

from __future__ import annotations

from pathlib import Path

import pytest

from openhac.compiler.silk_labels import box_gap, boxes_overlap, candidate_centres, free_spans


def test_candidate_positions_never_cover_the_part():
    part = (0.0, 0.0, 4.0, 2.0)
    centres = candidate_centres(part, 1.5, 1.0)
    assert centres[0][1] < 0  # above first
    for x, y in centres:
        assert not boxes_overlap(part, (x - 0.75, y - 0.5, x + 0.75, y + 0.5))


def test_box_gap():
    assert box_gap((0, 0, 1, 1), (4, 5, 6, 7)) == pytest.approx(5.0)
    assert box_gap((0, 0, 2, 2), (1, 1, 3, 3)) == 0.0


def test_free_spans_keep_the_clear_ends_and_drop_stubs():
    assert free_spans(4.0, lambda x: 1.0 <= x <= 2.0) == [(0.0, pytest.approx(0.95)), (pytest.approx(2.05), 4.0)]
    assert free_spans(1.0, lambda x: False) == [(0.0, 1.0)]
    assert free_spans(1.0, lambda x: x > 0.1) == []


pcbnew = pytest.importorskip("pcbnew")
_LIB = Path("/usr/share/kicad/footprints/Resistor_SMD.pretty")
needs_lib = pytest.mark.skipif(not _LIB.is_dir(), reason="KiCad footprint library not installed")


def _pcb(positions, size=(30, 20)):
    pcb = pcbnew.BOARD()
    mm = pcbnew.FromMM
    rect = pcbnew.PCB_SHAPE(pcb, pcbnew.SHAPE_T_RECT)
    rect.SetLayer(pcbnew.Edge_Cuts)
    rect.SetStart(pcbnew.VECTOR2I(0, 0))
    rect.SetEnd(pcbnew.VECTOR2I(mm(size[0]), mm(size[1])))
    pcb.Add(rect)
    for i, (x, y) in enumerate(positions, 1):
        fp = pcbnew.FootprintLoad(str(_LIB), "R_0603_1608Metric")
        fp.SetReference(f"R{i}")
        fp.SetPosition(pcbnew.VECTOR2I(mm(x), mm(y)))
        pcb.Add(fp)
    return pcb


def _label(fp):
    bb = fp.Reference().GetBoundingBox()
    return (bb.GetLeft() / 1e6, bb.GetTop() / 1e6, bb.GetRight() / 1e6, bb.GetBottom() / 1e6)


@needs_lib
def test_labels_clear_pads_each_other_and_the_edge():
    from openhac.compiler.silk_labels import place_reference_labels

    pcb = _pcb([(5, 1.2), (10, 10), (10, 11.6), (10, 13.2)])
    res = place_reference_labels(pcb, pcbnew)
    fps = {f.GetReference(): f for f in pcb.GetFootprints()}
    assert res.placed == 4 and not res.to_fab_layer
    boxes = [_label(f) for f in fps.values()]
    pads = [(b.GetLeft() / 1e6, b.GetTop() / 1e6, b.GetRight() / 1e6, b.GetBottom() / 1e6)
            for f in fps.values() for b in (p.GetBoundingBox() for p in f.Pads())]
    for i, b in enumerate(boxes):
        assert b[0] > 0 and b[1] > 0 and b[2] < 30 and b[3] < 20
        assert not any(boxes_overlap(b, p) for p in pads)
        assert not any(boxes_overlap(b, o) for j, o in enumerate(boxes) if j != i)


@needs_lib
def test_label_with_no_room_moves_to_the_fab_drawing_instead_of_overprinting():
    from openhac.compiler.silk_labels import place_reference_labels

    pcb = _pcb([(1.6, 0.9)], size=(3.2, 1.8))
    assert place_reference_labels(pcb, pcbnew).to_fab_layer == ["R1"]
    assert next(iter(pcb.GetFootprints())).Reference().GetLayer() == pcbnew.F_Fab


@needs_lib
def test_label_text_is_not_an_overlap_but_touching_courtyards_are():
    from openhac.compiler.pcb_fit import _overlapping_parts

    near = _pcb([(5, 10), (5, 11.6)])  # labels cross, courtyards (1.46 mm high) do not
    assert _overlapping_parts(list(near.GetFootprints()), pcbnew, 0.0) == []
    crossed = _pcb([(5, 10), (5, 11.2)])
    assert [sorted(p) for p in _overlapping_parts(list(crossed.GetFootprints()), pcbnew, 0.0)] == [["R1", "R2"]]
