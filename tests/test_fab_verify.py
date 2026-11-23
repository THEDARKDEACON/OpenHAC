"""Can a board be ordered: geometry vs fab profiles, fab files, assembler files (no KiCad needed)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from openhac.compiler.fab_verify import (
    board_geometry,
    board_rule_minimums,
    check_assembly,
    check_fab_capability,
    check_fab_files,
)
from openhac.compiler.pcb_physics import _via_geometry_mm_for_current, fab_via_floor

_PCB = """(kicad_pcb (version 20240108)
  (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts"))
  (segment (start 5 5) (end 20 5) (width 0.2) (layer "F.Cu") (net 1))
  (via (at 20 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "R" (layer "F.Cu") (at 10 10) (attr smd)
    (property "Reference" "R1")
    (pad "1" smd roundrect (at -0.8 0) (size 0.9 1.0) (layers "F.Cu"))
    (pad "2" smd roundrect (at 0.8 0) (size 0.9 1.0) (layers "F.Cu")))
  (footprint "J" (layer "F.Cu") (at 30 20) (attr through_hole)
    (property "Reference" "J1")
    (pad "1" thru_hole circle (at 0 0) (size 1.7 1.7) (drill 1.0) (layers "*.Cu")))
)
"""


@pytest.fixture
def board(tmp_path: Path) -> Path:
    p = tmp_path / "b.kicad_pcb"
    p.write_text(_PCB)
    (tmp_path / "b.kicad_pro").write_text(json.dumps({
        "board": {"design_settings": {"rules": {"min_clearance": 0.15, "min_track_width": 0.15}}},
        "net_settings": {"classes": [{"name": "Default", "clearance": 0.2}]},
    }))
    return p


def test_geometry_is_measured_from_the_board_file(board):
    g = board_geometry(board)
    assert g.copper_layers == ["F.Cu", "B.Cu"]
    assert g.outline == (0.0, 0.0, 40.0, 30.0)
    assert g.min_track_mm == 0.2
    assert (g.min_via_drill_mm, g.min_via_ring_mm) == (0.3, pytest.approx(0.15))
    assert (g.min_pth_drill_mm, g.min_pth_ring_mm) == (1.0, pytest.approx(0.35))
    assert g.holes == 2
    assert g.footprints["R1"]["smd"] and not g.footprints["J1"]["smd"]
    assert g.min_copper_edge_mm == pytest.approx(4.7)  # via at y=5 with radius 0.3


def test_fab_capability_per_profile(board):
    g, rules = board_geometry(board), board_rule_minimums(board.with_suffix(".kicad_pro"))
    assert rules["clearance_mm"] == 0.2
    ok = check_fab_capability(g, rules, {"layers": [2], "min_via_drill_mm": 0.3, "min_trace_clearance_mm": 0.15})
    assert ok.status == "ok"
    fail = check_fab_capability(g, rules, {"min_via_drill_mm": 0.35, "min_annular_ring_mm": 0.2})
    assert fail.status == "fail"
    assert any("via drill" in i for i in fail.issues) and any("annular ring" in i for i in fail.issues)
    assert check_fab_capability(g, rules, {"layers": [4]}).status == "n/a"
    assert "unrouted" in check_fab_capability(g, rules, {}, unconnected=3).issues[0]


def _gerber(path: Path) -> None:
    path.write_text("%FSLAX46Y46*%\n%MOMM*%\nM02*\n")


def test_fab_files_need_every_layer_a_drill_file_and_a_matching_job(board, tmp_path):
    out = tmp_path / "fab"
    out.mkdir()
    for tag in ("F_Cu", "B_Cu", "F_Mask", "B_Mask", "F_Silkscreen", "B_Silkscreen", "Edge_Cuts"):
        _gerber(out / f"b-{tag}.gbr")
    (out / "b-job.gbrjob").write_text(json.dumps({"GeneralSpecs": {"LayerNumber": 2}}))
    g = board_geometry(board)
    assert check_fab_files(out, g).issues == ["2 holes but no Excellon drill file"]
    (out / "b.drl").write_text("M48\n")
    assert check_fab_files(out, g).status == "ok"
    (out / "b-B_Cu.gbr").unlink()
    (out / "b-job.gbrjob").write_text(json.dumps({"GeneralSpecs": {"LayerNumber": 4}}))
    issues = check_fab_files(out, g).issues
    assert "missing Gerber for B.Cu" in issues and any("job says 4" in i for i in issues)


def test_assembly_files_cover_every_part_with_ids_and_on_board_placements(board, tmp_path):
    bom = board.with_suffix(".csv")
    bom.write_text(
        "Reference,Value,Manufacturer,MPN,Supplier_SKU,Footprint,DNP\n"
        "R1,10k,Yageo,RC0603FR-0710KL,C25804,Resistor_SMD:R_0603,No\n"
        "J1,HDR,,,,Connector:Pin,No\n"
    )
    pos = tmp_path / "fab"
    pos.mkdir()
    (pos / "b-pos_front.csv").write_text('Ref,Val,Package,PosX,PosY,Rot,Side\n"R1","10k","R_0603",10.0,-10.0,90.0,top\n')
    (pos / "b-pos_back.csv").write_text("Ref,Val,Package,PosX,PosY,Rot,Side\n")
    g = board_geometry(board)
    res = check_assembly(board, tmp_path / "asm", "generic", g, pos_dir=pos)
    assert res.status == "fail" and res.issues == ["1 parts have no MPN (the assembler cannot source them)"]
    # A placement off the board is reported.
    (pos / "b-pos_front.csv").write_text('Ref,Val,Package,PosX,PosY,Rot,Side\n"R1","10k","R_0603",99.0,-10.0,90.0,top\n')
    res = check_assembly(board, tmp_path / "asm2", "generic", g, pos_dir=pos)
    assert any("outside the board outline: R1" in i for i in res.issues)


def test_via_floor_portable_by_default_and_per_fab():
    class B:
        fab_profile = None

    assert fab_via_floor(B()) == (0.35, 0.15)  # strictest bundled profile: orderable anywhere
    B.fab_profile = "jlc"
    assert fab_via_floor(B()) == (0.3, 0.13)
    dia, drill = _via_geometry_mm_for_current(0.1, (0.35, 0.15))
    assert drill >= 0.35 and (dia - drill) / 2 >= 0.15 - 1e-9
