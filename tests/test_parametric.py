"""Parametric SwitchingRegulator: IC from the catalog, external parts sized and placed."""

from __future__ import annotations

import json

import pytest

from openhac.core.board import Board
from openhac.core.compile_context import OpenHaCCompileContext, compile_context_reset, compile_context_set
from openhac.core.pin_roles import PinRoleError
from openhac.stdlib.power import SwitchingRegulator

# TPS54302 (TI datasheet): 1 GND, 2 SW, 3 VIN, 4 FB, 5 EN, 6 BOOT; VFB 0.596 V; 400 kHz.
_TPS54302 = {
    "generic_name": "TPS54302DDCR",
    "category": "Power Management",
    "description": "4.5-28V 3A synchronous buck converter",
    "manufacturer": "Texas Instruments",
    "mpn": "TPS54302DDCR",
    "package": "SOT-23-6",
    "kicad_symbol": "Regulator_Switching:TPS54302",
    "kicad_footprint": "Package_TO_SOT_SMD:SOT-23-6",
    "attributes_json": json.dumps({"v_fb": "0.596V", "fsw_hz": 400000}),
    "pinout_json": json.dumps([
        {"num": "1", "name": "GND", "type": "power_in"},
        {"num": "2", "name": "SW", "type": "power_out"},
        {"num": "3", "name": "VIN", "type": "power_in"},
        {"num": "4", "name": "FB", "type": "input"},
        {"num": "5", "name": "EN", "type": "input"},
        {"num": "6", "name": "BOOT", "type": "passive"},
    ]),
}

_TWO_PIN = json.dumps([{"num": "1", "name": "1", "type": "passive"}, {"num": "2", "name": "2", "type": "passive"}])


def _passive(gn, cat, symbol, footprint, **extra):
    return {"generic_name": gn, "category": cat, "mpn": gn, "kicad_symbol": symbol,
            "kicad_footprint": footprint, "pinout_json": _TWO_PIN, **extra}


@pytest.fixture()
def catalog(tmp_db, monkeypatch):
    db_path, db = tmp_db
    monkeypatch.setenv("OPENHAC_DB_PATH", db_path)
    db.insert_component(dict(_TPS54302))
    cap = ("capacitors", "Device:C", "Capacitor_SMD:C_0805_2012Metric")
    for gn, farads, volts in (("C_10uF_0805_35V", "10uF", 35.0), ("C_100nF_0603_50V", "100nF", 50.0),
                              ("C_47uF_1206_10V", "47uF", 10.0)):
        db.insert_component(_passive(gn, *cap, voltage_rating=volts,
                                     attributes_json=json.dumps({"capacitance": farads})))
    db.insert_component(_passive("L_10uH_5040", "inductors", "Device:L", "Inductor_SMD:L_Bourns_SRN6045TA",
                                 attributes_json=json.dumps({"inductance": "10uH", "i_sat": "4.5A"})))
    res = ("resistors", "Device:R", "Resistor_SMD:R_0805_2012Metric")
    for ohms in ("100k", "13k3", "10k", "1k", "73.2k", "11k", "12k", "75k", "82k", "90.9k", "12.4k"):
        db.insert_component(_passive(f"R_{ohms}_0805", *res,
                                     attributes_json=json.dumps({"resistance": ohms})))
    return db


def _resolve(**kw):
    board = Board(size_mm=(50, 50))
    tok = compile_context_set(OpenHaCCompileContext(board))
    try:
        reg = SwitchingRegulator("Main_Power", v_in_nominal=12.0, v_out=5.0, current_min=3.0,
                                 mpn="TPS54302DDCR", **kw)
        board.add_module(reg)
        assert len(reg.components) == 0, "nothing is instantiated before resolve()"
        reg.resolve()
        reg.resolve()  # idempotent
        return reg
    finally:
        compile_context_reset(tok)


def _all_parts(module):
    out = []
    for c in module.components:
        if hasattr(c, "components"):
            out.extend(_all_parts(c))
        else:
            out.append(c)
    return out


def test_buck_is_built_from_catalog_parts_and_wired_by_role(catalog):
    reg = _resolve(c_in="10uF", c_boot="100nF", enable="vin", l_value="10uH", c_out="47uF")
    parts = {c.generic_name: c for c in _all_parts(reg)}
    assert "TPS54302DDCR" in parts
    ic = parts["TPS54302DDCR"]
    assert ic.part.footprint == "Package_TO_SOT_SMD:SOT-23-6"  # real footprint, not "category:name"
    sw = ic.part["2"].net
    ind = parts["L_10uH_5040"]
    assert sw is not None and sw in (ind.part["1"].net, ind.part["2"].net), "inductor on the SW pin"
    assert ic.part["5"].net is ic.part["3"].net, "EN tied to VIN when enable='vin'"
    boot_cap = parts["C_100nF_0603_50V"]
    assert {boot_cap.part["1"].net, boot_cap.part["2"].net} == {ic.part["6"].net, sw}
    fb = ic.part["4"].net
    assert fb is not reg.vout_net, "FB goes through a divider, not straight to VOUT"
    assert sum(1 for n in parts if n.startswith("R_")) >= 1


def test_divider_sets_the_output_voltage(catalog):
    reg = _resolve(c_in="10uF", c_boot="100nF", enable="vin", l_value="10uH", c_out="47uF")
    rs = [c for c in _all_parts(reg) if c.generic_name.startswith("R_")]
    fb_net = next(c for c in _all_parts(reg) if c.generic_name == "TPS54302DDCR").part["4"].net
    top = next(r for r in rs if reg.vout_net in (r.part["1"].net, r.part["2"].net))
    bot = next(r for r in rs if r is not top)
    from openhac.util.units import parse_eng_value

    r1 = parse_eng_value(top.generic_name.split("_")[1])
    r2 = parse_eng_value(bot.generic_name.split("_")[1])
    assert fb_net in (top.part["1"].net, top.part["2"].net)
    assert 5.0 * r2 / (r1 + r2) == pytest.approx(0.596, rel=0.02)


def test_buck_refuses_missing_design_inputs(catalog):
    with pytest.raises(ValueError, match="c_in"):
        _resolve(c_boot="100nF", enable="vin", l_value="10uH", c_out="47uF")
    with pytest.raises(PinRoleError, match="enable"):
        _resolve(c_in="10uF", c_boot="100nF", l_value="10uH", c_out="47uF")
