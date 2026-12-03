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


@pytest.fixture(autouse=True)
def _no_shipped_snapshot(monkeypatch):
    """Tests decide what the supplier snapshot holds; the shipped one must not leak in."""
    monkeypatch.setattr(src, "_snapshot", lambda: {})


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


def test_ordering_variants_are_suffixes_not_prefix_lookalikes():
    from openhac.compiler.sourcing import is_ordering_variant

    assert is_ordering_variant("24LC256-I/SN", "24LC256")
    assert is_ordering_variant("MAX3485ESA+T", "MAX3485ESA+")
    assert is_ordering_variant("TJA1051T/3,118", "TJA1051T")
    assert not is_ordering_variant("LM358", "LM35")  # a different part sharing a prefix
    assert not is_ordering_variant("24LC256", "24LC256")


def test_offline_snapshot_lists_ordering_variants_but_never_picks_one(monkeypatch):
    """Suffixes are vendor-specific: TJA1051T/3 is a different part (VIO pin), -MS a clone."""
    rows = [
        {"code": "C1", "mpn": "TJA1051T/3,118", "manufacturer": "NXP", "package": "SOIC-8", "stock": 9000, "basic": False},
        {"code": "C2", "mpn": "TJA1051T,118", "manufacturer": "NXP", "package": "SOIC-8", "stock": 500, "basic": False},
    ]
    monkeypatch.setattr(src, "_snapshot", lambda: {"TJA1051T": rows})
    r = source_part(_part("U1", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", mpn="TJA1051T"), [], network=False)
    assert r.code == "" and "TJA1051T,118 (C2, NXP)" in r.note and r.query_mpn == "TJA1051T"
    exact = source_part(_part("U1", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", mpn="TJA1051T,118"), [], network=False)
    monkeypatch.setattr(src, "_snapshot", lambda: {"TJA1051T,118": rows})
    exact = source_part(_part("U1", "Package_SO:SOIC-8_3.9x4.9mm_P1.27mm", mpn="TJA1051T,118"), [], network=False)
    assert (exact.how, exact.code) == ("snapshot", "C2")


def test_parametric_passive_picks_a_rated_stable_basic_part():
    from openhac.compiler.sourcing import pick_passive

    rows = [
        {"code": "C1", "mpn": "Y5V-1U", "stock": 9e6, "basic": True, "voltage": 50.0, "dielectric": "Y5V"},
        {"code": "C2", "mpn": "X5R-1U-10V", "stock": 9e6, "basic": True, "voltage": 10.0, "dielectric": "X5R"},
        {"code": "C3", "mpn": "X5R-1U-50V", "stock": 1e6, "basic": True, "voltage": 50.0, "dielectric": "X5R"},
        {"code": "C4", "mpn": "X7R-1U-50V", "stock": 5e6, "basic": False, "voltage": 50.0, "dielectric": "X7R"},
    ]
    assert pick_passive(rows, "C", 1e-6, need_v=12.0)["code"] == "C3"  # 10 V too low, Y5V never
    load = [{"code": "C5", "mpn": "X7R-22P", "stock": 1e6, "basic": True, "voltage": 50.0, "dielectric": "X7R"},
            {"code": "C6", "mpn": "C0G-22P", "stock": 10, "basic": False, "voltage": 50.0, "dielectric": "NP0"}]
    assert pick_passive(load, "C", 22e-12, need_v=None)["code"] == "C6"  # below 1 nF: C0G only


def test_generic_passive_falls_back_to_the_supplier_snapshot(monkeypatch):
    rows = [{"code": "C15849", "mpn": "CL10A105KB8NNNC", "manufacturer": "Samsung", "package": "0603",
             "stock": 100, "basic": True, "voltage": 50.0, "dielectric": "X5R", "describe": "1uF 50V X5R 0603"}]
    monkeypatch.setattr(src, "_snapshot", lambda: {"C:1e-06:0603": rows})
    cap = _part("C9", "Capacitor_SMD:C_0603_1608Metric", mpn="C_BULK_1U", generic="C_BULK_1U")
    r = source_part(cap, [], network=False)
    assert (r.how, r.code, r.mpn) == ("snapshot-value", "C15849", "CL10A105KB8NNNC")
