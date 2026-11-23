"""Regressions for the chain that silently dropped a part from the golden fab board.

1. A fuzzy live lookup was cached with its confidence stripped, so it read back as trusted.
2. ``refresh_from_db`` let that cached row replace explicit ``comp_data``.
3. The new category changed the refdes prefix; grooming and PWR_FLAG injection both made ``U1``.
4. The refdes-keyed IR overwrote one ``U1``; the netlist and PCB lost the part.
5. Nothing compared the PCB against the netlist, so the compile reported success.
"""

from __future__ import annotations

import json
import sqlite3

import pytest

from openhac.core.base import Component
from openhac.core.circuit import DesignContext
from openhac.core.exceptions import IncompleteBoardError, NetlistIntegrityError
from openhac.core.net import Net
from openhac.core.refdes import find_duplicate_refdes, is_virtual_part
from openhac.database.lookup_meta import (
    CONFIDENCE_HIGH,
    CONFIDENCE_LOW,
    LOOKUP_CONFIDENCE_KEY,
    get_lookup_confidence,
)


@pytest.fixture()
def catalog(tmp_path, monkeypatch):
    from openhac.database.db_manager import DatabaseManager, reset_database_managers

    db_path = tmp_path / "catalog.db"
    monkeypatch.setenv("OPENHAC_DB_PATH", str(db_path))
    reset_database_managers()
    yield DatabaseManager(db_path=str(db_path))
    reset_database_managers()


def _explicit_resistor(name: str) -> dict:
    return {
        "generic_name": name,
        "mpn": name,
        "category": "Resistor",
        "kicad_symbol": "Device:R",
        "kicad_footprint": "Resistor_SMD:R_0805_2012Metric",
        "pinout_json": json.dumps(
            [{"num": "1", "name": "1", "type": "passive"}, {"num": "2", "name": "2", "type": "passive"}]
        ),
    }


_POISON_ROW = {
    "generic_name": "R_10k_A",
    "mpn": "FRC0402F1002TS",
    "supplier_sku": "C2906861",
    "category": "live_lookup",
    "kicad_symbol": "Device:Q",
    "kicad_footprint": "Package_TO_SOT_SMD:0402",
    LOOKUP_CONFIDENCE_KEY: CONFIDENCE_LOW,
}


# --- 1. provenance ---------------------------------------------------------------------


def test_jit_confidence_survives_round_trip(catalog):
    catalog.insert_component(dict(_POISON_ROW))
    row = catalog.get_component("R_10k_A")
    assert row["jit_confidence"] == CONFIDENCE_LOW
    assert get_lookup_confidence(row) == CONFIDENCE_LOW


def test_curated_insert_replaces_cached_guess(catalog):
    """generic_name is UNIQUE: a cached guess must not block a later curated sync."""
    catalog.insert_component(dict(_POISON_ROW))
    curated = _explicit_resistor("R_10k_A")
    curated["mpn"] = "RC0805FR-0710KL"
    catalog.insert_component(curated, ignore_duplicate=True)
    row = catalog.get_component("R_10k_A")
    assert row["mpn"] == "RC0805FR-0710KL"
    assert get_lookup_confidence(row) == CONFIDENCE_HIGH


def test_v12_migration_flags_guess_signatures(tmp_path):
    from openhac.database.db_manager import DatabaseManager, reset_database_managers

    db_path = tmp_path / "legacy.db"
    schema = (DatabaseManager.__module__.replace(".", "/").rsplit("/", 1)[0]) + "/schema.sql"
    with sqlite3.connect(db_path) as conn:
        conn.executescript(open(schema).read())
        rows = [  # (generic_name, kicad_symbol, kicad_footprint, category)
            ("Q_GUESS", "Device:Q", "Package_TO_SOT_SMD:SOT-23", "Resistors"),
            ("CHIP_GUESS", "Device:R", "Package_TO_SOT_SMD:0603", "Resistors"),
            ("DEGEN", "jlc2kicad_generated:jlc2kicad_generated", "jlc2kicad_generated:C1", "live_lookup"),
            ("C2040", "jlc2kicad_generated:C2040", "jlc2kicad_generated:C2040", "live_lookup"),
            ("FUZZY", "jlc2kicad_generated:C9", "jlc2kicad_generated:C9", "live_lookup"),
            ("CURATED", "Device:R", "Resistor_SMD:R_0603_1608Metric", "Resistors"),
        ]
        conn.executemany(
            "INSERT INTO components (generic_name, kicad_symbol, kicad_footprint, category, mpn) "
            "VALUES (?,?,?,?,?)",
            [r + (r[0],) for r in rows],
        )
    reset_database_managers()
    DatabaseManager(db_path=str(db_path))
    with sqlite3.connect(db_path) as conn:
        got = dict(conn.execute("SELECT generic_name, jit_confidence FROM components").fetchall())
    reset_database_managers()
    assert got == {
        "Q_GUESS": "low",
        "CHIP_GUESS": "low",
        "DEGEN": "low",
        "C2040": "high",
        "FUZZY": "medium",
        "CURATED": None,
    }


# --- 2. explicit comp_data wins ---------------------------------------------------------


def test_refresh_does_not_override_explicit_comp_data(catalog):
    catalog.insert_component(dict(_POISON_ROW))
    with DesignContext():
        r = Component("R_10k_A", comp_data=_explicit_resistor("R_10k_A"))
        r.refresh_from_db()
        assert r._comp_data["kicad_footprint"] == "Resistor_SMD:R_0805_2012Metric"
        assert r._comp_data["category"] == "Resistor"
        assert r._comp_data.get("supplier_sku") in (None, "")  # not borrowed from another MPN


def test_refresh_fills_only_empty_fields_from_same_mpn(catalog):
    row = _explicit_resistor("R_FILL")
    row["model_3d_local"] = "/models/r0805.step"
    row["kicad_footprint"] = "Resistor_SMD:R_0603_1608Metric"
    catalog.insert_component(row)
    with DesignContext():
        r = Component("R_FILL", comp_data=_explicit_resistor("R_FILL"))
        r.refresh_from_db()
        assert r._comp_data["model_3d_local"] == "/models/r0805.step"
        assert r._comp_data["kicad_footprint"] == "Resistor_SMD:R_0805_2012Metric"


def test_catalog_sourced_comp_data_still_takes_enrichment(catalog):
    catalog.insert_component(_explicit_resistor("R_CAT"))
    with DesignContext():
        r = Component("R_CAT", comp_data=catalog.get_component("R_CAT"))
        catalog.update_component_fields("R_CAT", {"kicad_footprint": "Resistor_SMD:R_1206_3216Metric"})
        r.refresh_from_db()
        assert r._comp_data["kicad_footprint"] == "Resistor_SMD:R_1206_3216Metric"


# --- 3/4. refdes uniqueness and IR integrity --------------------------------------------


def test_elaborate_rejects_duplicate_refdes():
    from openhac.compiler.elaborator import elaborate

    with DesignContext() as ctx:
        a = Component("RA", comp_data=_explicit_resistor("RA"), refdes="R1")
        b = Component("RB", comp_data=_explicit_resistor("RB"), refdes="R1")
        n = Net("N")
        a[1] += n
        b[1] += n
        with pytest.raises(NetlistIntegrityError, match="Duplicate reference designator 'R1'"):
            elaborate(ctx.circuit)


def test_elaborate_rejects_two_nets_with_one_name():
    from openhac.compiler.elaborator import elaborate
    from openhac.core.net import Net as NetCls

    with DesignContext() as ctx:
        a = Component("RA", comp_data=_explicit_resistor("RA"))
        b = Component("RB", comp_data=_explicit_resistor("RB"))
        n1 = NetCls("SIG")
        a[1] += n1
        n2 = object.__new__(NetCls)  # bypass the by-name singleton, as a rename would
        NetCls.__init__(n2, "SIG_TMP")
        n2.name = "SIG"
        b[1] += n2
        with pytest.raises(NetlistIntegrityError, match="named 'SIG'"):
            elaborate(ctx.circuit)


def test_grooming_reconciles_out_of_tree_refdes():
    from openhac.compiler.compile_pipeline import _reconcile_circuit_refdes

    with DesignContext() as ctx:
        tree = Component("RT", comp_data=_explicit_resistor("RT"), refdes="U1")
        flag = Component("PWR_FLAG", pins={"1": ("pwr", "power_out")}, refdes="U1")
        _reconcile_circuit_refdes({tree.part._part_id}, {"U": 1})
        assert tree.part.refdes == "U1"
        assert flag.part.refdes == "U2"
        later = ctx.circuit.auto_generate_refdes("U")
        assert later == "U3"
        assert not find_duplicate_refdes(p.refdes for p in ctx.circuit.parts)


def test_pwr_flag_is_virtual_and_left_out_of_netlist(tmp_path):
    from openhac.compiler.netlist_xml import generate_netlist

    with DesignContext() as ctx:
        r = Component("RV", comp_data=_explicit_resistor("RV"))
        flag = Component("PWR_FLAG", pins={"1": ("pwr", "power_out")})
        vcc = Net("VCC")
        r[1] += vcc
        flag["1"] += vcc
        assert is_virtual_part(flag.part)
        out = generate_netlist(ctx.circuit, tmp_path / "x.net").read_text()
    assert "PWR_FLAG" not in out
    assert f'ref="{r.part.refdes}"' in out


# --- 5. PCB parity ------------------------------------------------------------------------


def _ir_with(refs):
    from openhac.ir.circuit_ir import CircuitIR, ComponentNode

    comps = {
        ref: ComponentNode(fq_path=ref, refdes=ref, mpn="m", value="v", footprint="L:F", virtual=virt, dnp=dnp)
        for ref, virt, dnp in refs
    }
    return CircuitIR(name="t", components=comps)


def test_pcb_parity_reports_missing_parts(tmp_path):
    from openhac.compiler.board_parity import describe_missing, pcb_parity

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (footprint "L:F" (property "Reference" "R1")))')
    cir = _ir_with([("R1", False, False), ("U1", False, False), ("#FLG1", True, False), ("R9", False, True)])
    parity = pcb_parity(cir, pcb)
    assert parity["expected"] == 2  # virtual and DNP parts are not expected on the PCB
    assert parity["missing"] == ["U1"]
    assert "U1" in describe_missing(parity)


def test_completeness_gate_fails_handoff_unless_allowed():
    from types import SimpleNamespace

    from openhac.compiler.compile_pipeline import phase_completeness_gate

    gap = {"expected": 2, "placed": 1, "missing": ["U1"], "missing_detail": {"U1": "MCU"}}
    with pytest.raises(IncompleteBoardError, match="missing 1 of 2"):
        phase_completeness_gate(SimpleNamespace(pcb_parity=gap, allow_incomplete_pcb=False))
    phase_completeness_gate(SimpleNamespace(pcb_parity=gap, allow_incomplete_pcb=True))
    phase_completeness_gate(SimpleNamespace(pcb_parity={}, allow_incomplete_pcb=False))
