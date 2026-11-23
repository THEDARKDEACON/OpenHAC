"""No hard-coded components: parts, pins and footprints come from data, never from guesses."""

from __future__ import annotations

import json

import pytest

from openhac.core.base import Component
from openhac.core.circuit import DesignContext
from openhac.core.exceptions import OpenHaCError
from openhac.core.net import Net
from openhac.core.pin_roles import PinRoleError, connect_role, connect_two_terminal, role_pins


def _pins(*names_types):
    return json.dumps([{"num": str(i), "name": n, "type": t} for i, (n, t) in enumerate(names_types, 1)])


@pytest.fixture()
def catalog(tmp_db, monkeypatch):
    db_path, db = tmp_db
    monkeypatch.setenv("OPENHAC_DB_PATH", db_path)
    return db


def _row(db, gn, category, pinout, **extra):
    row = {"generic_name": gn, "category": category, "mpn": gn, "kicad_symbol": extra.pop("symbol", "Device:R"),
           "kicad_footprint": extra.pop("footprint", "Resistor_SMD:R_0603_1608Metric"), "pinout_json": pinout}
    row.update(extra)
    db.insert_component(row)


# --- wiring by role ------------------------------------------------------------------


def test_diode_follows_kicad_numbering_cathode_is_pin_1(catalog):
    from openhac.stdlib.discretes import Diode

    _row(catalog, "D_SOD123", "diodes", _pins(("K", "passive"), ("A", "passive")),
         symbol="Device:D", footprint="Diode_SMD:D_SOD-123", voltage_rating=100.0)
    with DesignContext():
        d = Diode(type="rectifier", v_r=50, i_f=1.0, package="SOD-123")
        assert d._comp.part["1"].net is d.cathode  # was wired as the anode
        assert d._comp.part["2"].net is d.anode


def test_mosfet_uses_names_not_sot23_numbering(catalog):
    from openhac.stdlib.discretes import MOSFET

    # DPAK numbering: 1=G, 2=D, 3=S (SOT-23 is 1=G, 2=S, 3=D).
    _row(catalog, "NMOS_DPAK", "transistors_mosfets", _pins(("G", "input"), ("D", "passive"), ("S", "passive")),
         footprint="Package_TO_SOT_SMD:TO-252-2",
         attributes_json=json.dumps({"channel_type": "n", "v_ds": "40V", "i_d": "12A", "logic_level": True}))
    with DesignContext():
        q = MOSFET(type="n", v_ds=30, i_d=10, package="TO-252-2")  # exact package, no suffix guessing
        assert q._comp.part["2"].net is q.d
        assert q._comp.part["3"].net is q.s


def test_ldo_wiring_comes_from_its_own_pinout(catalog):
    from openhac.stdlib.power import VoltageRegulator

    # A SOT-23-5 LDO: 1 VIN, 2 GND, 3 EN, 4 NC, 5 VOUT (not the AMS1117 1/2/3 order).
    _row(catalog, "LDO_3V3_SOT235", "voltage_regulators",
         _pins(("VIN", "power_in"), ("GND", "power_in"), ("EN", "input"), ("NC", "no_connect"), ("VOUT", "power_out")),
         description="3.3V 300mA LDO", footprint="Package_TO_SOT_SMD:SOT-23-5")
    with DesignContext():
        reg = VoltageRegulator(v_out=3.3)
        p = reg._comp.part
        assert p["1"].net is reg.vin and p["5"].net is reg.vout and p["2"].net is reg.gnd


def test_part_without_named_pins_is_refused_not_guessed():
    with DesignContext():
        c = Component("ANON3", pins={"1": ("1", "passive"), "2": ("2", "passive"), "3": ("3", "passive")})
        with pytest.raises(PinRoleError, match="no pin named for role 'GATE'"):
            role_pins(c, "GATE")
        # An explicit map is accepted.
        assert [p.number for p in role_pins(c, "GATE", pin_map={"GATE": "1"})] == ["1"]


def test_polarized_two_terminal_uses_polarity_names():
    with DesignContext():
        cap = Component("CP", pins={"1": ("-", "passive"), "2": ("+", "passive")})
        a, b = Net.fresh("A"), Net.fresh("B")
        connect_two_terminal(cap, a, b)
        assert cap.part["2"].net is a and cap.part["1"].net is b


def test_mcu_connects_every_supply_pin(catalog):
    from openhac.stdlib.mcu import MCU

    _row(catalog, "MCU_X", "microcontrollers",
         _pins(("VDD", "power_in"), ("PA0", "bidirectional"), ("VDD", "power_in"), ("VSS", "power_in"),
               ("VDDA", "power_in"), ("VSS", "power_in")),
         footprint="Package_QFP:LQFP-48_7x7mm_P0.5mm")
    with DesignContext():
        m = MCU(mpn="MCU_X")
        nets = {p.number: p.net for p in m._comp.part.get_pins()}
        assert nets["1"] is m.vcc and nets["3"] is m.vcc
        assert nets["4"] is m.gnd and nets["6"] is m.gnd
        assert nets["2"] is None  # signals are left to the design


# --- module nets are per instance ------------------------------------------------------


def test_two_instances_do_not_share_nets():
    with DesignContext():
        a, b = Net.fresh("F_P1"), Net.fresh("F_P1")
        assert a is not b and a.name != b.name
        assert Net("GND") is Net("GND")  # global ground by convention


# --- no invented footprints / pins / parts ---------------------------------------------


def test_explicit_pins_get_no_guessed_footprint_or_mpn():
    with DesignContext():
        c = Component("CUSTOM_8", pins={str(i): (f"P{i}", "passive") for i in range(1, 9)})
        assert c.part.footprint == ""  # used to become SOIC-8
        assert c._comp_data["mpn"] == "" and c._comp_data["package"] == ""


def test_footprint_kwarg_is_used_as_given():
    with DesignContext():
        c = Component("CUSTOM_2", pins={"1": ("1", "passive"), "2": ("2", "passive")},
                      footprint="Resistor_SMD:R_0603_1608Metric")
        assert c.part.footprint == "Resistor_SMD:R_0603_1608Metric"


def test_package_templates_only_where_function_follows_from_data():
    from openhac.templates.packages import get_package_template

    assert get_package_template("SOT-23", "Transistors") is None
    assert get_package_template("SOT-223", "LDO") is None
    assert [p.name for p in get_package_template("0603", "LED")] == ["K", "A"]
    assert get_package_template("0603", "") is None  # unknown polarity


def test_implicit_pins_are_opt_in(monkeypatch):
    monkeypatch.delenv("OPENHAC_ALLOW_IMPLICIT_PINS", raising=False)
    with DesignContext():
        c = Component("BARE", pins={"1": ("A", "passive")})
        with pytest.raises(KeyError):
            c["VCC"]


@pytest.mark.parametrize("cls_path", [
    "openhac.stdlib.discretes.IGBT", "openhac.stdlib.discretes.JFET", "openhac.stdlib.sensors.GasSensor",
    "openhac.stdlib.interface.BusBuffer",
])
def test_unimplemented_modules_refuse_instead_of_returning_empty(cls_path):
    import importlib

    mod, name = cls_path.rsplit(".", 1)
    with DesignContext(), pytest.raises(NotImplementedError):
        getattr(importlib.import_module(mod), name)()


def test_removed_fixed_part_wrappers():
    import openhac.stdlib.mcu as mcu
    import openhac.stdlib.power as power
    import openhac.stdlib.sensors as sensors

    for mod, name in ((mcu, "ESP32_WROOM"), (mcu, "Teensy41"), (power, "LDO_5V"), (power, "TP4056_Charger"),
                      (power, "XT60_Input"), (sensors, "BNO055_IMU")):
        assert not hasattr(mod, name)


def test_catalog_miss_has_no_vendor_substitute(catalog, monkeypatch):
    from openhac.stdlib.interface import RS485_Transceiver

    looked_up = []
    monkeypatch.setattr(Component.db.__class__, "get_component",
                        lambda self, gn: looked_up.append(gn) or None)
    with DesignContext(), pytest.raises(ValueError, match="Component not found"):
        RS485_Transceiver()
    assert "MAX3485" not in looked_up and "MAX485" not in looked_up


# --- parametric search semantics ------------------------------------------------------


def test_search_values_are_numeric_and_exact(catalog):
    for gn, ohms in (("R_1k_0603", 1000), ("R_51k_0603", 51000), ("R_4k7_0603", None)):
        _row(catalog, gn, "resistors", _pins(("1", "passive"), ("2", "passive")),
             attributes_json=json.dumps({"resistance": ohms}) if ohms else "{}")
    ps = catalog.parametric_search
    assert ps("resistors", value="1k")[0]["generic_name"] == "R_1k_0603"  # not R_51k (substring)
    assert ps("resistors", value="4.7k")[0]["generic_name"] == "R_4k7_0603"  # 4.7k == 4k7
    assert ps("resistors", value="2k2")[0] is None


def test_search_never_drops_a_voltage_rating(catalog):
    for gn, v in (("C_10uF_6V3", 6.3), ("C_10uF_25V", 25.0)):
        _row(catalog, gn, "capacitors", _pins(("1", "passive"), ("2", "passive")),
             attributes_json=json.dumps({"capacitance": "10uF"}), voltage_rating=v)
    ps = catalog.parametric_search
    assert ps("capacitors", value="10uF", voltage_rating=16)[0]["generic_name"] == "C_10uF_25V"
    assert ps("capacitors", value="10uF", voltage_rating=50)[0] is None  # used to return the 6.3 V part


def test_search_package_is_a_whole_token(catalog):
    _row(catalog, "AMP_SOT235", "opamps", _pins(("OUT", "output")), footprint="Package_TO_SOT_SMD:SOT-23-5")
    assert catalog.parametric_search("opamps", package="SOT-23")[0] is None
    assert catalog.parametric_search("opamps", package="SOT-23-5")[0] is not None


def test_search_mpn_is_not_ignored_when_package_given(catalog):
    for gn in ("MCU_A", "MCU_B"):
        _row(catalog, gn, "microcontrollers", _pins(("VDD", "power_in")), footprint="Package_QFP:LQFP-48_7x7mm_P0.5mm")
    row, _ = catalog.parametric_search("microcontrollers", mpn="MCU_B", package="LQFP-48")
    assert row["generic_name"] == "MCU_B"


# --- footprint geometry from the library file -------------------------------------------


def test_courtyard_size_parsed_from_kicad_mod_text():
    from openhac.compiler.footprint_geometry import size_from_kicad_mod_text

    text = """(footprint "X" (fp_rect (start -1.5 -0.8) (end 1.5 0.8) (layer "F.CrtYd"))
      (pad "1" smd rect (at -0.8 0) (size 0.9 1) (layers "F.Cu")))"""
    assert size_from_kicad_mod_text(text) == pytest.approx((3.0, 1.6))


def test_unknown_pin_count_is_refused():
    from openhac.core.pin_resolution import estimate_pin_count

    assert estimate_pin_count("SOIC-8") == 8
    assert estimate_pin_count("WEIRD-PKG") is None  # used to default to 8
    with pytest.raises(OpenHaCError):
        from openhac.core.pin_resolution import generate_generic_pins

        generate_generic_pins({"generic_name": "X", "package": "WEIRD-PKG"})


def test_connect_role_requires_every_named_supply_pin():
    with DesignContext():
        c = Component("IC", pins={"1": ("VDD", "power_in"), "2": ("VDD", "power_in"), "3": ("GND", "power_in")})
        vcc = Net.fresh("VCC")
        assert len(connect_role(c, "VCC", vcc)) == 2


def test_rating_constraints_are_minimums(catalog):
    _row(catalog, "NMOS_60V", "transistors_mosfets", _pins(("G", "input")),
         attributes_json=json.dumps({"v_ds": "60V", "i_d": "5A"}))
    ps = catalog.parametric_search
    assert ps("transistors_mosfets", v_ds=30, i_d=2)[0] is not None  # exceeds both
    assert ps("transistors_mosfets", v_ds=100)[0] is None  # under-rated


def test_usb_c_connector_constructs_and_pulls_down_cc(catalog):
    """Used to crash on Resistor.p1 (no such attribute); source mode crashed on self.gnd."""
    from openhac.stdlib.connectors import USB_C_Connector

    _row(catalog, "USBC_RECEPTACLE", "connectors",
         _pins(("GND", "power_in"), ("VBUS", "power_in"), ("CC1", "bidirectional"), ("CC2", "bidirectional"),
               ("D+", "bidirectional"), ("D-", "bidirectional")),
         description="USB_C receptacle", footprint="Connector_USB:USB_C_Receptacle_HRO_TYPE-C-31-M-12")
    _row(catalog, "R_5k1_0402", "resistors", _pins(("1", "passive"), ("2", "passive")),
         attributes_json=json.dumps({"resistance": 5100}))
    with DesignContext():
        sink = USB_C_Connector(type="sink")
        cc1 = sink.conn.part["3"].net
        rds = [m for m in sink.components if hasattr(m, "_comp")]
        assert any(cc1 in (r._comp.part["1"].net, r._comp.part["2"].net) for r in rds)
        src = USB_C_Connector(type="source")
        assert src.gnd is Net("GND")
