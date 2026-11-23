"""
Parametric power component classes.

VoltageRegulator, Connector, and pre-wired power modules.
"""

from __future__ import annotations

import re
import warnings as _warnings


def ldo_dissipation_w(
    vin: float,
    vout: float,
    iout: float,
    iq: float = 0.0,
) -> float:
    """PWR-027: LDO dissipation ``(Vin−Vout)·Iout + Vin·Iq`` (W)."""
    return max(0.0, (float(vin) - float(vout)) * float(iout) + float(vin) * float(iq))


def buck_dissipation_w(
    vin: float,
    iin: float,
    vout: float,
    iout: float,
) -> float:
    """PWR-027: switcher dissipation from measured/ideal pin powers (W)."""
    return max(0.0, float(vin) * float(iin) - float(vout) * float(iout))


def buck_dissipation_from_efficiency_w(
    vout: float,
    iout: float,
    efficiency: float,
) -> float:
    """PWR-027: ``P_diss = P_out · (1/η − 1)``."""
    if efficiency <= 0:
        raise ValueError("efficiency must be > 0")
    p_out = float(vout) * float(iout)
    return max(0.0, p_out * (1.0 / float(efficiency) - 1.0))


def buck_input_current_ma(
    output_current_ma: float,
    v_out_v: float,
    v_in_v: float,
    efficiency: float,
) -> float:
    """Ideal DC–DC input current (mA) from output load, voltages, and efficiency (PWR-002).

    Use the result in ``Module.extra_input_draw_by_rail_ma`` on the *input* rail name
    when modeling a buck (or similar) so per-rail ERC includes converter losses.

    ``P_in ≈ V_out × I_out / (V_in × η)``  →  ``I_in_mA = I_out_mA × V_out / V_in / η``.
    """
    if v_in_v <= 0:
        raise ValueError("buck_input_current_ma: v_in_v must be > 0")
    if efficiency <= 0:
        raise ValueError("buck_input_current_ma: efficiency must be > 0")
    return float(output_current_ma) * (float(v_out_v) / float(v_in_v)) / float(efficiency)

import json

from openhac.core.base import Component, Module
from openhac.core.net import Net
from openhac.core.pin_roles import PinRoleError, connect_role, connect_two_terminal, role_pins
from openhac.stdlib.passives import _ParametricMixin

_NUMBER = re.compile(r"[-+]?\d*\.?\d+")


def _catalog_value(comp_data: dict, *keys: str):
    """First non-empty value for *keys* in the catalog row or its ``attributes_json``."""
    attrs: dict = {}
    raw = comp_data.get("attributes_json")
    if isinstance(raw, str) and raw.strip().startswith("{"):
        try:
            attrs = json.loads(raw)
        except ValueError:
            attrs = {}
    for key in keys:
        for src in (comp_data, attrs):
            val = src.get(key) if isinstance(src, dict) else None
            if val not in (None, ""):
                return val
    return None


def _catalog_number(comp_data: dict, *keys: str) -> float | None:
    val = _catalog_value(comp_data, *keys)
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    m = _NUMBER.search(str(val))
    return float(m.group(0)) if m else None


def wire_feedback_divider(module, fb_pins, *, v_out, v_ref, reference, vout_net, gnd_net, package=None):
    """Place an E96 feedback divider sized from the part's reference voltage.

    ``reference="ground"``: the FB pin regulates to *v_ref* above ground (most buck / LDO
    FB pins). ``reference="output"``: *v_ref* is held between OUT and ADJ (LM317-style).
    The divider is VOUT → R_top → FB → R_bottom → GND in both cases.
    """
    from openhac.compiler.parametric_solvers import solve_e_series_divider
    from openhac.stdlib.passives import Resistor

    if reference not in ("ground", "output"):
        raise PinRoleError(f"feedback reference must be 'ground' or 'output', got {reference!r}")
    from openhac.compiler.parametric_solvers import solve_divider_from_values

    node_v = float(v_ref) if reference == "ground" else float(v_out) - float(v_ref)
    # Prefer values the catalog stocks; fall back to E96 (which then needs those parts added).
    stocked = Component.db.available_values("resistors", package=package)
    sol = solve_divider_from_values(float(v_out), node_v, stocked)
    if sol is None or sol.error_pct > 1.0:
        sol = solve_e_series_divider(vin=float(v_out), vout=node_v)
    fb = Net.fresh(f"{module.name}_FB")
    for pin in fb_pins:
        pin += fb
    kw = {"package": package} if package else {}
    r_top = module.add(Resistor(value=sol.r1_formatted, **kw))
    r_bot = module.add(Resistor(value=sol.r2_formatted, **kw))
    connect_two_terminal(r_top._comp, vout_net, fb)
    connect_two_terminal(r_bot._comp, fb, gnd_net)
    return sol


class VoltageRegulator(Module, _ParametricMixin):
    """Parametric voltage regulator.

    Args:
        v_out: Output voltage in volts (e.g. 3.3, 5.0).
        package: Package code (e.g. "SOT-223", "TO-252").
        min_current: Minimum output current in amps.
    """

    def __init__(self, v_out: float, package: str = None,
                 min_current: float = None, *, pin_map=None, v_ref: float | None = None,
                 feedback: str | None = None, **kwargs):
        v_str = str(int(v_out)) if v_out == int(v_out) else str(round(v_out, 1))
        name = f"LDO_{v_str}V"
        if package:
            name += f"_{package}"
        super().__init__(name)

        db = Component.db

        desc = f"VoltageRegulator(v_out={v_out}" + \
               (f", package={package}" if package else "") + \
               (f", min_current={min_current}A" if min_current else "") + ")"

        comp_data, was_fallback = db.parametric_search(
            "voltage_regulators",
            v_out=v_out,
            package=package,
        )

        if comp_data is None:
            # Try generic name fallback
            generic_name = f"LDO_{v_str}V"
            if package:
                generic_name += f"_{package}"
            comp_data = db.get_component(generic_name)
            if comp_data is None:
                # Try broader: "LDO_5V" style
                comp_data = db.get_component(f"LDO_{v_str}V")
            if comp_data is None:
                comp_data = Component._live_lookup(generic_name)
            if comp_data is None:
                self._raise_not_found(desc)
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self._comp = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))

        # Wire standard regulator pins
        self.vin = Net.fresh(f"{name}_VIN")
        self.vout = Net.fresh(f"{name}_VOUT")
        self.gnd = Net.fresh(f"{name}_GND")

        # Pins by function from the selected part's pinout: pin numbering differs between
        # LDOs (the old 1=GND/2=VOUT/3=VIN wiring was one part's pinout).
        connect_role(self._comp, "VIN", self.vin, pin_map=pin_map)
        connect_role(self._comp, "VOUT", self.vout, pin_map=pin_map)
        adj = role_pins(self._comp, "ADJ", pin_map=pin_map, required=False)
        for pin in role_pins(self._comp, "GND", pin_map=pin_map, required=not adj):
            pin += self.gnd
        if adj:
            v_ref = v_ref if v_ref is not None else _catalog_number(comp_data, "v_ref", "vref", "v_fb")
            feedback = feedback or _catalog_value(comp_data, "feedback_reference")
            if v_ref is None or feedback not in ("ground", "output"):
                raise PinRoleError(
                    f"{comp_data.get('generic_name')} is adjustable (pin {adj[0].name}); pass v_ref= and "
                    "feedback='ground'|'output' (or add v_ref / feedback_reference to its catalog row)."
                )
            wire_feedback_divider(self, adj, v_out=v_out, v_ref=v_ref, reference=feedback,
                                  vout_net=self.vout, gnd_net=self.gnd)

        self.source_current_max_ma = (min_current or 1.0) * 1000

        self.v_in = self.declare_interface("v_in", self.vin, self.gnd)
        self.v_out_iface = self.declare_interface("v_out", self.vout, self.gnd)


class Connector(Module, _ParametricMixin):
    """Parametric connector.

    Args:
        type: Connector family, e.g. "XT60", "USB_C", "JST_PH".
        pin_count: Number of pins.
        gender: "Male" or "Female" (optional).
    """

    def __init__(self, type: str, pin_count: int = 2, gender: str = None, **kwargs):
        name = f"Conn_{type}_{pin_count}P"
        if gender:
            name += f"_{gender}"
        super().__init__(name)

        db = Component.db

        desc = f"Connector(type={type}, pin_count={pin_count}" + \
               (f", gender={gender}" if gender else "") + ")"

        comp_data, was_fallback = db.parametric_search(
            "connectors",
            connector_type=type,
            pin_count=pin_count,
        )

        if comp_data is None:
            # Try known generic names
            for try_name in [f"{type}_Vertical", f"{type}_{gender}", type]:
                comp_data = db.get_component(try_name)
                if comp_data:
                    was_fallback = True
                    break

        if comp_data is None:
            comp_data = Component._live_lookup(type)
            if comp_data:
                was_fallback = True

        if comp_data is None:
            # Final fallback: Synthetic component
            _warnings.warn(f"Warning: Component for {desc} not found. Using synthetic fallback.", stacklevel=2)
            comp_data = {
                "generic_name": f"Conn_Synthetic_{pin_count}P",
                "kicad_symbol": "Connector:Conn_01x02_Pin", # placeholder
                "kicad_footprint": "Connector_JST:JST_PH_S2B-PH-K_1x02_P2.00mm_Vertical",
                "manufacturer": "N/A",
                "mpn": "N/A",
                "supplier_sku": "N/A",
            }
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self._comp = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))

        # Wire pins as generic signals
        self._pins = []
        for i in range(1, pin_count + 1):
            n = Net.fresh(f"{name}_P{i}")
            self._comp[str(i)] += n
            self._pins.append(n)

        # Expose all pins as interface
        self.pins_iface = self.declare_interface("pins", *self._pins)


# -----------------------------------------------------------------------
# Pre-wired convenience modules (backward compatible)
# -----------------------------------------------------------------------


class PowerInputConnector(Module):
    """Power-entry connector chosen by the design, wired by pin role.

    Polarity comes from the part's pin names (``+``/``-``, ``VIN``/``GND``) or an explicit
    ``pin_map={"POS": "1", "NEG": "2"}`` when the pinout only carries numbers.
    (Replaces the fixed-part ``XT60_Input``.)
    """

    def __init__(self, part: str, *, name: str = "PWR_IN", pin_map=None, **kwargs):
        super().__init__(name)
        self.connector = self.add(Component(part, **kwargs))
        self.vin = Net.fresh(f"{self.name}_VIN")
        self.gnd = Net("GND")
        connect_role(self.connector, "POS", self.vin, pin_map=pin_map)
        connect_role(self.connector, "NEG", self.gnd, pin_map=pin_map)
        self.v_out = self.declare_interface("v_out", self.vin, self.gnd)


class USB_C_Input(Module):
    """USB-C sink power input with Rd pull-downs on CC1/CC2.

    ``part`` selects the receptacle; without it the catalog is searched for a USB-C
    connector. ``rd`` defaults to 5.1 kΩ, the sink pull-down the USB Type-C spec defines.
    VBUS/GND/CC pins are found by role (names or USB-C designators A4/A9/B4/B9, A5/B5)
    and every one is required; previously failures were swallowed by bare ``except``
    and the CC resistors could end up on invented pins.
    """

    def __init__(self, part: str | None = None, *, name: str = "USB_C_Input", rd: str = "5.1k",
                 rd_package: str | None = None, pin_map=None):
        super().__init__(name)
        from openhac.stdlib.passives import Resistor

        if part:
            self.conn = self.add(Component(part))
        else:
            comp_data, _ = Component.db.parametric_search("connectors", connector_type="USB_C")
            if comp_data is None:
                raise PinRoleError("USB_C_Input: no USB-C connector in the catalog; pass part=")
            self.conn = self.add(Component(comp_data["generic_name"], comp_data=comp_data))
        self.vbus = Net.fresh(f"{self.name}_VBUS")
        self.gnd = Net("GND")
        connect_role(self.conn, "VBUS", self.vbus, pin_map=pin_map)
        connect_role(self.conn, "GND", self.gnd, pin_map=pin_map)
        kw = {"package": rd_package} if rd_package else {}
        for cc_role in ("CC1", "CC2"):
            cc_net = Net.fresh(f"{self.name}_{cc_role}")
            connect_role(self.conn, cc_role, cc_net, pin_map=pin_map)
            r = self.add(Resistor(value=rd, **kw))
            connect_two_terminal(r._comp, cc_net, self.gnd)

        self.v_out = self.declare_interface("v_out", self.vbus, self.gnd)


class VoltageReference(Module, _ParametricMixin):
    """Parametric precision voltage reference.

    Args:
        v_out: Target output voltage (V).
        accuracy: Maximum initial accuracy (%) - e.g. 0.1 for 0.1%.
        package: SMD package code (e.g. "SOT-23", "SOIC-8").
    """

    def __init__(self, v_out: float, accuracy: float = 0.5,
                 package: str = "SOT-23", **kwargs):
        super().__init__(f"VREF_{v_out}V")

        db = Component.db

        desc = f"VoltageReference(v_out={v_out}V, accuracy={accuracy}%)"

        comp_data, was_fallback = db.parametric_search(
            "voltage_references",
            v_out=v_out,
            accuracy=accuracy,
            package=package
        )

        if comp_data is None:
            # Common part: TL431 (shunt), REF30xx (series)
            generic_name = f"VREF_{v_out}V"
            comp_data = db.get_component(generic_name)
            if comp_data is None:
                comp_data = Component._live_lookup(generic_name)
            if comp_data is None:
                self._raise_not_found(desc)
            was_fallback = True

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Reference_Voltage"

        self.vout = Net.fresh(f"{self.name}_VOUT")
        self.gnd = Net("GND")
        
        self.ic["VOUT"] += self.vout
        self.ic["GND"] += self.gnd

        self.output = self.declare_interface("output", self.vout, self.gnd)


class PMIC(Module, _ParametricMixin):
    """Parametric Power Management IC (PMIC).

    Args:
        mcu_family: Target MCU family (e.g. "STM32", "i.MX").
        rails: Number of buck/LDO rails required.
    """

    def __init__(self, mcu_family: str = None, rails: int = 3, **kwargs):
        super().__init__(f"PMIC_{mcu_family or 'Generic'}")

        db = Component.db

        desc = f"PMIC(mcu_family={mcu_family}, rails={rails})"

        comp_data, was_fallback = db.parametric_search(
            "pmics",
            mcu_family=mcu_family,
            rails=rails
        )

        if comp_data is None:
            # No vendor-specific substitute on a catalog miss (this used to fall back to a
            # hard-coded part); add a matching row to the catalog or pass the part explicitly.
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Power_Management"

        self.v_in = self.declare_interface("v_in", self.ic["VIN"], self.ic["GND"])


class BatteryGauge(Module, _ParametricMixin):
    """Parametric Battery Fuel Gauge.

    Args:
        chemistry: "LiPo", "LiFePO4", etc.
        interface: "I2C" or "SPI".
    """

    def __init__(self, chemistry: str = "LiPo", interface: str = "I2C", **kwargs):
        super().__init__(f"Gauge_{chemistry}")

        db = Component.db

        desc = f"BatteryGauge(chemistry={chemistry}, interface={interface})"

        comp_data, was_fallback = db.parametric_search(
            "battery_gauges",
            chemistry=chemistry,
            interface=interface
        )

        if comp_data is None:
            # No vendor-specific substitute on a catalog miss (this used to fall back to a
            # hard-coded part); add a matching row to the catalog or pass the part explicitly.
            self._raise_not_found(desc)

        if was_fallback:
            self._warn_soft_fallback(desc, comp_data)

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.ic.lib = "Power_Management"

        self.v_batt = Net.fresh(f"{self.name}_VBATT")
        self.gnd = Net("GND")
        
        self.ic["CELL"] += self.v_batt
        self.ic["GND"] += self.gnd

        self.sense = self.declare_interface("sense", self.v_batt, self.gnd)
        if interface == "I2C":
            self.i2c = self.declare_interface("i2c", self.ic["SCL"], self.ic["SDA"])


class BuckConverter(Module, _ParametricMixin):
    """Parametric Buck (Step-Down) Switching Regulator.
    
    Automatically calculates input current draw for ERC power budgeting (PWR-002).
    """
    def __init__(self, v_out: float, max_current_a: float, efficiency: float = 0.9, **kwargs):
        super().__init__(f"Buck_{v_out}V_{max_current_a}A")
        
        db = Component.db
        
        comp_data, _ = db.parametric_search("buck_regulators", v_out=v_out, max_current=max_current_a)
        if not comp_data:
            comp_data = Component._live_lookup(f"Buck_{v_out}V")
        
        if not comp_data:
            self._raise_not_found(f"BuckConverter(v_out={v_out}, max_current={max_current_a})")

        self.ic = self.add(Component(comp_data["generic_name"], comp_data=comp_data, **kwargs))
        self.vin = Net.fresh(f"{self.name}_VIN")
        self.vout = Net.fresh(f"{self.name}_VOUT")
        self.gnd = Net("GND")

        # Standard 3-pin style wiring (common for modules)
        try: self.ic["IN+"] += self.vin; self.ic["IN-"] += self.gnd
        except: pass
        try: self.ic["OUT+"] += self.vout; self.ic["OUT-"] += self.gnd
        except: pass

        self.v_in = self.declare_interface("v_in", self.vin, self.gnd)
        self.v_out = self.declare_interface("v_out", self.vout, self.gnd)
        
        # Register for power budgeting
        self.declare_rail_conversion("VIN", "VOUT", efficiency=efficiency)


class BatteryCharger(Module):
    """Single-cell charger IC chosen by the design (``part``), wired by pin role.

    Supply (VIN/VCC), BAT and GND are required. A PROG/ISET pin sets the charge current
    through a resistor whose value is datasheet-specific, so ``prog_resistor`` must be
    given when the part has one. Status / temperature / enable pins are left on
    ``self.ic`` for the design to connect. (Replaces the fixed-part ``TP4056_Charger``.)
    """

    def __init__(self, part: str, *, name: str = "CHARGER", prog_resistor: str | None = None,
                 prog_package: str | None = None, pin_map=None, **kwargs):
        super().__init__(name)
        self.ic = self.add(Component(part, **kwargs))
        self.v_in = Net.fresh(f"{self.name}_VIN")
        self.v_batt = Net.fresh(f"{self.name}_BAT")
        self.gnd = Net("GND")
        supply = role_pins(self.ic, "VIN", pin_map=pin_map, required=False) or role_pins(
            self.ic, "VCC", pin_map=pin_map
        )
        for pin in supply:
            pin += self.v_in
        connect_role(self.ic, "BAT", self.v_batt, pin_map=pin_map)
        connect_role(self.ic, "GND", self.gnd, pin_map=pin_map)
        prog = role_pins(self.ic, "PROG", pin_map=pin_map, required=False)
        if prog:
            if not prog_resistor:
                raise PinRoleError(
                    f"{part} sets charge current with pin {prog[0].name}; pass prog_resistor= "
                    "(value from the datasheet for your charge current)."
                )
            from openhac.stdlib.passives import Resistor

            prog_net = Net.fresh(f"{self.name}_PROG")
            for pin in prog:
                pin += prog_net
            kw = {"package": prog_package} if prog_package else {}
            r = self.add(Resistor(value=prog_resistor, **kw))
            connect_two_terminal(r._comp, prog_net, self.gnd)

        self.usb_in = self.declare_interface("usb_in", self.v_in, self.gnd)
        self.batt_out = self.declare_interface("batt_out", self.v_batt, self.gnd)


# -----------------------------------------------------------------------
# Phase 3: Dynamic Parametric Submodules
# -----------------------------------------------------------------------
from openhac.core.parametric import ParametricModule  # noqa: E402


class SwitchingRegulator(ParametricModule):
    """Buck converter: IC chosen from the catalog, external parts sized and placed.

    Constraints (keyword arguments):
        fsw_hz: switching frequency; or the catalog's ``fsw_hz`` attribute. Needed to size
            L and C_out with :func:`solve_buck_converter` unless ``l_value``/``c_out`` given.
        l_value, c_out: override the solver.
        c_in: input capacitance (datasheet recommendation; required).
        c_boot: bootstrap capacitor, required when the IC has a BOOT/BST pin.
        v_fb: feedback reference (or catalog ``v_fb``/``v_ref``), required when the IC has FB.
        enable: ``"vin"`` ties EN to VIN, ``"external"`` exposes ``self.en_net``; required when
            the IC has an EN pin (EN's absolute maximum differs between parts).
        v_in_min / v_in_max: input range (default: ``v_in_nominal``).
        pin_map: explicit role → pin numbers.

    Every external part comes from the catalog (no bare Parts with made-up footprints), and
    the feedback divider is sized from the reference voltage: FB is no longer tied straight
    to VOUT, which only suits fixed-output parts.
    """

    DESIGN_KEYS = (
        "l_value", "c_in", "c_out", "c_boot", "fsw_hz", "v_fb", "enable",
        "v_in_min", "v_in_max", "ripple_ratio", "pin_map",
    )

    def __init__(self, name: str, v_in_nominal: float, v_out: float, current_min: float, **kwargs):
        super().__init__(name, category="Power Management", v_out=v_out, min_current=current_min, **kwargs)
        self.v_in_nominal = v_in_nominal
        self.v_out = v_out
        self.current_min = current_min
        self.vin_net = Net.fresh(f"{name}_VIN")
        self.vout_net = Net.fresh(f"{name}_VOUT")
        self.gnd_net = Net("GND")
        self.en_net: Net | None = None
        self.power_in = self.declare_interface("power_in", v_in=self.vin_net, gnd=self.gnd_net)
        self.power_out = self.declare_interface("power_out", v_out=self.vout_net, gnd=self.gnd_net)

    def _build_circuit(self, part_data: dict) -> None:
        from openhac.compiler.parametric_solvers import format_capacitance, format_inductance, solve_buck_converter
        from openhac.stdlib.passives import Capacitor, Inductor

        c = self.constraints
        gn = part_data.get("generic_name", "?")
        pm = c.get("pin_map")
        vin_min = float(c.get("v_in_min") or self.v_in_nominal)
        vin_max = float(c.get("v_in_max") or self.v_in_nominal)

        ic = self.add(Component(gn, comp_data=part_data))
        connect_role(ic, "VIN", self.vin_net, pin_map=pm)
        connect_role(ic, "GND", self.gnd_net, pin_map=pm)
        sw = Net.fresh(f"{self.name}_SW")
        connect_role(ic, "SW", sw, pin_map=pm)

        en = role_pins(ic, "EN", pin_map=pm, required=False)
        if en:
            mode = c.get("enable")
            if mode == "vin":
                for pin in en:
                    pin += self.vin_net
            elif mode == "external":
                self.en_net = Net.fresh(f"{self.name}_EN")
                for pin in en:
                    pin += self.en_net
            else:
                raise PinRoleError(f"{gn} has an EN pin; pass enable='vin' or enable='external'.")

        # Inductor and output capacitor: given, or sized by the buck solver.
        l_value, c_out = c.get("l_value"), c.get("c_out")
        fsw = c.get("fsw_hz") or _catalog_number(part_data, "fsw_hz", "switching_frequency_hz")
        ripple = float(c.get("ripple_ratio") or 0.3)
        if fsw:
            sol = solve_buck_converter(vin_min, vin_max, self.v_out, self.current_min, float(fsw), ripple_ratio=ripple)
            l_value = l_value or format_inductance(sol.l_recommended_henry)
            c_out = c_out or format_capacitance(sol.c_out_recommended_farad)
            i_sat = sol.i_sat_min_a
        elif l_value and c_out:
            i_sat = 1.3 * self.current_min * (1.0 + ripple / 2.0)  # same margin as the solver
        else:
            raise ValueError(
                f"SwitchingRegulator {self.name}: give fsw_hz (or catalog fsw_hz) so L and C_out can be "
                "sized, or pass l_value and c_out."
            )
        c_in = c.get("c_in")
        if not c_in:
            raise ValueError(f"SwitchingRegulator {self.name}: pass c_in (datasheet input capacitance).")

        cin = self.add(Capacitor(value=c_in, package=None, voltage_rating=vin_max))
        connect_two_terminal(cin._comp, self.vin_net, self.gnd_net)
        cout = self.add(Capacitor(value=c_out, package=None, voltage_rating=self.v_out))
        connect_two_terminal(cout._comp, self.vout_net, self.gnd_net)
        ind = self.add(Inductor(value=l_value, package=None, current_a=i_sat))
        connect_two_terminal(ind._comp, sw, self.vout_net)

        boot = role_pins(ic, "BOOT", pin_map=pm, required=False)
        if boot:
            c_boot = c.get("c_boot") or _catalog_value(part_data, "c_boot")
            if not c_boot:
                raise ValueError(f"{gn} has a {boot[0].name} pin; pass c_boot (datasheet bootstrap capacitor).")
            boot_net = Net.fresh(f"{self.name}_BOOT")
            for pin in boot:
                pin += boot_net
            cb = self.add(Capacitor(value=str(c_boot), package=None))
            connect_two_terminal(cb._comp, boot_net, sw)

        fb = role_pins(ic, "FB", pin_map=pm, required=False)
        if fb:
            v_fb = c.get("v_fb") or _catalog_number(part_data, "v_fb", "v_ref", "vref")
            if v_fb is None:
                raise ValueError(f"{gn} has an FB pin; pass v_fb (datasheet feedback reference voltage).")
            wire_feedback_divider(self, fb, v_out=self.v_out, v_ref=float(v_fb), reference="ground",
                                  vout_net=self.vout_net, gnd_net=self.gnd_net)
