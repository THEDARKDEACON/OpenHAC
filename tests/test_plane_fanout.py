"""Plane fanout and fixed-copper keepouts (ADR 0001): vias to inner planes, kept clear."""

from __future__ import annotations

from openhac.compiler.plane_fanout import PadGeo, plan_fanout


def _pad(ref, num, net, x, y, w=0.6, h=0.9, fp=(0.0, 0.0), smd=True):
    return PadGeo(ref, num, net, x, y, (x - w / 2, y - h / 2, x + w / 2, y + h / 2), smd, *fp)


def test_capacitor_pad_gets_a_via_outward_clear_of_other_nets():
    pads = [_pad("C1", "1", "GND", -0.8, 0.0, fp=(0.0, 0.0)), _pad("C1", "2", "3V3", 0.8, 0.0, fp=(0.0, 0.0)),
            _pad("U1", "5", "SDA", -2.4, 0.0, fp=(-5.0, 0.0))]
    placed, left = plan_fanout(pads, {"GND"}, via_d=0.7, clearance=0.2, track_w=0.25)
    assert not left and len(placed) == 1
    vx, vy = placed[0].via
    assert vx < -0.8  # outward, away from the part's centre
    for q in pads[1:]:
        dx = max(q.rect[0] - vx, 0.0, vx - q.rect[2])
        dy = max(q.rect[1] - vy, 0.0, vy - q.rect[3])
        assert (dx * dx + dy * dy) ** 0.5 >= 0.35 + 0.2 - 1e-9


def test_exposed_pad_gets_its_via_in_the_pad():
    ep = _pad("U1", "57", "GND", 10.0, 10.0, w=3.2, h=3.2, fp=(10.0, 10.0))
    placed, _ = plan_fanout([ep], {"GND"}, via_d=0.7, clearance=0.2, track_w=0.25)
    assert placed[0].via == (10.0, 10.0)


def test_boxed_in_pad_is_left_to_the_router_not_forced():
    gnd = _pad("U1", "1", "GND", 0.0, 0.0, w=0.25, h=0.8, fp=(0.0, -3.0))
    walls = [_pad("X", str(i), f"N{i}", x, y, w=1.0, h=1.0) for i, (x, y) in
             enumerate([(1.0, 0.0), (-1.0, 0.0), (0.0, 1.2), (0.0, -1.2), (1.0, 1.2), (-1.0, 1.2), (1.0, -1.2), (-1.0, -1.2)])]
    placed, left = plan_fanout([gnd, *walls], {"GND"}, via_d=0.7, clearance=0.2, track_w=0.25, reach=0.6)
    assert not placed and left == [gnd]


def test_vias_keep_spacing_from_each_other_and_the_outline():
    pads = [_pad("C1", "1", "GND", 1.0, 1.0, fp=(1.8, 1.0)), _pad("C2", "1", "GND", 1.0, 2.0, fp=(1.8, 2.0))]
    placed, _ = plan_fanout(pads, {"GND"}, via_d=0.7, clearance=0.2, track_w=0.25, outline=(0.0, 0.0, 10.0, 10.0))
    (a, b) = (p.via for p in placed)
    assert ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 >= 0.9 - 1e-9
    assert all(0.35 <= v[0] <= 9.65 and 0.35 <= v[1] <= 9.65 for v in (a, b))


def test_fixed_copper_gets_keepouts_on_signal_layers(tmp_path):
    from openhac.compiler.autoroute_cli import keep_fixed_copper_clear

    dsn = tmp_path / "b.dsn"
    dsn.write_text(
        "(pcb b\n  (structure\n"
        "    (layer F.Cu (type signal))\n    (layer In1.Cu (type power))\n    (layer B.Cu (type signal))\n"
        "    (via \"Via[0-3]_700:350_um\")\n"
        "    (rule (width 200) (clearance 210))\n  )\n"
        "  (library (padstack \"Via[0-3]_700:350_um\" (shape (circle F.Cu 700)) (attach off)))\n"
        "  (wiring\n"
        "    (wire (path F.Cu 250  0 0  1000 0)(net GND)(type fix))\n"
        "    (via \"Via[0-3]_700:350_um\"  1000 0 (net GND)(type fix))\n"
        "    (wire (path F.Cu 250  0 5000  1000 5000)(net SDA)(type route))\n"
        "  )\n)\n"
    )
    assert keep_fixed_copper_clear(dsn) == 3  # via on F.Cu and B.Cu, stub on F.Cu; not the routed SDA wire
    text = dsn.read_text()
    assert '(keepout "" (circle F.Cu 1120 1000 0))' in text and "In1.Cu 1120" not in text
    assert '(keepout "" (path F.Cu 670 0 0 1000 0))' in text
    assert text.index("(keepout") > text.index("(layer B.Cu")  # after the layer definitions


def test_thermal_spokes_survive_the_zone_fill():
    """0.2 mm spokes under a 0.25 mm zone minimum were deleted: through-hole pins floated."""
    from types import SimpleNamespace

    from openhac.compiler.pcb_postprocess import thermal_spoke_mm

    pcbnew = SimpleNamespace(ToMM=lambda v: v / 1e6)
    assert thermal_spoke_mm(SimpleNamespace(GetMinThickness=lambda: 250_000), pcbnew) == 0.3
    assert thermal_spoke_mm(SimpleNamespace(GetMinThickness=lambda: 400_000), pcbnew) == 0.48


def test_starved_thermal_pads_are_read_from_kicad_drc():
    from openhac.compiler.pcb_postprocess import starved_thermal_pads

    drc = {"violations": [
        {"type": "starved_thermal", "items": [{"description": "Zone [GND] on F.Cu, priority 0"},
                                              {"description": "Pad 2 [GND] of C6 on F.Cu"}]},
        {"type": "starved_thermal", "items": [{"description": "Zone [GND] on B.Cu, priority 0"},
                                              {"description": "PTH pad 8 [GND] of U1"}]},
        {"type": "clearance", "items": [{"description": "Pad 1 [SDA] of R1 on F.Cu"}]},
    ]}
    assert starved_thermal_pads(drc) == [("C6", "2"), ("U1", "8")]
