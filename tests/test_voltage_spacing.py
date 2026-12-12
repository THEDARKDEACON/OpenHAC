"""Copper spacing follows a net's voltage and its width follows current, and the router, the
copper pours and KiCad's DRC are all given the same numbers."""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from openhac.compiler.hv_checks import extra_spacing_mm, net_working_voltages
from openhac.compiler.pcb_physics import own_net_rules_from_kicad_pro, patch_dsn_ipc_widths, patch_dsn_net_rules
from openhac.compiler.project_gen import _ipc_class_tables, write_kicad_custom_rules
from openhac.core.board import Board
from openhac.core.physics import ipc2221_width_mm, whole_um_up
from openhac.core.safety_tables import clearance_mm_ipc2221, spacing_mm_for_voltage


def _board(currents=None, volts=None):
    b = Board((60, 40))
    for net, amps in (currents or {}).items():
        b.set_net_current(net, amps)
    b.declared_supply_voltages_v = dict(volts or {})
    return b


def _rule_of(b, net):
    classes, nets = _ipc_class_tables(b)
    return classes[nets.get(net, "Default")]


def test_a_high_current_rail_gets_width_not_spacing():
    rule = _rule_of(_board({"VIN": 10.0}, {"VIN": 12.0}), "VIN")
    assert rule["track_width"] > 7.0 and rule["clearance"] == 0.2


def test_a_mains_net_gets_spacing_not_width():
    b = _board(volts={"LIVE": 325.0, "VCC": 5.0})
    live = _rule_of(b, "LIVE")
    assert live["clearance"] == spacing_mm_for_voltage(325.0) >= clearance_mm_ipc2221(325.0)
    assert live["track_width"] == _rule_of(b, "VCC")["track_width"]
    assert _rule_of(b, "VCC")["clearance"] == 0.2  # counter-case: the low-voltage rail beside it


def test_a_high_current_mains_net_keeps_both():
    """The old width rule gave this net some spacing by accident; dropping it must not."""
    rule = _rule_of(_board({"LIVE": 10.0}, {"LIVE": 325.0}), "LIVE")
    assert rule["track_width"] > 7.0 and rule["clearance"] == spacing_mm_for_voltage(325.0)


def test_spacing_does_not_depend_on_the_name_of_the_net():
    assert _rule_of(_board(volts={"N17": 325.0}), "N17")["clearance"] == \
        _rule_of(_board(volts={"AC_LINE": 325.0}), "AC_LINE")["clearance"]


def test_working_voltage_spans_rails_of_opposite_sign():
    v = net_working_voltages(_board(volts={"P": 48.0, "N": -48.0, "VCC": 5.0, "vcc": 5.0}))
    assert v == {"P": 96.0, "N": 96.0, "VCC": 53.0}  # and no net for the lower-case look-up key


def test_only_hazardous_nets_enlarge_obstacles_for_the_placing_passes():
    extra = extra_spacing_mm(_board(volts={"LIVE": 325.0, "V24": 24.0, "V48": 48.0}))
    assert extra == {"LIVE": pytest.approx(spacing_mm_for_voltage(325.0) - 0.2)}


def test_looser_rules_come_first_because_kicad_applies_the_last_match(tmp_path):
    b = _board({"GND": 2.0, "SIG": 0.1, "LIVE": 0.1}, {"LIVE": 325.0})
    classes, _ = _ipc_class_tables(b)
    text = write_kicad_custom_rules(tmp_path / "b.kicad_dru", net_classes=classes, board=b).read_text()
    found = [float(c) for c in re.findall(r"constraint clearance \(min ([\d.]+)mm", text)]
    assert found == sorted(found) and found[-1] == spacing_mm_for_voltage(325.0)


def test_custom_clearance_rules_leave_pours_alone(tmp_path):
    """A custom rule overrides a pour's own 0.5 mm, even downwards."""
    classes, _ = _ipc_class_tables(_board({"GND": 2.0}))
    text = write_kicad_custom_rules(tmp_path / "b.kicad_dru", net_classes=classes).read_text()
    rules = [r for r in text.split("(rule ")[1:] if "constraint clearance" in r]
    assert rules and all("A.Type != 'Zone' && B.Type != 'Zone'" in r for r in rules)
    assert not any("track_width" in r for r in rules)  # widths still bind every track


@pytest.mark.parametrize("amps", [1.0, 1.5, 2.0, 3.3, 10.0])
def test_router_and_drc_are_given_the_same_width(tmp_path, amps):
    w = _rule_of(_board({"V": amps}), "V")["track_width"]
    assert ipc2221_width_mm(amps) <= w < ipc2221_width_mm(amps) + 0.001
    dsn = tmp_path / "b.dsn"
    dsn.write_text("(pcb b\n  (network\n    (net V (pins U1-1))\n    (class kicad_default V\n      (rule\n"
                   "        (width 200)\n        (clearance 200)\n      )\n    )\n  )\n)\n")
    patch_dsn_ipc_widths(dsn, {"V": w})
    m = re.search(r"\(class IPC_\d+um V\s+\(rule\s+\(width (\d+)\)\s+\(clearance (\d+)\)", dsn.read_text())
    assert int(m.group(1)) / 1000 == w and int(m.group(2)) == 200


def test_whole_um_up_leaves_whole_micrometres_alone():
    assert [whole_um_up(x) for x in (0.25, 0.2, 0.5255, 7.1941)] == [0.25, 0.2, 0.526, 7.195]


def test_the_router_is_given_the_voltage_spacing(tmp_path):
    b = _board(volts={"LIVE": 325.0})
    classes, nets = _ipc_class_tables(b)
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"net_settings": {
        "classes": list(classes.values()),
        "netclass_patterns": [{"netclass": c, "pattern": n} for n, c in nets.items()]}}))
    dsn = tmp_path / "b.dsn"
    dsn.write_text("(pcb b\n  (network\n    (net LIVE (pins U1-1)) (net SIG (pins U1-2))\n"
                   "    (class kicad_default LIVE SIG\n      (rule\n        (width 200)\n        (clearance 200)\n"
                   "      )\n    )\n  )\n)\n")
    assert patch_dsn_net_rules(dsn, own_net_rules_from_kicad_pro(pro)) == 1
    blocks = dict(re.findall(r"\(class \S+ (\w+)\s+\(rule\s+\(width \d+\)\s+\(clearance (\d+)\)", dsn.read_text()))
    assert blocks == {"LIVE": str(round(spacing_mm_for_voltage(325.0) * 1000)), "SIG": "200"}


def _two_net_board(pcbnew, path):
    """A pour on GND round one track on LIVE."""
    b = pcbnew.BOARD()
    nets = {n: pcbnew.NETINFO_ITEM(b, n) for n in ("GND", "LIVE")}
    for n in nets.values():
        b.Add(n)

    def v(x, y):
        return pcbnew.VECTOR2I(pcbnew.FromMM(x), pcbnew.FromMM(y))

    edge = pcbnew.PCB_SHAPE(b)
    edge.SetShape(pcbnew.SHAPE_T_RECT)
    edge.SetStart(v(0, 0))
    edge.SetEnd(v(50, 50))
    edge.SetLayer(pcbnew.Edge_Cuts)
    b.Add(edge)
    t = pcbnew.PCB_TRACK(b)
    t.SetStart(v(20, 25))
    t.SetEnd(v(30, 25))
    t.SetWidth(pcbnew.FromMM(0.25))
    t.SetLayer(pcbnew.F_Cu)
    t.SetNet(nets["LIVE"])
    b.Add(t)
    z = pcbnew.ZONE(b)
    z.SetLayer(pcbnew.F_Cu)
    z.SetNet(nets["GND"])
    z.SetLocalClearance(pcbnew.FromMM(0.5))
    z.SetIslandRemovalMode(pcbnew.ISLAND_REMOVAL_MODE_NEVER)
    o = z.Outline()
    o.NewOutline()
    for x, y in ((1, 1), (49, 1), (49, 49), (1, 49)):
        o.Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
    b.Add(z)
    pcbnew.SaveBoard(str(path), b)


def _gap_errors(pcb):
    rep = pcb.with_suffix(".json")
    subprocess.run(["kicad-cli", "pcb", "drc", "--format", "json", "--severity-error", "-o", str(rep), str(pcb)],
                   capture_output=True, check=False)
    return [v for v in json.loads(rep.read_text())["violations"] if v["type"] == "clearance"]


@pytest.mark.skipif(shutil.which("kicad-cli") is None, reason="needs kicad-cli")
def test_pours_keep_the_spacing_even_after_pcbnew_reset_the_project(tmp_path, monkeypatch):
    """Filled against a Default-only project, the microgrid's pours ran 0.5 mm from its mains pads."""
    pcbnew = pytest.importorskip("pcbnew")
    from openhac.compiler.fab_design_settings import fill_copper_zones_file
    from openhac.compiler.project_gen import generate_project_file, restore_kicad_pro_net_settings

    monkeypatch.delenv("OPENHAC_ZONE_FILL", raising=False)
    pcb, pro = tmp_path / "b.kicad_pcb", tmp_path / "b.kicad_pro"
    _two_net_board(pcbnew, pcb)
    generate_project_file(str(pro), board=_board({"GND": 2.0}, {"LIVE": 325.0}))

    def reset():
        data = json.loads(pro.read_text())
        data["net_settings"]["classes"] = data["net_settings"]["classes"][:1]
        data["net_settings"]["netclass_patterns"] = []
        pro.write_text(json.dumps(data))

    reset()
    monkeypatch.setattr("openhac.compiler.project_gen.restore_kicad_pro_net_settings", lambda _p: False)
    assert fill_copper_zones_file(str(pcb)) == 1
    restore_kicad_pro_net_settings(pcb)
    assert _gap_errors(pcb)  # what used to happen: DRC sees it, so the rule itself works

    monkeypatch.undo()
    reset()
    assert fill_copper_zones_file(str(pcb)) == 1
    restore_kicad_pro_net_settings(pcb)
    assert _gap_errors(pcb) == []


def test_fanout_keeps_its_vias_away_from_a_mains_pad():
    from openhac.compiler.plane_fanout import PadGeo, _grow, _rect_dist, plan_fanout

    gnd = PadGeo("R1", "2", "GND", 0, 0, (-0.5, -0.5, 0.5, 0.5), True, 1.0, 0)
    live = PadGeo("J1", "1", "LIVE", -5, 0, (-6, -1, -4, 1), False, -5, 0)
    kw = {"via_d": 0.6, "clearance": 0.2, "track_w": 0.25}
    (near,), _ = plan_fanout([gnd, live], {"GND"}, **kw)
    grown = PadGeo("J1", "1", "LIVE", -5, 0, _grow(live.rect, 3.3), False, -5, 0)
    (far,), _ = plan_fanout([gnd, live, grown], {"GND"}, **kw)
    assert _rect_dist(*near.via, live.rect) - 0.3 < 3.5 <= _rect_dist(*far.via, live.rect) - 0.3


def test_fanout_stubs_clear_other_nets_fanout_vias():
    """The GND pad's nearest spots are taken, so its stub runs on past the VCC via: it used to
    pass 0.025 mm from it."""
    from openhac.compiler.length_tune import _pt_seg
    from openhac.compiler.plane_fanout import PadGeo, plan_fanout

    vcc = PadGeo("A1", "1", "VCC", 0.8, 1.25, (0.5, 0.95, 1.1, 1.55), True, 0.8, 4.0)
    gnd = PadGeo("B1", "1", "GND", 0.0, 0.0, (-0.3, -0.3, 0.3, 0.3), True, -3.0, 0.0)
    wall = PadGeo("C1", "1", "SIG", 1.6, -1.3, (0.3, -2.0, 3.0, -0.55), True, 1.6, -4.0)
    placed, _ = plan_fanout([vcc, gnd, wall], {"VCC", "GND"}, via_d=0.6, clearance=0.2, track_w=0.25)
    via = {f.pad.net: f.via for f in placed}
    assert via["VCC"] == pytest.approx((0.8, 0.45))
    assert "GND" in via  # it finds another way out, rather than giving up
    assert _pt_seg(via["VCC"], (0.0, 0.0), via["GND"]) >= 0.3 + 0.125 + 0.2 - 1e-9


def test_fanout_stays_out_of_keep_out_areas():
    """A GND via of the microgrid landed in the no-copper area of the radio module next to it."""
    pcbnew = pytest.importorskip("pcbnew")
    from openhac.compiler.plane_fanout import PadGeo, _keep_out_test, plan_fanout

    def area(layer, *, vias, tracks):
        b = pcbnew.BOARD()
        z = pcbnew.ZONE(b)
        z.SetIsRuleArea(True)
        z.SetDoNotAllowVias(vias)
        z.SetDoNotAllowTracks(tracks)
        z.SetLayer(layer)
        z.Outline().NewOutline()
        for x, y in ((0.6, -0.6), (3, -0.6), (3, 0.6), (0.6, 0.6)):
            z.Outline().Append(pcbnew.FromMM(x), pcbnew.FromMM(y))
        b.Add(z)
        return b

    gnd = PadGeo("R1", "1", "GND", 0.0, 0.0, (-0.3, -0.3, 0.3, 0.3), True, -3.0, 0.0)
    kw = {"via_d": 0.6, "clearance": 0.2, "track_w": 0.25}

    def spot(board):
        test = _keep_out_test(board, pcbnew, via_d=0.6, track_w=0.25, pad_layer=lambda _p: int(pcbnew.F_Cu))
        placed, _ = plan_fanout([gnd], {"GND"}, kept_out=test, **kw)
        return test, placed[0].via

    free = plan_fanout([gnd], {"GND"}, **kw)[0][0].via
    test, via = spot(area(pcbnew.F_Cu, vias=True, tracks=True))
    assert test(gnd, free) and not test(gnd, via)
    # Counter-cases: an area that allows both, and one that bars tracks on the other side only.
    assert spot(area(pcbnew.F_Cu, vias=False, tracks=False))[1] == free
    assert spot(area(pcbnew.B_Cu, vias=False, tracks=True))[1] == free
