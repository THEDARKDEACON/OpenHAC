"""Catalog electrical parameters: raw supplier strings with conditions, families, lookup."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from openhac.database import electrical_params as ep
from openhac.database.electrical_params import (
    best_row,
    canonical_family,
    catalog_row_for_mpn,
    params_from_row,
    parse_spec,
)


@pytest.mark.parametrize(
    ("text", "value", "unit", "conds"),
    [
        ("8.5mΩ@4.5V,20A", 8.5e-3, "ohm", ((4.5, "V"), (20.0, "A"))),
        ("1.1V@1A", 1.1, "V", ((1.0, "A"),)),
        ("5uA@1kV", 5e-6, "A", ((1000.0, "V"),)),
        ("70dB@(120Hz)", 70.0, "dB", ((120.0, "Hz"),)),
        ("1.7V@(40mA)", 1.7, "V", ((0.04, "A"),)),
        ("100mW", 0.1, "W", ()),
        ("10MΩ", 10e6, "ohm", ()),
        ("64KB", 65536.0, "B", ()),
        ("22.5nC@4.5V", 22.5e-9, "C", ((4.5, "V"),)),
    ],
)
def test_parse_spec_values_units_and_conditions(text, value, unit, conds):
    v, u, c, _lo, _hi = parse_spec(text)
    assert v == pytest.approx(value) and u == unit
    assert [(pytest.approx(a), b) for a, b in c] == list(conds)


def test_parse_spec_ranges_and_blanks():
    v, u, _c, lo, hi = parse_spec("1.6V~2.6V")
    assert (lo, hi, u) == (1.6, 2.6, "V") and v == pytest.approx(2.1)
    assert parse_spec("-") is None and parse_spec("") is None


@pytest.mark.parametrize(
    ("category", "symbol", "family"),
    [
        ("Chip Resistor - Surface Mount", "", "resistor"),
        ("resistors", "", "resistor"),
        ("Multilayer Ceramic Capacitors MLCC - SMD/SMT", "", "capacitor"),
        ("Voltage Regulators - Linear, Low Drop Out (LDO) Regulators", "", "regulator_linear"),
        ("Switching Voltage Regulators", "", "regulator_switching"),
        ("Schottky Diodes", "", "diode"),
        ("", "Device:Crystal_GND24", "crystal"),
        ("", "Device:C_Small", "capacitor"),
        ("", "Device:LED", "led"),
        ("unknown", "", "other"),
    ],
)
def test_canonical_family(category, symbol, family):
    assert canonical_family(category, symbol) == family


def _row(raw: dict, **typed) -> dict:
    return {"attributes_json": json.dumps({**typed, "attributes": json.dumps(raw)})}


def test_raw_strings_win_over_unreliable_typed_fields():
    row = _row(
        {"Resistance": "10kΩ", "Power(Watts)": "100mW", "Tolerance": "±1%"},
        resistance=10000, power_watts=100, tolerance_fraction=0.01,
    )
    p = params_from_row(row)
    assert p["power"].value == pytest.approx(0.1)  # typed said 100 (it was mW)
    assert p["tolerance"].value == pytest.approx(0.01)
    assert p["power"].source.startswith("raw:")


def test_mosfet_and_diode_keep_test_conditions():
    mos = params_from_row(_row({
        "Type": "1 N-channel", "Drain Source On Resistance (RDS(on)@Vgs,Id)": "8.5mΩ@4.5V,20A",
        "Gate Threshold Voltage (Vgs(th)@Id)": "1.2V@250uA",
    }))
    assert mos["channel"].value == "N"
    assert mos["rds_on"].condition("V") == pytest.approx(4.5)
    assert mos["vth"].condition("A") == pytest.approx(250e-6)
    dio = params_from_row(_row({"Forward Voltage (Vf@If)": "1.1V@1A", "Reverse Leakage Current": "5uA@1kV"},
                               reverse_leakage_current=5))
    assert dio["vf"].condition("A") == pytest.approx(1.0)
    assert dio["ir"].value == pytest.approx(5e-6)  # typed field had lost the micro


def test_typed_fallback_and_string_typed_values():
    p = params_from_row(_row({}, dropout_voltage=1.1, capacitance="100nF", supply_voltage_min=1.8, supply_voltage_max=3.6))
    assert p["dropout"].value == pytest.approx(1.1) and p["dropout"].source == "typed:dropout_voltage"
    assert p["capacitance"].value == pytest.approx(100e-9)
    assert (p["vdd"].vmin, p["vdd"].vmax) == (1.8, 3.6)


def test_best_row_prefers_the_complete_duplicate():
    empty = {"mpn": "AMS1117-3.3", "attributes_json": "{}"}
    full = {"mpn": "AMS1117-3.3", **_row({"Output Voltage": "3.3V", "Output Current": "1A"})}
    assert best_row([empty, full]) is full


def test_catalog_lookup_by_mpn_ignores_punctuation_and_short_suffixes(tmp_path: Path):
    db = tmp_path / "cat.db"
    con = sqlite3.connect(db)
    con.execute("create table components (generic_name, mpn, category, kicad_symbol, attributes_json, pinout_json, datasheet_url)")
    con.executemany("insert into components values (?,?,?,?,?,?,?)", [
        ("LDO", "AMS1117-3.3", "voltage_regulators", "", "{}", "", ""),
        ("LDO", "AMS1117-3.3", "voltage_regulators", "", _row({"Output Voltage": "3.3V"})["attributes_json"], "", ""),
        ("CAN", "TJA1051T/3", "Interface", "", "{}", "", ""),
        ("LED", "SZYY1206R", "leds", "", "{}", "", ""),
    ])
    con.commit()
    con.close()
    ep._catalog_index.cache_clear()
    row = catalog_row_for_mpn("ams1117 3.3", db_path=str(db))
    assert row is not None and "vout" in params_from_row(row)
    assert catalog_row_for_mpn("TJA1051T", db_path=str(db))["mpn"] == "TJA1051T/3"
    assert catalog_row_for_mpn("LED1", db_path=str(db)) is None  # no loose prefix matches
    ep._catalog_index.cache_clear()


def test_resistor_pack_becomes_one_spice_element_per_pair():
    """R_Pack04 is four resistors (1-8, 2-7, 3-6, 4-5); one 8-node R line broke ngspice."""
    from openhac.compiler.spice_gen import _array_elements
    from openhac.core.part import Part, Pin

    rn = Part("RN1", "", {}, [Pin(str(i), str(i), "passive") for i in range(1, 9)], value="10k")
    nodes = {"1": "vin", "8": "vin_half", "2": "n_5v", "7": "reset", "3": "noconnect", "6": "x", "4": "a"}
    assert _array_elements(rn, nodes) == [("vin", "vin_half"), ("n_5v", "reset"), (None, "x"), ("a", None)]
    odd = Part("RN2", "", {}, [Pin(str(i), str(i), "passive") for i in range(1, 4)], value="10k")
    assert _array_elements(odd, {"1": "a", "2": "b", "3": "c"}) == [(None, None)]  # never guess a pairing
