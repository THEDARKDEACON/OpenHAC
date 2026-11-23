"""LCSC codes come from evidence: kept, catalog by MPN or value, or an exact JLC MPN match."""

from __future__ import annotations

import pytest

import openhac.compiler.sourcing as src
from openhac.compiler.sourcing import package_key, packages_agree, source_part
from openhac.core.net import Net
from openhac.core.part import Part, Pin


def _part(ref, footprint, *, mpn="", generic="", value="", nets=(), fields=None):
    f = {"Footprint": footprint, **(fields or {})}
    if mpn:
        f["MPN"] = mpn
    p = Part(ref, "", f, [Pin(str(i + 1), str(i + 1), "passive") for i in range(max(2, len(nets)))],
             value=value or generic or ref)
    p._comp_data = {"generic_name": generic or value or ref, "mpn": mpn}
    for i, n in enumerate(nets):
        p[str(i + 1)] += n
    return p


CATALOG = [
    {"mpn": "CL10B104KB8NNNC", "supplier_sku": "C14663", "package": "0603", "category": "capacitors",
     "value_norm": "100nf", "voltage_rating": 50.0, "jlc_class": "Basic", "manufacturer": "Samsung"},
    {"mpn": "CC0603KRX7R9BB104", "supplier_sku": "C14663", "package": "0603", "category": "capacitors",
     "value_norm": "100nf", "voltage_rating": None, "jlc_class": "Basic", "manufacturer": "YAGEO"},
    {"mpn": "0603WAF1002T5E", "supplier_sku": "C25804", "package": "0603", "category": "resistors",
     "value_norm": "10k", "voltage_rating": None, "jlc_class": "Basic", "manufacturer": "UNI-ROYAL"},
    {"mpn": "M7", "supplier_sku": "C95872", "package": "SMA(DO-214AC)", "category": "diodes",
     "value_norm": None, "voltage_rating": None, "jlc_class": "Basic", "manufacturer": "x"},
]


@pytest.mark.parametrize(("a", "b", "same"), [
    ("SOP-8", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", True),
    ("VSSOP-8", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", False),
    ("DIP-28-300mil", "Package_DIP:DIP-28_W7.62mm_Socket", True),
    ("SOT-23-5", "Package_TO_SOT_SMD:SOT-23-5", True),
    ("SOT-23", "Package_TO_SOT_SMD:SOT-23-5", False),
    ("SOT-223", "Package_TO_SOT_SMD:SOT-223-3_TabPin2", True),
    ("QFN-32-EP(5x5)", "Package_DFN_QFN:QFN-32-1EP_5x5mm_P0.5mm", True),
    ("Plugin", "Connector_BarrelJack:BarrelJack_Horizontal", None),
])
def test_packages(a, b, same):
    assert packages_agree(a, b) is same


def test_existing_code_is_kept():
    p = _part("U1", "Package_SO:SOIC-8", mpn="X", fields={"LCSC": "C12345"})
    r = source_part(p, CATALOG, network=False)
    assert (r.how, r.code) == ("kept", "C12345")


def test_catalog_mpn_and_generic_passive_by_value():
    d = source_part(_part("D1", "Diode_SMD:D_SMA", mpn="M7", generic="D_REV"), CATALOG, network=False)
    assert (d.how, d.code) == ("catalog-mpn", "C95872")
    r = source_part(_part("R1", "Resistor_SMD:R_0603_1608Metric", mpn="R_PULL_10K", generic="R_PULL_10K"),
                    CATALOG, network=False)
    assert (r.how, r.code, r.mpn) == ("catalog-value", "C25804", "0603WAF1002T5E")


def test_value_match_needs_a_rating_for_the_rail():
    vin, gnd = Net("VIN"), Net("GND")
    cap = _part("C1", "Capacitor_SMD:C_0603_1608Metric", mpn="C_IN_100N", generic="C_IN_100N", nets=(vin, gnd))
    assert source_part(cap, CATALOG, network=False, rails={"VIN": 12.0}).code == "C14663"  # 50 V row
    hot = source_part(cap, CATALOG, network=False, rails={"VIN": 60.0})
    assert hot.code == "" and "rated >= 60 V" in hot.note


def test_catalog_row_contradicted_by_jlc_is_skipped(monkeypatch):
    monkeypatch.setattr(src, "_jlc_code_mpn", lambda code: "CC0603KRX7R9BB104")
    monkeypatch.setattr(src, "_rating_v", lambda row, network: row.get("voltage_rating") or 50.0)
    cap = _part("C1", "Capacitor_SMD:C_0603_1608Metric", mpn="C_100N", generic="C_100N")
    r = source_part(cap, CATALOG, network=True)
    assert (r.code, r.mpn) == ("C14663", "CC0603KRX7R9BB104")  # the row JLC confirms


def test_jlc_search_accepts_only_the_exact_mpn_in_the_right_package(monkeypatch):
    rows = {
        "ATMEGA328P-PU": [{"code": "C33901", "mpn": "ATMEGA328P-PU", "manufacturer": "Microchip",
                           "package": "DIP-28-300mil", "stock": 500, "basic": False}],
        "LMV358IDGKR": [{"code": "C105242", "mpn": "LMV358IDGKR", "manufacturer": "TI",
                         "package": "VSSOP-8", "stock": 900, "basic": False}],
        "NOPE-1": [],
    }
    monkeypatch.setattr(src, "_jlc_by_mpn", lambda mpn: rows[mpn])
    mcu = source_part(_part("U1", "Package_DIP:DIP-28_W7.62mm", mpn="ATMEGA328P-PU"), [], network=True)
    assert (mcu.how, mcu.code) == ("jlc-search", "C33901")
    opamp = source_part(_part("U2", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", mpn="LMV358IDGKR"), [], network=True)
    assert opamp.code == "" and "disagree" in opamp.note  # VSSOP part on a SOIC footprint
    none = source_part(_part("U3", "Package_SO:SOIC-8", mpn="NOPE-1"), [], network=True)
    assert none.code == "" and "no in-stock" in none.note


def test_offline_never_guesses():
    r = source_part(_part("U1", "Package_SO:SOIC-8", mpn="LM358DR"), [], network=False)
    assert r.code == "" and "needs network" in r.note


def test_package_key_reads_families():
    assert package_key("Package_SO:SOIC-8_3.9x4.9mm_P1.27mm") == ("SOIC", 8)
    assert package_key("R_0603_1608Metric") == ("0603", 2)
