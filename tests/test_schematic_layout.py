"""Schematic emitter layout: stubs on pins, sheet ownership, collisions, spacing."""

from __future__ import annotations

from pathlib import Path

from skidl import Net, Part

from openhac.compiler.schematic_gen import generate_schematic
from openhac.core.board import Board
from openhac.core.base import Module
from openhac.schematic.ir import NetLabel, NoConnect, SchematicIR, SymbolInstance, WireSeg
from openhac.schematic.layout import (
    _COL_PITCH_MM,
    _STUB_MM,
    _add_stub_label,
    _nc_extra_library_pins,
    _separate_colliding_nets,
    _through_wire_hits_foreign,
    build_ir,
    schematic_geometry,
)
from openhac.schematic.util import snap


def test_col_pitch_leaves_room_for_stub():
    assert _COL_PITCH_MM >= 127.0
    assert _STUB_MM == 2.54


def test_fanout_label_sits_on_stub_wire(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    n = Net("THREE")
    for ref in ("R1", "R2", "R3"):
        r = Part("Device", "R", value="1k", ref=ref)
        r[1] += n
    ir = schematic_geometry(__import__("openhac.circuit", fromlist=["get_default_circuit"]).get_default_circuit())["ir"]
    labels = [lb for lb in ir.labels if lb.name == "THREE"]
    assert len(labels) >= 3
    pins = list(ir.pin_xy.values())
    for lb in labels:
        on_pin = any(abs(lb.x - px) < 0.05 and abs(lb.y - py) < 0.05 for px, py in pins)
        assert not on_pin
        assert any(
            w.net == "THREE"
            and abs(w.x2 - lb.x) < 0.05
            and abs(w.y2 - lb.y) < 0.05
            and (abs(w.x1 - w.x2) + abs(w.y1 - w.y2)) > 1.0
            for w in ir.wires
        )


def test_separate_colliding_nets_nudges_different_nets():
    ir = SchematicIR()
    ir.labels = [
        NetLabel("A", 10.0, 10.0, "local"),
        NetLabel("B", 10.0, 10.0, "local"),
    ]
    ir.wires = [
        WireSeg(7.46, 10.0, 10.0, 10.0, net="A"),
        WireSeg(7.46, 10.0, 10.0, 10.0, net="B"),
    ]
    _separate_colliding_nets(ir)
    assert abs(ir.labels[0].x - ir.labels[1].x) + abs(ir.labels[0].y - ir.labels[1].y) >= 2.0
    assert ir.labels[0].name != ir.labels[1].name
    for lb in ir.labels:
        assert any(
            (abs(w.x2 - lb.x) < 0.05 and abs(w.y2 - lb.y) < 0.05)
            or (abs(w.x1 - lb.x) < 0.05 and abs(w.y1 - lb.y) < 0.05)
            for w in ir.wires
            if w.net == lb.name
        )


def test_nc_occupies_point_so_other_net_moves():
    ir = SchematicIR()
    ir.no_connects = [NoConnect(0.0, 0.0)]
    ir.labels = [NetLabel("SIG", 0.0, 0.0, "local")]
    ir.wires = [WireSeg(-2.54, 0.0, 0.0, 0.0, net="SIG")]
    _separate_colliding_nets(ir)
    assert abs(ir.labels[0].x) + abs(ir.labels[0].y) >= 2.0


def test_multisheet_child_keeps_off_pin_labels(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("OPENHAC_SCHEMATIC_MULTI_SHEET", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    shared = Net("N1")

    class MA(Module):
        def __init__(self):
            super().__init__("MOD_A")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += shared

    class MB(Module):
        def __init__(self):
            super().__init__("MOD_B")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += shared

    b = Board((10, 10))
    b.add_module(MA())
    b.add_module(MB())
    out = tmp_path / "t.kicad_sch"
    generate_schematic(str(out), b)
    root = out.read_text(encoding="utf-8")
    assert "(global_label" not in root
    assert "(wire (pts" in root
    assert '(pin "N1"' in root
    a = (tmp_path / "t.MOD_A.kicad_sch").read_text(encoding="utf-8")
    btxt = (tmp_path / "t.MOD_B.kicad_sch").read_text(encoding="utf-8")
    assert "(wire (pts" in a
    assert "(wire (pts" in btxt
    assert 'hierarchical_label "N1"' in a or 'label "N1"' in a
    assert 'hierarchical_label "N1"' in btxt or 'label "N1"' in btxt


def test_power_and_io_modules_use_wide_columns(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENHAC_SCHEMATIC_SINGLE_SHEET", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_PLACE", "columns")  # SSO-035: column pitch escape
    vcc = Net("3V3")
    sig = Net("USB_DP")

    class Ldo(Module):
        def __init__(self):
            super().__init__("Ldo3V3", schematic_flow="power")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += vcc

    class Usb(Module):
        def __init__(self):
            super().__init__("UsbJack", schematic_flow="io")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += sig

    b = Board((10, 10))
    b.add_module(Ldo())
    b.add_module(Usb())
    from openhac.schematic.collect import collect_parts_and_nets

    parts, nets = collect_parts_and_nets(b)
    ir = build_ir(parts, nets, b)
    xs = [inst.x for inst in ir.instances]
    assert max(xs) - min(xs) >= 140.0


def _seg_len(w) -> float:
    return ((w.x1 - w.x2) ** 2 + (w.y1 - w.y2) ** 2) ** 0.5


def test_stub_wires_are_not_degenerate(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    n = Net("THREE")
    for ref in ("R1", "R2", "R3"):
        r = Part("Device", "R", value="1k", ref=ref)
        r[1] += n
    ir = schematic_geometry(__import__("openhac.circuit", fromlist=["get_default_circuit"]).get_default_circuit())["ir"]
    stubs = [w for w in ir.wires if w.net == "THREE"]
    assert stubs
    for w in stubs:
        assert _seg_len(w) >= 1.0


def test_parent_sheet_pins_on_grid_and_joined_safely(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_SCHEMATIC_MULTI_SHEET", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    shared = Net("N1")

    class MA(Module):
        def __init__(self):
            super().__init__("MOD_A")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += shared

    class MB(Module):
        def __init__(self):
            super().__init__("MOD_B")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += shared

    b = Board((10, 10))
    b.add_module(MA())
    b.add_module(MB())
    from openhac.schematic.collect import collect_parts_and_nets

    parts, nets = collect_parts_and_nets(b)
    ir = build_ir(parts, nets, b)
    assert ir.sheets
    for sh in ir.sheets:
        assert abs(sh.x - snap(sh.x)) < 1e-9
        assert abs(sh.y - snap(sh.y)) < 1e-9
        for hp in sh.pins:
            assert abs(hp.x - snap(hp.x)) < 1e-9
            assert abs(hp.y - snap(hp.y)) < 1e-9
    assert not any(lb.kind == "global" for lb in ir.root_labels)
    pin_pts = [(hp.x, hp.y) for sh in ir.sheets for hp in sh.pins if hp.name == "N1"]
    assert len(pin_pts) == 2
    for x, y in pin_pts:
        assert any(
            (abs(w.x1 - x) < 0.05 and abs(w.y1 - y) < 0.05)
            or (abs(w.x2 - x) < 0.05 and abs(w.y2 - y) < 0.05)
            for w in ir.root_wires
        )
    for w in ir.root_wires:
        assert _seg_len(w) >= 1.0
    n1 = [w for w in ir.root_wires if w.net == "N1"]
    assert n1
    # Joined either by one direct wire between facing pins, or by a label on each pin's stub.
    direct = len(n1) == 1 and {(n1[0].x1, n1[0].y1), (n1[0].x2, n1[0].y2)} == set(pin_pts)
    labels = [lb for lb in ir.root_labels if lb.name == "N1"]
    assert direct or len(labels) == 2
    for lb in labels:
        assert any((abs(w.x2 - lb.x) < 0.05 and abs(w.y2 - lb.y) < 0.05) for w in n1)
    # No two root wires of different nets overlap (KiCad would join them).
    for i, a in enumerate(ir.root_wires):
        for b in ir.root_wires[i + 1:]:
            if a.net != b.net and abs(a.y1 - a.y2) < 1e-6 and abs(b.y1 - b.y2) < 1e-6 and abs(a.y1 - b.y1) < 1e-6:
                assert max(min(a.x1, a.x2), min(b.x1, b.x2)) >= min(max(a.x1, a.x2), max(b.x1, b.x2))


def test_child_sheet_geometry_is_local(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_SCHEMATIC_MULTI_SHEET", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    shared = Net("N1")
    vcc = Net("3V3")

    class MA(Module):
        def __init__(self):
            super().__init__("Ldo3V3")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += vcc
            r[2] += shared

    class MB(Module):
        def __init__(self):
            super().__init__("UsbJack")
            r = self.add(Part("Device", "R", value="10k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += vcc
            r[2] += shared

    b = Board((10, 10))
    b.add_module(MA())
    b.add_module(MB())
    from openhac.schematic.collect import collect_parts_and_nets

    parts, nets = collect_parts_and_nets(b)
    ir = build_ir(parts, nets, b)
    assert ir.child_sheets
    from openhac.schematic.layout import _ISO_PAPER_MM

    for child in ir.child_sheets.values():
        # Own page coordinates (not the parent's packed layout), inside that page's frame.
        w, h = next((pw, ph) for name, pw, ph in _ISO_PAPER_MM if name == child.paper)
        xs = [inst.x for inst in child.instances]
        ys = [inst.y for inst in child.instances]
        assert xs and 10.0 < min(xs) and max(xs) < w - 10.0
        assert ys and 10.0 < min(ys) and max(ys) < h - 42.0
    assert not any(hp.name == "3V3" for sh in ir.sheets for hp in sh.pins)
    assert any(hp.name == "N1" for sh in ir.sheets for hp in sh.pins)


def test_through_wire_blocked_when_foreign_pin_on_segment():
    ir = SchematicIR()
    ir.pin_xy = {
        ("U1", "1"): (0.0, 0.0),
        ("U2", "1"): (0.0, 10.16),
        ("U3", "1"): (0.0, 5.08),
    }
    assert _through_wire_hits_foreign(ir, 0.0, 0.0, 0.0, 10.16)
    ir.pin_xy = {
        ("U1", "1"): (0.0, 0.0),
        ("U2", "1"): (0.0, 10.16),
    }
    assert not _through_wire_hits_foreign(ir, 0.0, 0.0, 0.0, 10.16)


def test_nc_extra_library_pins_follow_name_ownership(monkeypatch):
    from openhac.compiler.kicad_sym_pinpos import clear_symbol_pin_cache

    fixture = Path(__file__).resolve().parent / "fixtures" / "kicad_symbols"
    monkeypatch.setenv("OPENHAC_KICAD_SYMBOL_DIRS", str(fixture))
    clear_symbol_pin_cache()

    class _Pin:
        def __init__(self, num, name):
            self.num = num
            self.name = name
            self.net = None

    class _Part:
        def get_pins(self):
            return [_Pin("8", "SDA"), _Pin("10", "VDD")]

    part = _Part()
    ir = SchematicIR()
    inst = SymbolInstance(
        part=part, lib_id="NameShift:Chip", x=0.0, y=0.0, rot=0.0,
        uuid="u", ref="U1", value="Chip", footprint="",
    )
    # Graph SDA@8 → library SDA@9 (-5.08, 0); graph VDD@10 → library VDD@8 (0, 5.08) → world y flip.
    ir.pin_xy = {("U1", "8"): (-5.08, 0.0), ("U1", "10"): (0.0, -5.08)}
    _nc_extra_library_pins(ir, part, inst, None, "NameShift:Chip")
    pts = {(round(nc.x, 2), round(nc.y, 2)) for nc in ir.no_connects}
    assert (5.08, 0.0) in pts  # unused SCL
    assert (0.0, 5.08) in pts  # unused LED
    assert (-5.08, 0.0) not in pts
    assert (0.0, -5.08) not in pts


def test_stubs_follow_pin_rotation_not_long_axis():
    """Top-of-body right pins must stub right, not vertically down the pin column.

    A right-side pin has KiCad angle 180 (it points from its connection point toward the
    body on its left); the stub goes the other way, outward.
    """
    ir = SchematicIR()
    ir.pin_rot[("U1", "1")] = 180.0
    ir.pin_rot[("U1", "2")] = 180.0
    _add_stub_label(
        ir, sheet="M", ref="U1", wx=15.24, wy=0.0, ox=0.0, oy=40.0,
        name="TX", pin_num_s="1",
    )
    _add_stub_label(
        ir, sheet="M", ref="U1", wx=15.24, wy=2.54, ox=0.0, oy=40.0,
        name="RX", pin_num_s="2",
    )
    assert len(ir.wires) == 2
    for w in ir.wires:
        assert abs(w.y1 - w.y2) < 0.01
        assert w.x2 > w.x1
    ends = {(round(w.x2, 2), round(w.y2, 2)) for w in ir.wires}
    assert (round(ir.wires[0].x2, 2), round(ir.wires[0].y1, 2)) in ends
    # Distinct nets must not share an endpoint (KiCad T-join).
    a, b = ir.wires
    assert not (
        (abs(a.x2 - b.x1) < 0.05 and abs(a.y2 - b.y1) < 0.05)
        or (abs(a.x2 - b.x2) < 0.05 and abs(a.y2 - b.y2) < 0.05)
        or (abs(a.x1 - b.x1) < 0.05 and abs(a.y1 - b.y1) < 0.05)
    )


def test_schematic_sheet_constructor_groups_modules(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_SCHEMATIC_MULTI_SHEET", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    shared = Net("CAN_H")

    class Phy(Module):
        def __init__(self):
            super().__init__("CanPhy", schematic_sheet="CAN")
            r = self.add(Part("Device", "R", value="1k", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += shared

    class Term(Module):
        def __init__(self):
            super().__init__("CanTerm")
            r = self.add(Part("Device", "R", value="120", footprint="Resistor_SMD:R_0603_1608Metric"))
            r[1] += shared

    b = Board((10, 10))
    phy, term = Phy(), Term()
    b.add_module(phy)
    b.add_module(term)
    b.set_schematic_sheet("CAN", phy, term)
    out = tmp_path / "grouped.kicad_sch"
    generate_schematic(str(out), b)
    assert (tmp_path / "grouped.CAN.kicad_sch").is_file()
    assert not (tmp_path / "grouped.CanPhy.kicad_sch").is_file()
    assert not (tmp_path / "grouped.CanTerm.kicad_sch").is_file()
    text = (tmp_path / "grouped.CAN.kicad_sch").read_text(encoding="utf-8")
    assert text.count('(lib_id "Device:R")') == 2


def test_instance_reference_uses_part_ref_not_library_placeholder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    n = Net("N")
    r = Part("Device", "R", value="120", ref="R12")
    r[1] += n
    out = tmp_path / "ref.kicad_sch"
    generate_schematic(str(out), Board(size_mm=(10, 10)))
    text = out.read_text(encoding="utf-8")
    assert '(property "Reference" "R12"' in text
    assert '(property "Reference" "R12" (id 0)' not in text


def _affinity_fixture_parts():
    """IC + local passives sharing signal nets (SSO-034 / SSO-036)."""
    from openhac.core.base import Module

    class Core(Module):
        def __init__(self):
            super().__init__("Core")
            self.u = self.add(Part("Device", "R", value="IC", ref="U1"))  # stand-in body
            self.r1 = self.add(Part("Device", "R", value="10k", ref="R1"))
            self.r2 = self.add(Part("Device", "R", value="10k", ref="R2"))
            self.c1 = self.add(Part("Device", "R", value="100n", ref="C1"))
            sig = Net("SIG")
            boot = Net("BOOT")
            gnd = Net("GND")
            # Pretend pin 1/2 as signal mates; GND is power-ish for util.
            self.u[1] += sig
            self.r1[1] += sig
            self.r1[2] += gnd
            self.u[2] += boot
            self.r2[1] += boot
            self.r2[2] += gnd
            self.c1[1] += sig
            self.c1[2] += gnd

    m = Core()
    return [m.u, m.r1, m.r2, m.c1]


def test_sso034_affinity_packs_signal_mates_closer_than_columns(monkeypatch):
    """SSO-034 / SSO-036: affinity mean signal-pair distance < columns."""
    monkeypatch.setenv("OPENHAC_DETERMINISTIC", "1")
    from openhac.schematic.place import (
        mean_signal_pair_distance,
        place_affinity,
        place_columns,
    )

    parts = _affinity_fixture_parts()
    pos_a, _ = place_affinity(parts, resolver=None, board=None)
    pos_c, _ = place_columns(parts, resolver=None, board=None)
    da = mean_signal_pair_distance(pos_a, parts)
    dc = mean_signal_pair_distance(pos_c, parts)
    assert da > 0 and dc > 0
    assert da < dc, f"affinity {da:.2f} should be < columns {dc:.2f}"


def test_sso033_affinity_instances_on_a4(monkeypatch):
    """SSO-033: affinity place keeps estimated bboxes inside A4."""
    monkeypatch.setenv("OPENHAC_DETERMINISTIC", "1")
    from openhac.schematic.place import (
        _part_cell_size,
        instance_bboxes_outside_paper,
        place_affinity,
    )

    parts = _affinity_fixture_parts()
    # Add more modules so columns would sprawl; affinity should stay compact.
    extras = []
    for i in range(6):
        r = Part("Device", "R", value="1k", ref=f"R1{i}")
        extras.append(r)
    all_parts = parts + extras
    pos, _ = place_affinity(all_parts, resolver=None, board=None)
    sizes = {p: _part_cell_size(p) for p in all_parts}
    bad = instance_bboxes_outside_paper(pos, sizes, paper="A4")
    assert not bad, f"off-sheet: {[str(getattr(p, 'ref', p)) for p in bad]}"


def test_sso035_columns_escape_env(monkeypatch):
    from openhac.schematic.place import assign_positions, schematic_place_mode

    monkeypatch.setenv("OPENHAC_SCHEMATIC_PLACE", "columns")
    assert schematic_place_mode() == "columns"
    parts = _affinity_fixture_parts()
    pos, rot = assign_positions(parts, resolver=None, board=None)
    assert len(pos) == len(parts)
    assert len(rot) == len(parts)


def test_sso034_affinity_deterministic(monkeypatch):
    monkeypatch.setenv("OPENHAC_DETERMINISTIC", "1")
    monkeypatch.delenv("OPENHAC_SCHEMATIC_PLACE", raising=False)
    from openhac.schematic.place import place_affinity

    parts = _affinity_fixture_parts()
    a1, _ = place_affinity(parts, resolver=None)
    a2, _ = place_affinity(parts, resolver=None)
    for p in parts:
        assert a1[p] == a2[p]


def test_sso023_passive_local_wire_clears_r_label(tmp_path, monkeypatch):
    """SSO-023: nearby R on fanout≥3 signal gets a wire to U; R label dropped."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENHAC_DETERMINISTIC", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_PLACE", "affinity")
    monkeypatch.delenv("OPENHAC_SCHEMATIC_PASSIVE_WIRES", raising=False)

    class Core(Module):
        def __init__(self):
            super().__init__("Core")
            self.u = self.add(Part("Device", "R", value="IC", ref="U1"))
            self.r1 = self.add(Part("Device", "R", value="10k", ref="R1"))
            self.r2 = self.add(Part("Device", "R", value="10k", ref="R2"))
            sig = Net("SIG")
            self.u[1] += sig
            self.r1[1] += sig
            self.r2[1] += sig

    b = Board((50, 50))
    b.add_module(Core())
    from openhac.schematic.collect import collect_parts_and_nets

    parts, nets = collect_parts_and_nets(b)
    ir = build_ir(parts, nets, b)
    sig_wires = [w for w in ir.wires if w.net == "SIG" and abs(w.x1 - w.x2) + abs(w.y1 - w.y2) > 3.0]
    assert sig_wires, "expected local wire(s) on SIG beyond stubs"
    r_labels = [lb for lb in ir.labels if lb.name == "SIG" and lb.owner_ref in ("R1", "R2")]
    assert len(r_labels) < 2, "at least one nearby R stub label should clear after local wire"
    u_labels = [lb for lb in ir.labels if lb.name == "SIG" and lb.owner_ref == "U1"]
    assert u_labels, "U1 keeps SSO-022 label on fanout≥3"


def test_sso023_passive_wires_kill_switch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENHAC_DETERMINISTIC", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_PASSIVE_WIRES", "0")

    class Core(Module):
        def __init__(self):
            super().__init__("Core")
            self.u = self.add(Part("Device", "R", value="IC", ref="U1"))
            self.r1 = self.add(Part("Device", "R", value="10k", ref="R1"))
            self.r2 = self.add(Part("Device", "R", value="10k", ref="R2"))
            sig = Net("SIG")
            self.u[1] += sig
            self.r1[1] += sig
            self.r2[1] += sig

    b = Board((50, 50))
    b.add_module(Core())
    from openhac.schematic.collect import collect_parts_and_nets

    parts, nets = collect_parts_and_nets(b)
    ir = build_ir(parts, nets, b)
    labels = [lb for lb in ir.labels if lb.name == "SIG"]
    assert len(labels) >= 3
    long_wires = [
        w for w in ir.wires
        if w.net == "SIG" and abs(w.x1 - w.x2) + abs(w.y1 - w.y2) > 5.0
    ]
    assert not long_wires


def test_sso023_decoupling_wires_to_ic(tmp_path, monkeypatch):
    """SSO-023: C on 3V3/GND near U gets ortho wires toward IC power pins."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENHAC_DETERMINISTIC", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    monkeypatch.setenv("OPENHAC_SCHEMATIC_PLACE", "affinity")
    monkeypatch.delenv("OPENHAC_SCHEMATIC_PASSIVE_WIRES", raising=False)

    class Core(Module):
        def __init__(self):
            super().__init__("Core")
            self.u = self.add(Part("Device", "R", value="IC", ref="U1"))
            self.c1 = self.add(Part("Device", "C", value="100n", ref="C1"))
            vcc, gnd = Net("3V3"), Net("GND")
            self.u[1] += vcc
            self.u[2] += gnd
            self.c1[1] += vcc
            self.c1[2] += gnd

    b = Board((50, 50))
    b.add_module(Core())
    from openhac.schematic.collect import collect_parts_and_nets

    parts, nets = collect_parts_and_nets(b)
    ir = build_ir(parts, nets, b)
    power_wires = [w for w in ir.wires if w.net in ("3V3", "GND")]
    assert power_wires, "expected decoupling wire(s) on 3V3 and/or GND"


def test_right_edge_sheet_pin_is_written_with_angle_zero(tmp_path):
    """Angle 0 is a real value: it was turned into 180 and KiCad moved the pin to the left edge."""
    import io

    from openhac.schematic.emit_kicad import _write_sheet_body
    from openhac.schematic.ir import HierPin, SchematicIR, SheetBox

    ir = SchematicIR()
    ir.sheets.append(SheetBox("A", "x.A.kicad_sch", "00000000-0000-0000-0000-000000000001", 50.8, 50.8, 50.8, 25.4,
                              pins=[HierPin("OUT", "output", 101.6, 60.96, rot=0),
                                    HierPin("IN", "input", 50.8, 60.96, rot=180)]))
    buf = io.StringIO()
    _write_sheet_body(buf, ir, file_uuid="00000000-0000-0000-0000-000000000000", extra_power="")
    text = buf.getvalue()
    assert '(pin "OUT" output (at 101.6 60.96 0)' in text
    assert '(pin "IN" input (at 50.8 60.96 180)' in text
