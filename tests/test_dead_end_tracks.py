"""Stubs a router leaves behind are removed; copper that joins something never is."""

from __future__ import annotations

from pathlib import Path

import pytest

pcbnew = pytest.importorskip("pcbnew")
_LIB = Path("/usr/share/kicad/footprints/Resistor_SMD.pretty")
pytestmark = pytest.mark.skipif(not _LIB.is_dir(), reason="KiCad footprint library not installed")


def _mm(v):
    return pcbnew.FromMM(v)


def _board():
    """R1.1 at about (9.2, 10) and R2.1 at about (19.2, 10), both on net A."""
    pcb = pcbnew.BOARD()
    net = pcbnew.NETINFO_ITEM(pcb, "A")
    pcb.Add(net)
    pads = []
    for ref, x in (("R1", 10), ("R2", 20)):
        fp = pcbnew.FootprintLoad(str(_LIB), "R_0603_1608Metric")
        fp.SetReference(ref)
        fp.SetPosition(pcbnew.VECTOR2I(_mm(x), _mm(10)))
        pcb.Add(fp)
        pad = fp.FindPadByNumber("1")
        pad.SetNet(net)
        pads.append(pad.GetPosition())
    return pcb, net, pads


def _track(pcb, net, a, b, layer=None):
    t = pcbnew.PCB_TRACK(pcb)
    t.SetStart(a)
    t.SetEnd(b)
    t.SetLayer(pcbnew.F_Cu if layer is None else layer)
    t.SetWidth(_mm(0.2))
    t.SetNet(net)
    pcb.Add(t)
    return t


def _via(pcb, net, at):
    v = pcbnew.PCB_VIA(pcb)
    v.SetPosition(at)
    v.SetWidth(_mm(0.6))
    v.SetDrill(_mm(0.3))
    v.SetNet(net)
    pcb.Add(v)
    return v


def _clean(pcb):
    from openhac.compiler.pcb_postprocess import remove_dead_end_tracks

    return remove_dead_end_tracks(pcb, pcbnew)


def test_a_complete_route_is_untouched():
    pcb, net, (p1, p2) = _board()
    mid = pcbnew.VECTOR2I((p1.x + p2.x) // 2, _mm(14))
    _track(pcb, net, p1, mid)
    _track(pcb, net, mid, p2)
    assert _clean(pcb) == 0 and len(pcb.GetTracks()) == 2


def test_a_stub_of_several_pieces_goes_and_the_route_stays():
    pcb, net, (p1, p2) = _board()
    _track(pcb, net, p1, p2)
    corner = pcbnew.VECTOR2I(p1.x, _mm(14))
    _track(pcb, net, p1, corner)
    _track(pcb, net, corner, pcbnew.VECTOR2I(_mm(14), _mm(14)))
    assert _clean(pcb) == 2
    (left,) = pcb.GetTracks()
    assert {(left.GetStart().x, left.GetStart().y), (left.GetEnd().x, left.GetEnd().y)} == {(p1.x, p1.y), (p2.x, p2.y)}


def test_a_stub_through_a_via_goes_but_a_lone_via_stays():
    pcb, net, (p1, p2) = _board()
    _track(pcb, net, p1, p2)
    at = pcbnew.VECTOR2I(p1.x, _mm(14))
    _track(pcb, net, p1, at)
    _via(pcb, net, at)
    _track(pcb, net, at, pcbnew.VECTOR2I(_mm(14), _mm(14)), pcbnew.B_Cu)
    lone = pcbnew.VECTOR2I(_mm(25), _mm(15))
    _via(pcb, net, lone)
    assert _clean(pcb) == 3
    assert [(v.GetPosition().x, v.GetPosition().y) for v in pcb.GetTracks() if v.Type() == pcbnew.PCB_VIA_T] == [(lone.x, lone.y)]


def test_locked_copper_is_kept():
    pcb, net, (p1, p2) = _board()
    _track(pcb, net, p1, pcbnew.VECTOR2I(p1.x, _mm(14))).SetLocked(True)
    assert _clean(pcb) == 0
