"""Copper drawn as graphics (net-tie bars, copper text) is an obstacle to every router."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from openhac.compiler.graphic_copper import SLACK_MM, cut_mm

pcbnew = pytest.importorskip("pcbnew")
_LIB = Path("/usr/share/kicad/footprints")
pytestmark = pytest.mark.skipif(shutil.which("kicad-cli") is None or not (_LIB / "NetTie.pretty").is_dir(),
                                reason="needs KiCad and its footprint library")


def _v(x, y):
    return pcbnew.VECTOR2I(int(pcbnew.FromMM(x)), int(pcbnew.FromMM(y)))


def _board(tmp_path, tie="NetTie-2_SMD_Pad2.0mm", *, back=False, angle=0.0, lib="NetTie"):
    """A net tie (AGND-GND) at (15, 10) on a 30 x 20 mm board, written to disk."""
    b = pcbnew.BOARD()
    edge = pcbnew.PCB_SHAPE(b, pcbnew.SHAPE_T_RECT)
    edge.SetStart(_v(0, 0))
    edge.SetEnd(_v(30, 20))
    edge.SetLayer(pcbnew.Edge_Cuts)
    b.Add(edge)
    nets = {}
    for n in ("AGND", "GND", "SIG"):
        nets[n] = pcbnew.NETINFO_ITEM(b, n)
        b.Add(nets[n])
    fp = pcbnew.FootprintLoad(str(_LIB / f"{lib}.pretty"), tie)
    fp.SetReference("NT1")
    fp.SetPosition(_v(15, 10))
    b.Add(fp)
    if back:
        fp.Flip(_v(15, 10), pcbnew.FLIP_DIRECTION_LEFT_RIGHT)
    fp.SetOrientationDegrees(angle)
    for pad, n in zip(fp.Pads(), ("AGND", "GND")):
        pad.SetNet(nets[n])
    path = tmp_path / "t.kicad_pcb"
    pcbnew.SaveBoard(str(path), b)
    return path


def _inside(p, ring):
    hit = False
    for (x0, y0), (x1, y1) in zip(ring, (*ring[1:], ring[0])):
        if (y0 > p[1]) != (y1 > p[1]) and p[0] < (x1 - x0) * (p[1] - y0) / (y1 - y0) + x0:
            hit = not hit
    return hit


def _convex(ring):
    turns = [(b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
             for a, b, c in zip(ring, (*ring[1:], ring[0]), (*ring[2:], *ring[:2]))]
    return all(t > -1e-9 for t in turns) or all(t < 1e-9 for t in turns)


def test_cut_leaves_room_for_the_pads_own_track_but_never_passes_its_clearance():
    assert cut_mm(1.0, 0.2, 0.21) == pytest.approx(0.1 + 0.21 + SLACK_MM)
    assert cut_mm(0.25, 0.2, 0.21) == pytest.approx(0.1 + 0.21 + SLACK_MM)
    assert cut_mm(0.25, 7.0, 0.21) == pytest.approx(0.46)  # a 10 A net's width: capped


@pytest.mark.parametrize("tie", ["NetTie-2_SMD_Pad2.0mm", "NetTie-2_SMD_Pad0.5mm"])
@pytest.mark.parametrize("back,angle", [(False, 0.0), (True, 30.0)])
def test_net_tie_bar_is_one_convex_piece_between_its_pads(tmp_path, tie, back, angle):
    from openhac.compiler.graphic_copper import graphic_copper

    pcb = pcbnew.LoadBoard(str(_board(tmp_path, tie, back=back, angle=angle)))
    (g,) = graphic_copper(pcb)
    assert (g.ref, g.layer, g.holes) == ("NT1", "B.Cu" if back else "F.Cu", ())
    assert _inside((15.0, 10.0), g.outline)
    assert _convex(g.outline)  # FreeRouting left nets open round a concave one
    for pad in pcb.GetFootprints()[0].Pads():
        assert not _inside(tuple(pcbnew.ToMM(c) for c in (pad.GetPosition().x, pad.GetPosition().y)), g.outline)


def test_everything_left_out_is_within_the_clearance_of_a_pad():
    """The safety property, on footprints of every shape: copper cut away is copper other nets
    are kept off by the pad itself. A wrapped, concave or many-pad shape must not lose more."""
    from openhac.compiler.graphic_copper import _add_shape, _copper_items, _polysets

    clearance = 0.2
    for lib, name in (("NetTie", "NetTie-3_SMD_Pad2.0mm"), ("NetTie", "NetTie-4_SMD_Pad0.5mm"),
                      ("RF_Antenna", "Texas_SWRA117D_2.4GHz_Right"),
                      ("Jumper", "SolderJumper-2_P1.3mm_Bridged_Pad1.0x1.5mm")):
        b = pcbnew.BOARD()
        fp = pcbnew.FootprintLoad(str(_LIB / f"{lib}.pretty"), name)
        b.Add(fp)
        lost: dict = {}
        for _ref, item in _copper_items(b):
            for layer in item.GetLayerSet().CuStack():
                _add_shape(lost.setdefault(layer, pcbnew.SHAPE_POLY_SET()), item, layer, pcbnew)
        assert lost, name
        for _ref, layer, kept in _polysets(b, clearance):
            lost[layer].BooleanSubtract(kept)
        for layer, poly in lost.items():
            for pad in fp.Pads():
                grown = pcbnew.SHAPE_POLY_SET()
                pad.TransformShapeToPolygon(grown, layer, int(pcbnew.FromMM(clearance + 0.006)), 5000,
                                            pcbnew.ERROR_OUTSIDE)
                poly.BooleanSubtract(grown)
            assert poly.Area() / 1e12 < 1e-3, name


def test_copper_text_on_the_board_is_an_obstacle(tmp_path):
    from openhac.compiler.graphic_copper import graphic_copper

    pcb = pcbnew.LoadBoard(str(_board(tmp_path)))
    for layer in (pcbnew.B_Cu, pcbnew.F_SilkS):
        t = pcbnew.PCB_TEXT(pcb)
        t.SetText("REV")
        t.SetPosition(_v(5, 5))
        t.SetLayer(layer)
        pcb.Add(t)
    assert {(g.ref, g.layer) for g in graphic_copper(pcb)} == {("NT1", "F.Cu"), ("", "B.Cu")}


def test_dsn_gets_a_keepout_where_the_bar_is(tmp_path):
    from openhac.compiler.autoroute_cli import export_dsn_with_ipc_widths

    text = export_dsn_with_ipc_widths(_board(tmp_path)).read_text()
    (ring,) = re.findall(r'\(keepout "" \(polygon F\.Cu 0 ([-\d. ]+)\)\)', text)
    n = [float(x) / 1000 for x in ring.split()]
    assert _inside((15.0, -10.0), list(zip(n[::2], n[1::2])))  # DSN y points up


def test_a_board_without_copper_graphics_gets_no_keepout(tmp_path):
    from openhac.compiler.autoroute_cli import export_dsn_with_ipc_widths

    pcb = _board(tmp_path, "R_0603_1608Metric", lib="Resistor_SMD")
    assert "keepout" not in export_dsn_with_ipc_widths(pcb).read_text()


def test_rectangles_cover_the_bar_and_leave_the_pads_reachable(tmp_path):
    from openhac.compiler.graphic_copper import graphic_rects

    rects = [r for _ref, _lay, r in graphic_rects(pcbnew.LoadBoard(str(_board(tmp_path))))]
    for x, y in ((15.0, 10.0), (14.0, 9.05), (16.0, 10.95)):
        assert any(r[0] <= x <= r[2] and r[1] <= y <= r[3] for r in rects)
    assert not any(r[0] < 13.3 or r[2] > 16.7 for r in rects)


def test_meander_tuner_and_fanout_see_the_bar(tmp_path):
    from openhac.compiler.length_tune import Seg, _Tracks, clear_of
    from openhac.compiler.plane_fanout import apply_plane_fanout

    pcb = pcbnew.LoadBoard(str(_board(tmp_path)))
    tr = _Tracks(pcb)
    path = [((15.0, 4.0), (15.0, 16.0))]
    assert not clear_of(path, Seg("SIG", pcbnew.F_Cu, *path[0], 0.2), tr.obstacles, 0.2, None)
    assert clear_of(path, Seg("SIG", pcbnew.B_Cu, *path[0], 0.2), tr.obstacles, 0.2, None)

    class Design:
        _copper_pour_intents = [{"net": "GND", "layer": "In1.Cu"}]

    assert apply_plane_fanout(pcb, pcbnew, Design()) == (1, 0)  # the GND pad still gets its via
    (via,) = [t for t in pcb.GetTracks() if t.GetClass() == "PCB_VIA"]
    assert pcbnew.ToMM(via.GetPosition().x) > 17.0  # outward, not in the bar
