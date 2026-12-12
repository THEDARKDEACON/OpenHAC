"""Routed length as KiCad's DRC measures it (tracks, via spans, the straight-line rule in pads).

Expected values were measured with ``kicad-cli pcb drc`` (KiCad 10) on synthetic boards; the
last tests rebuild such boards and compare with KiCad directly when it is installed.
"""

from __future__ import annotations

import math
import shutil

import pytest

from openhac.compiler.length_tune import drc_skew
from openhac.compiler.power_mesh import Copper, Pad, Track, Via
from openhac.compiler.routed_length import net_length
from openhac.compiler.stackup import copper_heights, default_stackup, kicad_default_stackup

FOUR = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
TWO = ("F.Cu", "B.Cu")


def _cu(tracks=(), vias=(), pads=(), z=None) -> Copper:
    return Copper(tracks=list(tracks), vias=list(vias), pads=list(pads),
                  z_mm=z if z is not None else copper_heights(kicad_default_stackup(2, 1.6)))


def _via(net, p, layers=TWO, d=0.6):
    return Via(net, p, 0.3, d, layers)


# -- stackup depths ----------------------------------------------------------------------


def test_via_span_follows_the_declared_stackup():
    # 35 um / 0.2 mm / 35 um / 1.065 mm / 35 um / 0.2 mm / 35 um: KiCad counts F.Cu-In1.Cu as
    # 0.2525, F.Cu-In2.Cu 1.3525 and F.Cu-B.Cu 1.605 mm.
    z = copper_heights(default_stackup(4))
    assert z["In1.Cu"] - z["F.Cu"] == pytest.approx(0.2525)
    assert z["In2.Cu"] - z["F.Cu"] == pytest.approx(1.3525)
    assert z["B.Cu"] - z["F.Cu"] == pytest.approx(1.605)


def test_a_board_without_a_stackup_block_uses_kicads_default_for_its_thickness():
    assert copper_heights(kicad_default_stackup(2, 1.6))["B.Cu"] == pytest.approx(1.58)
    assert copper_heights(kicad_default_stackup(2, 1.0))["B.Cu"] == pytest.approx(0.98)
    z4 = copper_heights(kicad_default_stackup(4, 1.6))
    assert z4["In1.Cu"] == pytest.approx(0.5325) and z4["In2.Cu"] == pytest.approx(1.0475)


# -- vias --------------------------------------------------------------------------------


def test_each_layer_change_adds_the_span_between_the_layers_it_joins():
    z = copper_heights(default_stackup(4))
    v = _via("A", (20.0, 10.0), FOUR)
    to_in1 = _cu([Track("A", "F.Cu", (10, 10), (20, 10), 0.2), Track("A", "In1.Cu", (20, 10), (30, 10), 0.2)], [v], z=z)
    to_b = _cu([Track("A", "F.Cu", (10, 10), (20, 10), 0.2), Track("A", "B.Cu", (20, 10), (30, 10), 0.2)], [v], z=z)
    assert net_length(to_in1, "A").total_mm == pytest.approx(20.2525)  # the through via counts F.Cu-In1.Cu only
    assert net_length(to_b, "A").total_mm == pytest.approx(21.605)


def test_a_via_with_tracks_on_one_layer_adds_nothing():
    cu = _cu([Track("A", "F.Cu", (10, 10), (20, 10), 0.2), Track("A", "F.Cu", (20, 10), (30, 10), 0.2)],
             [_via("A", (20.0, 10.0))])
    assert net_length(cu, "A").total_mm == pytest.approx(20.0)


def test_equal_track_sums_with_different_via_counts_are_not_equal_lengths():
    """The UNO USB pair: track sums matched exactly, DRC found 3.14 mm of skew from two extra vias."""
    def leg(net, y, n_vias):
        step, tracks, vias, layer = 20.0 / (n_vias + 1), [], [], "F.Cu"
        for k in range(n_vias + 1):
            tracks.append(Track(net, layer, (k * step, y), ((k + 1) * step, y), 0.2))
            if k < n_vias:
                vias.append(_via(net, ((k + 1) * step, y)))
                layer = "B.Cu" if layer == "F.Cu" else "F.Cu"
        return tracks, vias

    (tp, vp), (tn, vn) = leg("P", 0.0, 4), leg("N", 5.0, 2)
    cu = _cu(tp + tn, vp + vn)
    p, n = net_length(cu, "P"), net_length(cu, "N")
    assert p.tracks_mm == pytest.approx(n.tracks_mm)
    assert p.total_mm - n.total_mm == pytest.approx(2 * 1.58)


# -- inside pads and vias -------------------------------------------------------------------


PAD_2MM = Pad("U1", "1", "A", (10.0, 10.0), (9.0, 9.0, 11.0, 11.0), ("F.Cu",))


def test_a_dogleg_inside_a_pad_counts_as_the_straight_line_to_where_it_leaves():
    cu = _cu([Track("A", "F.Cu", (10, 10), (10, 9.4), 0.2), Track("A", "F.Cu", (10, 9.4), (30, 9.4), 0.2)],
             pads=[PAD_2MM])
    assert net_length(cu, "A").total_mm == pytest.approx(19.0 + math.hypot(1.0, 0.6), abs=1e-4)  # KiCad: 20.1662


@pytest.mark.parametrize("tracks", [
    [Track("A", "F.Cu", (10, 10), (30, 10), 0.2)],  # straight out of the centre
    [Track("A", "F.Cu", (10.5, 10), (30, 10), 0.2)],  # starts off centre
    [Track("A", "F.Cu", (10, 9.4), (30, 9.4), 0.2)],  # starts off centre, straight
])
def test_a_straight_exit_from_a_pad_counts_as_routed(tracks):
    cu = _cu(tracks, pads=[PAD_2MM])
    assert net_length(cu, "A").total_mm == pytest.approx(sum(math.dist(t.a, t.b) for t in tracks))


def test_a_track_running_through_a_pad_is_not_shortened():
    cu = _cu([Track("A", "F.Cu", (0, 10), (10, 9.4), 0.2), Track("A", "F.Cu", (10, 9.4), (30, 9.4), 0.2)],
             pads=[PAD_2MM])
    assert net_length(cu, "A").in_pad_mm == 0.0


def test_a_stub_inside_a_via_is_replaced_by_the_straight_line():
    # USB_DM on the routed UNO: a 0.23 mm stub inside a 0.7 mm via, then away at 45 degrees.
    # KiCad's DRC counted 0.0274 mm less than the track sum for this via.
    v = _via("DM", (59.025, 32.961), d=0.7)
    cu = _cu([Track("DM", "F.Cu", (59.025, 35.177), (59.025, 32.961), 0.2),
              Track("DM", "B.Cu", (59.025, 32.961), (58.796, 32.961), 0.2),
              Track("DM", "B.Cu", (58.796, 32.961), (53.416, 38.340), 0.2)], [v])
    L = net_length(cu, "DM")
    assert L.in_pad_mm == pytest.approx(0.0274, abs=5e-4)
    assert L.vias_mm == pytest.approx(1.58)


def test_length_is_unchanged_by_moving_rotating_and_renaming():
    base = [Track("A", "F.Cu", (10, 10), (10, 9.4), 0.2), Track("A", "F.Cu", (10, 9.4), (30, 9.4), 0.2),
            Track("A", "B.Cu", (30, 9.4), (30, 20), 0.2)]
    cu = _cu(base, [_via("A", (30.0, 9.4))], [PAD_2MM])

    def move(p):  # rotate 90 degrees about the origin, then shift
        return (-p[1] + 50.0, p[0] - 7.0)

    tracks = [Track("sig_x", t.layer, move(t.a), move(t.b), t.width) for t in base]
    bb = (move((9.0, 11.0))[0], move((9.0, 9.0))[1], move((11.0, 9.0))[0], move((11.0, 11.0))[1])
    pad = Pad("U9", "7", "sig_x", move(PAD_2MM.pos), (min(bb[0], bb[2]), min(bb[1], bb[3]), max(bb[0], bb[2]),
                                                        max(bb[1], bb[3])), ("F.Cu",))
    cu2 = _cu(tracks, [_via("sig_x", move((30.0, 9.4)))], [pad])
    assert net_length(cu2, "sig_x").total_mm == pytest.approx(net_length(cu, "A").total_mm)


# -- KiCad's DRC report --------------------------------------------------------------------


def test_skew_violations_are_read_from_the_drc_report():
    drc = {"violations": [{
        "type": "skew_out_of_range",
        "description": "Skew between tracks out of range (rule 'OpenHaC_skew_USB' max skew 1.0000 mm; actual "
                       "-3.1419 mm; target net length 62.2478 mm (from Net-(U5-D+)); actual 59.1059 mm)",
        "items": [{"description": "Track [Net-(U5-D-)] on B.Cu, length 2.9015 mm"}]}]}
    assert drc_skew(drc) == {"Net-(U5-D-)": (62.2478, "Net-(U5-D+)", 59.1059)}


# -- against KiCad itself ------------------------------------------------------------------

_KICAD = shutil.which("kicad-cli") is not None


def _synthetic_board(tmp_path, *, p_vias: int, n_vias: int, n_extra: float = 0.0):
    """Two 30 mm legs with layer changes, a dogleg into a pad and an outline; a 0.2 mm skew rule."""
    pcbnew = pytest.importorskip("pcbnew")
    b = pcbnew.BOARD()
    fm = pcbnew.FromMM
    nets = {}
    for name in ("P", "N"):
        nets[name] = pcbnew.NETINFO_ITEM(b, name)
        b.Add(nets[name])
    for (x0, y0), (x1, y1) in (((0, 0), (60, 0)), ((60, 0), (60, 30)), ((60, 30), (0, 30)), ((0, 30), (0, 0))):
        e = pcbnew.PCB_SHAPE(b)
        e.SetShape(pcbnew.SHAPE_T_SEGMENT)
        e.SetLayer(pcbnew.Edge_Cuts)
        e.SetStart(pcbnew.VECTOR2I(fm(x0), fm(y0)))
        e.SetEnd(pcbnew.VECTOR2I(fm(x1), fm(y1)))
        b.Add(e)

    def track(net, a, c, layer):
        t = pcbnew.PCB_TRACK(b)
        t.SetNet(nets[net])
        t.SetLayer(layer)
        t.SetWidth(fm(0.2))
        t.SetStart(pcbnew.VECTOR2I(fm(a[0]), fm(a[1])))
        t.SetEnd(pcbnew.VECTOR2I(fm(c[0]), fm(c[1])))
        b.Add(t)

    for net, y, nv, extra in (("P", 8.0, p_vias, 0.0), ("N", 20.0, n_vias, n_extra)):
        fp = pcbnew.FOOTPRINT(b)
        fp.SetPosition(pcbnew.VECTOR2I(fm(10), fm(y)))
        b.Add(fp)
        pad = pcbnew.PAD(fp)
        pad.SetShape(pcbnew.PAD_SHAPE_RECTANGLE)
        pad.SetAttribute(pcbnew.PAD_ATTRIB_SMD)
        pad.SetLayerSet(pad.SMDMask())
        pad.SetSize(pcbnew.VECTOR2I(fm(2), fm(2)))
        pad.SetPosition(pcbnew.VECTOR2I(fm(10), fm(y)))
        pad.SetNumber("1")
        pad.SetNet(nets[net])
        fp.Add(pad)
        track(net, (10, y), (10, y - 0.6), pcbnew.F_Cu)  # dogleg inside the pad
        x, layer, end = 10.0, pcbnew.F_Cu, 40.0 + extra
        step = (end - x) / (nv + 1)
        for k in range(nv + 1):
            track(net, (x, y - 0.6), (x + step, y - 0.6), layer)
            x += step
            if k < nv:
                v = pcbnew.PCB_VIA(b)
                v.SetNet(nets[net])
                v.SetPosition(pcbnew.VECTOR2I(fm(x), fm(y - 0.6)))
                v.SetWidth(fm(0.6))
                v.SetDrill(fm(0.3))
                v.SetLayerPair(pcbnew.F_Cu, pcbnew.B_Cu)
                b.Add(v)
                layer = pcbnew.B_Cu if layer == pcbnew.F_Cu else pcbnew.F_Cu
    pcb = tmp_path / "t.kicad_pcb"
    pcbnew.SaveBoard(str(pcb), b)
    (tmp_path / "t.kicad_pro").write_text("{}")
    (tmp_path / "t.kicad_dru").write_text(
        "(version 1)\n(rule \"OpenHaC_skew_PN\" (condition \"A.NetName == 'P' || A.NetName == 'N'\") "
        "(constraint skew (max 0.2mm)))\n")
    return pcb


@pytest.mark.skipif(not _KICAD, reason="needs KiCad (pcbnew and kicad-cli)")
def test_net_length_agrees_with_kicads_drc(tmp_path):
    from openhac.compiler.length_tune import _drc_json
    from openhac.compiler.power_mesh import extract_copper

    pcb = _synthetic_board(tmp_path, p_vias=3, n_vias=0)
    cu = extract_copper(pcb)
    target, longest, actual = drc_skew(_drc_json(str(pcb)))["N"]
    assert longest == "P"
    assert net_length(cu, "P").total_mm == pytest.approx(target, abs=2e-3)
    assert net_length(cu, "N").total_mm == pytest.approx(actual, abs=2e-3)


class _Pair:
    _length_match_intents: list = []

    def __init__(self, tol):
        self._diff_pairs = [{"name": "PN", "pos": "P", "neg": "N", "length_match_mm": tol}]


@pytest.mark.skipif(not _KICAD, reason="needs KiCad (pcbnew and kicad-cli)")
def test_tuning_makes_up_via_length_until_kicads_drc_passes(tmp_path):
    from openhac.compiler.length_tune import _drc_json, tune_lengths

    pcb = _synthetic_board(tmp_path, p_vias=2, n_vias=0)  # equal track sums, 3.16 mm of via skew
    assert "N" in drc_skew(_drc_json(str(pcb)))
    actions = tune_lengths(str(pcb), _Pair(0.2))
    assert any("N lengthened" in a for a in actions), actions
    assert drc_skew(_drc_json(str(pcb))) == {}


@pytest.mark.skipif(not _KICAD, reason="needs KiCad (pcbnew and kicad-cli)")
def test_tracks_that_differ_by_exactly_the_via_length_are_left_alone(tmp_path):
    from openhac.compiler.length_tune import _drc_json, tune_lengths

    # N has no via but 3.16 mm more track: KiCad sees the pair matched, so nothing is added.
    pcb = _synthetic_board(tmp_path, p_vias=2, n_vias=0, n_extra=3.16)
    assert drc_skew(_drc_json(str(pcb))) == {}
    assert tune_lengths(str(pcb), _Pair(0.2)) == []
