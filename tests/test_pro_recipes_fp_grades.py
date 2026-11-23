"""PRO-040 stdlib recipe smoke + PRO-041 footprint confidence gate."""

from __future__ import annotations

import json


from openhac.compiler.advanced_board_policy import (
    check_footprint_confidence_fab_gate,
    footprint_confidence_for_row,
)
from openhac.core.base import Component, Module
from openhac.core.board import Board
from openhac.database.catalog_coverage import GRADE_COMPILE_READY, GRADE_WAREHOUSE
from openhac.database.pin_policy import two_terminal_pinout
from openhac.stdlib.recipes import (
    RECIPE_PACK_VERSION,
    LdoRailRecipe,
    Rs485PhyRecipe,
    UsbCcStrapsRecipe,
)


def _res_ready() -> dict:
    return {
        "generic_name": "R_5K1_0402",
        "kicad_symbol": "Device:R",
        "kicad_footprint": "Resistor_SMD:R_0402_1005Metric",
        "manufacturer": "Yageo",
        "mpn": "RC0402FR-075K1L",
        "supplier_sku": "C25804",
        "description": "5.1k",
        "category": "resistors",
        "pinout_json": json.dumps(two_terminal_pinout()),
        "model_3d_source": "kicad_lib",
        "model_3d_local": "${KICAD8_3DMODEL_DIR}/Resistor_SMD.3dshapes/R_0402_1005Metric.wrl",
    }


def _cap(gn: str, fp: str) -> dict:
    return {
        "generic_name": gn,
        "kicad_symbol": "Device:C",
        "kicad_footprint": fp,
        "manufacturer": "Murata",
        "mpn": gn,
        "supplier_sku": "C1",
        "description": "",
        "category": "capacitors",
        "voltage_rating": 25.0,
        "pinout_json": json.dumps(two_terminal_pinout()),
        "model_3d_source": "kicad_lib",
        "model_3d_local": "${KICAD8_3DMODEL_DIR}/Capacitor_SMD.3dshapes/C_0805_2012Metric.wrl",
    }


def _ldo_row() -> dict:
    return {
        "generic_name": "LDO_3V3_RECIPE",
        "kicad_symbol": "Regulator_Linear:LDO_xxxx",
        "kicad_footprint": "Package_TO_SOT_SMD:SOT-23",
        "manufacturer": "X",
        "mpn": "LDO33",
        "supplier_sku": "C2",
        "description": "3.3V LDO",
        "category": "voltage_regulators",
        "pinout_json": json.dumps(
            [
                {"num": "1", "name": "IN", "type": "power"},
                {"num": "2", "name": "OUT", "type": "power"},
                {"num": "3", "name": "GND", "type": "power"},
            ]
        ),
        "model_3d_source": "kicad_lib",
        "model_3d_local": "${KICAD8_3DMODEL_DIR}/Package_TO_SOT_SMD.3dshapes/SOT-23.wrl",
        "pinout": [
            {"num": "1", "name": "IN", "type": "power"},
            {"num": "2", "name": "OUT", "type": "power"},
            {"num": "3", "name": "GND", "type": "power"},
        ],
    }


def _rs485_row() -> dict:
    return {
        "generic_name": "MAX3485_RECIPE",
        "kicad_symbol": "Interface_UART:MAX3485",
        "kicad_footprint": "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm",
        "manufacturer": "Maxim",
        "mpn": "MAX3485ESA",
        "supplier_sku": "C3",
        "description": "RS485",
        "category": "transceivers",
        "pinout_json": json.dumps(
            [
                {"num": "1", "name": "RO", "type": "output"},
                {"num": "4", "name": "DI", "type": "input"},
                {"num": "5", "name": "GND", "type": "power"},
                {"num": "6", "name": "A", "type": "bidirectional"},
                {"num": "7", "name": "B", "type": "bidirectional"},
                {"num": "8", "name": "VCC", "type": "power"},
            ]
        ),
        "model_3d_source": "kicad_lib",
        "model_3d_local": "${KICAD8_3DMODEL_DIR}/Package_SO.3dshapes/SOIC-8_3.9x4.9mm_P1.27mm.wrl",
        "pinout": [
            {"num": "1", "name": "RO", "type": "output"},
            {"num": "4", "name": "DI", "type": "input"},
            {"num": "5", "name": "GND", "type": "power"},
            {"num": "6", "name": "A", "type": "bidirectional"},
            {"num": "7", "name": "B", "type": "bidirectional"},
            {"num": "8", "name": "VCC", "type": "power"},
        ],
    }


def test_recipe_pack_version_and_construct():
    assert RECIPE_PACK_VERSION
    ldo = LdoRailRecipe(
        ldo_comp_data=_ldo_row(),
        bulk_comp_data=_cap("C_10UF_0805", "Capacitor_SMD:C_0805_2012Metric"),
        decouple_comp_data=_cap("C_100NF_0603", "Capacitor_SMD:C_0603_1608Metric"),
    )
    assert ldo.RECIPE_ID == "ldo_rail"
    assert len(ldo.components) == 3
    cc = UsbCcStrapsRecipe(r_comp_data=_res_ready())
    assert cc.RECIPE_ID == "usb_cc_straps"
    phy = Rs485PhyRecipe(
        phy_comp_data=_rs485_row(),
        bypass_comp_data=_cap("C_100NF_0603", "Capacitor_SMD:C_0603_1608Metric"),
    )
    assert phy.RECIPE_ID == "rs485_phy"


def test_recipe_boards_offline_compile_skip_layout(tmp_path, tmp_db, monkeypatch):
    """PRO-040: recipe boards compile under OPENHAC_NO_NETWORK=1 with --skip-layout."""
    _, dm = tmp_db

    def _db_row(row: dict) -> dict:
        return {k: v for k, v in row.items() if k != "pinout"}

    stub = {
        "generic_name": "CONN_STUB_01x03",
        "kicad_symbol": "Connector_Generic:Conn_01x03",
        "kicad_footprint": "Connector_PinHeader_2.54mm:PinHeader_1x03_P2.54mm_Vertical",
        "manufacturer": "X",
        "mpn": "HDR3",
        "supplier_sku": "C9",
        "description": "stub",
        "category": "connectors",
        "pinout_json": json.dumps(
            [
                {"num": "1", "name": "1", "type": "passive"},
                {"num": "2", "name": "2", "type": "passive"},
                {"num": "3", "name": "3", "type": "passive"},
            ]
        ),
    }

    for row in (
        _ldo_row(),
        _res_ready(),
        _cap("C_10UF_0805", "Capacitor_SMD:C_0805_2012Metric"),
        _cap("C_100NF_0603", "Capacitor_SMD:C_0603_1608Metric"),
        _rs485_row(),
        stub,
    ):
        dm.insert_component(_db_row(row), ignore_duplicate=True)
    monkeypatch.setattr(Component, "db", dm)
    monkeypatch.setenv("OPENHAC_NO_NETWORK", "1")
    monkeypatch.setenv("OPENHAC_SKIP_LAYOUT", "1")
    monkeypatch.chdir(tmp_path)
    design = tmp_path / "recipe_board.py"
    design.write_text("# pro040\n", encoding="utf-8")

    board = Board(size_mm=(60, 40))
    ldo = LdoRailRecipe(
        ldo_comp_data=_ldo_row(),
        bulk_comp_data=_cap("C_10UF_0805", "Capacitor_SMD:C_0805_2012Metric"),
        decouple_comp_data=_cap("C_100NF_0603", "Capacitor_SMD:C_0603_1608Metric"),
    )
    cc = UsbCcStrapsRecipe(r_comp_data=_res_ready())
    phy = Rs485PhyRecipe(
        phy_comp_data=_rs485_row(),
        bypass_comp_data=_cap("C_100NF_0603", "Capacitor_SMD:C_0603_1608Metric"),
    )
    board.add_module(ldo)
    board.add_module(cc)
    board.add_module(phy)

    class Stubs(Module):
        def __init__(self):
            super().__init__("IoStubs")
            # Close single-ended recipe nets so ERC passes (operator wires these in real boards).
            vin_hdr = self.add(Component("CONN_STUB_01x03", comp_data=stub))
            vin_hdr["1"] += ldo.vin
            vin_hdr["2"] += ldo.gnd
            vin_hdr["3"] += ldo.vout
            usb_hdr = self.add(Component("CONN_STUB_01x03", comp_data=dict(stub)))
            usb_hdr["1"] += cc.cc1
            usb_hdr["2"] += cc.cc2
            usb_hdr["3"] += cc.gnd
            bus_hdr = self.add(Component("CONN_STUB_01x03", comp_data=dict(stub)))
            bus_hdr["1"] += phy.a
            bus_hdr["2"] += phy.b
            bus_hdr["3"] += phy.gnd
            uart_hdr = self.add(Component("CONN_STUB_01x03", comp_data=dict(stub)))
            uart_hdr["1"] += phy.di
            uart_hdr["2"] += phy.ro
            uart_hdr["3"] += phy.vcc

    board.add_module(Stubs())
    board.compile(
        project_name="pro040_recipes",
        generate_bom=True,
        auto_route=False,
        export_schematic=False,
        source_script_path=design,
    )
    assert (tmp_path / "pro040_recipes.openhac-manifest.json").is_file()


def test_pro041_warehouse_fails_when_policy_on():
    wh = {
        "generic_name": "MCU_WAREHOUSE_ONLY",
        "kicad_symbol": "MCU_Module:Generic_MCU",
        "kicad_footprint": "MCU_Module:Generic_MCU",
        "category": "mcu",
        "catalog_tier": "warehouse",
        "pinout_json": '[{"num": "1", "name": "VDD", "type": "power_in"}]',
    }
    assert footprint_confidence_for_row(wh) == GRADE_WAREHOUSE

    class _Leaf(Module):
        def __init__(self):
            super().__init__("Ware")
            self.add(Component("MCU_WAREHOUSE_ONLY", comp_data=wh))

    board = Board(size_mm=(40, 40))
    board.quality_gates = {"require_compile_ready_footprints": True}
    board.add_module(_Leaf())
    msgs = check_footprint_confidence_fab_gate(board)
    assert msgs and "PRO-041" in msgs[0]


def test_pro041_compile_ready_passes_policy(monkeypatch):
    row = _res_ready()
    assert footprint_confidence_for_row(row) == GRADE_COMPILE_READY

    class _Leaf(Module):
        def __init__(self):
            super().__init__("Ok")
            self.add(Component("R_5K1_0402", comp_data=row))

    board = Board(size_mm=(40, 40))
    board.quality_gates = {"require_compile_ready_footprints": True}
    board.add_module(_Leaf())
    assert check_footprint_confidence_fab_gate(board) == []
