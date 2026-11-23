"""Assemblers and fabs are data (profiles), not code paths."""

from __future__ import annotations

import csv
import json

import pytest

from openhac.compiler.assembly_export import (
    AssemblyExportError,
    bundled_assembler_profiles,
    export_assembly_pack,
    load_assembler_profile,
)
from openhac.core.exceptions import OpenHaCError

_BOM_HEADER = ["Reference", "Value", "Manufacturer", "MPN", "Supplier_SKU", "Footprint", "DNP"]


def _bom(tmp_path, rows):
    p = tmp_path / "board.csv"
    with p.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=_BOM_HEADER)
        w.writeheader()
        for r in rows:
            w.writerow(dict(zip(_BOM_HEADER, r)))
    return p


def test_bundled_profiles_and_unknown_name():
    assert {"jlc", "generic"} <= set(bundled_assembler_profiles())
    with pytest.raises(AssemblyExportError, match="unknown assembler 'nope'"):
        load_assembler_profile("nope")


def test_jlc_rotation_offsets_live_in_data():
    from openhac.compiler.export_jlc import load_jlc_rotation_offsets

    assert load_jlc_rotation_offsets() == {
        k: float(v) for k, v in load_assembler_profile("jlc")["rotation_offsets_deg"].items()
    }


def test_generic_profile_groups_by_mpn_and_skips_dnp(tmp_path):
    bom = _bom(tmp_path, [
        ("R2", "10k", "Yageo", "RC0603FR-0710KL", "", "Resistor_SMD:R_0603_1608Metric", "No"),
        ("R10", "10k", "Yageo", "RC0603FR-0710KL", "", "Resistor_SMD:R_0603_1608Metric", "No"),
        ("R1", "10k", "Yageo", "RC0603FR-0710KL", "", "Resistor_SMD:R_0603_1608Metric", "No"),
        ("C1", "100nF", "Murata", "GRM188R71H104KA93D", "", "Capacitor_SMD:C_0603_1608Metric", "Yes"),
    ])
    out = export_assembly_pack(bom, tmp_path / "out", assembler="generic")
    rows = list(csv.DictReader(out["bom"].open()))
    assert rows == [{
        "Designator": "R1,R2,R10", "Quantity": "3", "Value": "10k", "Manufacturer": "Yageo",
        "MPN": "RC0603FR-0710KL", "Footprint": "Resistor_SMD:R_0603_1608Metric", "Supplier SKU": "",
    }]


def test_required_part_numbers_are_not_invented(tmp_path):
    bom = _bom(tmp_path, [("U1", "MCU", "", "", "", "Package_QFP:LQFP-48_7x7mm_P0.5mm", "No")])
    with pytest.raises(AssemblyExportError, match="missing required"):
        export_assembly_pack(bom, tmp_path / "out", assembler="generic")


def test_user_profile_file_defines_a_new_assembler(tmp_path):
    profile = {
        "name": "acme",
        "bom": {"group_by": ["mpn"], "columns": [["Refs", "designators"], ["Part", "mpn"]], "required": ["Part"]},
        "cpl": {"columns": [["Ref", "ref"], ["X", "x"], ["Y", "y"], ["Side", "layer"], ["Rot", "rotation"]],
                "layers": {"top": "T", "bottom": "B"}},
        "rotation_offsets_deg": {"Resistor_SMD:R_0603_1608Metric": 90},
    }
    prof = tmp_path / "acme.json"
    prof.write_text(json.dumps(profile))
    bom = _bom(tmp_path, [("R1", "1k", "Yageo", "RC0603FR-071KL", "", "Resistor_SMD:R_0603_1608Metric", "No")])
    (tmp_path / "board-pos_front.csv").write_text(
        "Ref,Val,Package,PosX,PosY,Rot,Side\nR1,1k,Resistor_SMD:R_0603_1608Metric,10.0,5.0,0,top\n"
    )
    out = export_assembly_pack(bom, tmp_path / "out", assembler=str(prof))
    assert list(csv.DictReader(out["bom"].open())) == [{"Refs": "R1", "Part": "RC0603FR-071KL"}]
    assert list(csv.DictReader(out["cpl"].open())) == [{"Ref": "R1", "X": "10.0", "Y": "5.0", "Side": "T", "Rot": "90"}]


def test_unknown_fab_profile_is_an_error_not_silent_defaults():
    from openhac.compiler.rule_check import _load_fab_profile_data

    with pytest.raises(OpenHaCError, match="Unknown fab profile"):
        _load_fab_profile_data("no_such_fab")


def test_fab_profile_from_user_file(tmp_path):
    from openhac.compiler.rule_check import _load_fab_profile_data

    p = tmp_path / "myfab.json"
    p.write_text(json.dumps({"min_trace_width_mm": 0.09}))
    assert _load_fab_profile_data(str(p))["min_trace_width_mm"] == 0.09


def test_part_class_preference_only_with_that_assembler(tmp_db, monkeypatch):
    from openhac.core.board import Board
    from openhac.core.compile_context import OpenHaCCompileContext, compile_context_reset, compile_context_set

    db_path, db = tmp_db
    for gn, cls in (("R_1k_A", "Extended"), ("R_1k_B", "Basic")):
        db.insert_component({"generic_name": gn, "category": "resistors", "mpn": gn, "kicad_symbol": "Device:R",
                             "kicad_footprint": "Resistor_SMD:R_0603_1608Metric", "jlc_class": cls,
                             "attributes_json": json.dumps({"resistance": 1000})})
    assert db.parametric_search("resistors", value="1k")[0]["generic_name"] == "R_1k_A"  # neutral: by id
    board = Board(size_mm=(10, 10))
    board.assembler = "jlc"
    tok = compile_context_set(OpenHaCCompileContext(board))
    try:
        assert db.parametric_search("resistors", value="1k")[0]["generic_name"] == "R_1k_B"
    finally:
        compile_context_reset(tok)
