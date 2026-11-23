#!/usr/bin/env python3
"""Audit-remediation showcase board — exercises WS1…WS8 features on one design.

Domains
-------
* **HV primary** 230 VAC (peak ~325 V) → optocoupler isolation barrier (HV-001…003)
* **12 V / 10 A** load rail with sense resistor (PWR-020/023/026 pours & vias)
* **5 V → 3.3 V LDO** with θJA / P_diss (THM-001, PWR-027)
* **USB D+/D−** 90 Ω diff pair + **RS-485 A/B** (SIG-010/011)
* **AGND / DGND** star-point merge (SIG-016)
* **I2C** pull-ups sized by CTX-003 solver
* **SPICE** OP rails/probes on the 3V3 divider island (SPS)
* Fab intents: fiducials, mounting holes, keepouts, pours, design report (DOC-001)

Run (offline, no full KiCad compile required for the physics demo)::

    python examples/audit_remediation_showcase.py
    python examples/audit_remediation_showcase.py --out /tmp/openhac_showcase

Optional full compile (needs pcbnew / footprints)::

    python examples/audit_remediation_showcase.py --compile
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_EX = Path(__file__).resolve().parent
if str(_EX) not in sys.path:
    sys.path.insert(0, str(_EX))

import openhac.core  # noqa: F401
from openhac.core import Board
from openhac.core.base import Module
from openhac.core.circuit import reset_default_circuit
from openhac.core.net import Net

from _offline_parts import (
    AMS1117_33,
    C_0603,
    C_0805,
    EEPROM_24LC256,
    HEADER_1x04,
    HEADER_1x06,
    LED_0805,
    MAX3485,
    OPTO_SOIC4,
    R_0805,
    USB_C_HRO,
    mk_component as _mk,
    offline_part,
)

# High-current sense resistor (2512) for the 10 A rail.
R_2512 = lambda name, ohms="0.01": offline_part(
    generic_name=name,
    footprint="Resistor_SMD:R_2512_6332Metric",
    pins={1: ("1", "passive"), 2: ("2", "passive")},
    category="Resistor",
    symbol="Device:R",
    package="2512",
    description=f"Sense resistor {ohms} 2512",
)


# ---------------------------------------------------------------------------
# Modules
# ---------------------------------------------------------------------------


class AcMainsInput(Module):
    """HV primary: LINE / NEUTRAL / PE — voltages for creepage tables."""

    def __init__(self) -> None:
        super().__init__("AcMainsInput")
        self.line = Net("AC_LINE")
        self.neutral = Net("AC_NEUTRAL")
        self.pe = Net("PE")
        self.line.set_voltage(325.0)  # 230 VAC peak
        self.neutral.set_voltage(0.0)
        self.pe.set_voltage(0.0)

        self.tb = self.add(_mk("TB_AC_3P", HEADER_1x06))
        # Re-use 1x06: pins 1=LINE, 2=NEUTRAL, 3=PE (rest NC)
        self.tb[1] += self.line
        self.tb[2] += self.neutral
        self.tb[3] += self.pe
        self.tb.nc_unused_pins()

        self.iface = self.declare_interface("ac_mains", self.line, self.neutral)


class IsolationBarrier(Module):
    """Optocoupler across HV ↔ SELV (reinforced creepage domain pair)."""

    def __init__(self) -> None:
        super().__init__("IsolationBarrier")
        self.line = Net("AC_LINE")
        self.neutral = Net("AC_NEUTRAL")
        self.di = Net("DI_AC_DETECT")
        self.dgnd = Net("DGND")

        self.opto = self.add(_mk("OPTO_AC", OPTO_SOIC4))
        self.r_lim = self.add(_mk("R_OPTO_100K", R_0805("R_OPTO_100K", "100k")))
        self.r_pu = self.add(_mk("R_DI_10K", R_0805("R_DI_10K", "10k")))
        self.v3v3 = Net("3V3")

        # Primary LED: LINE → R → A, K → NEUTRAL
        self.r_lim[1] += self.line
        self.r_lim[2] += self.opto["A"]
        self.opto["K"] += self.neutral
        # Secondary phototransistor: C ← pull-up to 3V3, E → DGND, DI = collector
        self.r_pu[1] += self.v3v3
        self.r_pu[2] += self.di
        self.opto["C"] += self.di
        self.opto["E"] += self.dgnd

        self.pri = self.declare_interface("ac_mains", self.line, self.neutral)
        self.sec = self.declare_interface("logic_3v3", self.v3v3, self.dgnd)


class HighCurrent12V(Module):
    """12 V / 10 A rail with Kelvin sense resistor (PWR ampacity + pours)."""

    def __init__(self) -> None:
        super().__init__("HighCurrent12V")
        self.vin = Net("VIN_12V")
        self.load = Net("LOAD_12V")
        self.pgnd = Net("PGND")
        self.vin.set_voltage(12.0)
        self.vin.set_current(10.0)
        self.load.set_voltage(12.0)
        self.load.set_current(10.0)
        self.pgnd.set_voltage(0.0)

        self.sense = self.add(_mk("R_SENSE_10m", R_2512("R_SENSE_10m", "0.01")))
        self.sense[1] += self.vin
        self.sense[2] += self.load

        self.hdr = self.add(_mk("J_LOAD_12V", HEADER_1x04))
        self.hdr[1] += self.load
        self.hdr[2] += self.pgnd
        self.hdr[3] += self.pgnd
        self.hdr[4] += self.load
        self.hdr.nc_unused_pins()

        self.pwr = self.declare_interface("pwr_12v", self.vin, self.pgnd)
        self.out = self.declare_interface("load_12v", self.load, self.pgnd)


class UsbJack(Module):
    def __init__(self) -> None:
        super().__init__("UsbJack")
        self.vbus, self.gnd = Net("VBUS_5V"), Net("DGND")
        self.dp, self.dm = Net("USB_DP"), Net("USB_DM")
        self.cc1, self.cc2 = Net("USB_CC1"), Net("USB_CC2")
        self.usb = self.add(_mk("USB_C", USB_C_HRO))
        for p in ("A4", "A9", "B4", "B9"):
            self.usb[p] += self.vbus
        for p in ("A1", "A12", "B1", "B12"):
            self.usb[p] += self.gnd
        self.usb["A6"] += self.dp
        self.usb["A7"] += self.dm
        self.usb["A5"] += self.cc1
        self.usb["B5"] += self.cc2
        self.usb["SH"] += self.gnd
        self.usb.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_5v", self.vbus, self.gnd)


class UsbCcStraps(Module):
    def __init__(self) -> None:
        super().__init__("UsbCcStraps")
        self.vbus, self.gnd = Net("VBUS_5V"), Net("DGND")
        self.cc1, self.cc2 = Net("USB_CC1"), Net("USB_CC2")
        self.r1 = self.add(_mk("R_CC1_5K1", R_0805("R_CC1_5K1", "5.1k")))
        self.r2 = self.add(_mk("R_CC2_5K1", R_0805("R_CC2_5K1", "5.1k")))
        self.cin = self.add(_mk("C_VBUS_10U", C_0805("C_VBUS_10U", "10uF")))
        self.r1[1] += self.cc1
        self.r1[2] += self.gnd
        self.r2[1] += self.cc2
        self.r2[2] += self.gnd
        self.cin[1] += self.vbus
        self.cin[2] += self.gnd
        self.pwr = self.declare_interface("pwr_5v", self.vbus, self.gnd)


class Ldo33(Module):
    """5→3.3 V LDO with thermal metadata (safe dissipation for showcase)."""

    def __init__(self) -> None:
        super().__init__("Ldo33")
        self.vin, self.v3v3, self.gnd = Net("VBUS_5V"), Net("3V3"), Net("DGND")
        self.vin.set_voltage(5.0)
        self.v3v3.set_voltage(3.3)
        self.v3v3.set_current(0.25)

        from openhac.stdlib.power import ldo_dissipation_w

        # Modest load so THM-001 passes: (5−3.3)×0.25 ≈ 0.425 W, θJA=50 → ΔT≈21 °C
        pdiss = ldo_dissipation_w(5.0, 3.3, 0.25)
        self.ldo = self.add(_mk("AMS1117_3V3", AMS1117_33))
        # Component() does not copy arbitrary OpenHaC_* keys from offline dicts —
        # stamp thermal metadata onto the live Part fields for THM-001/002.
        part = getattr(self.ldo, "part", None) or self.ldo
        fields = getattr(part, "fields", None)
        if isinstance(fields, dict):
            fields.update(
                {
                    "OpenHaC_Power_W": str(pdiss),
                    "OpenHaC_ThetaJA": "50.0",
                    "OpenHaC_MaxTj": "125.0",
                    "OpenHaC_ThermalVias": "4",
                    "OpenHaC_Copper_cm2": "2.0",
                }
            )
        self.ldo["VIN"] += self.vin
        self.ldo["GND"] += self.gnd
        self.ldo["VOUT"] += self.v3v3

        self.cin = self.add(_mk("C_LDO_IN_10U", C_0805("C_LDO_IN_10U", "10uF")))
        self.cout = self.add(_mk("C_LDO_OUT_10U", C_0805("C_LDO_OUT_10U", "10uF")))
        self.cby = self.add(_mk("C_LDO_OUT_100N", C_0603("C_LDO_OUT_100N", "100nF")))
        self.cin[1] += self.vin
        self.cin[2] += self.gnd
        self.cout[1] += self.v3v3
        self.cout[2] += self.gnd
        self.cby[1] += self.v3v3
        self.cby[2] += self.gnd

        self.pwr_in = self.declare_interface("pwr_5v", self.vin, self.gnd)
        self.pwr_out = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class AnalogGroundIsland(Module):
    """AGND island tied to DGND at a single star point (SIG-016)."""

    def __init__(self) -> None:
        super().__init__("AnalogGroundIsland")
        self.agnd = Net("AGND")
        self.dgnd = Net("DGND")
        self.agnd.set_voltage(0.0)
        # 0 Ω net-tie placeholder (two pads on same mechanical footprint)
        self.tie = self.add(_mk("R_AGND_TIE_0R", R_0805("R_AGND_TIE_0R", "0R")))
        self.tie[1] += self.agnd
        self.tie[2] += self.dgnd
        self.cref = self.add(_mk("C_AGND_100N", C_0603("C_AGND_100N", "100nF")))
        self.v3v3 = Net("3V3")
        self.cref[1] += self.v3v3
        self.cref[2] += self.agnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.dgnd)


class I2cEeprom(Module):
    """EEPROM + I2C pull-ups sized by CTX-003."""

    def __init__(self, rp_ohms: float = 2.2e3) -> None:
        super().__init__("I2cEeprom")
        self.v3v3, self.gnd = Net("3V3"), Net("DGND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.eeprom = self.add(_mk("EEPROM_24LC256", EEPROM_24LC256))
        self.eeprom["VCC"] += self.v3v3
        self.eeprom["VSS"] += self.gnd
        self.eeprom["SDA"] += self.sda
        self.eeprom["SCL"] += self.scl
        for pin in ("A0", "A1", "A2", "WP"):
            self.eeprom[pin] += self.gnd
        self.eeprom.nc_unused_pins()

        # E-series nearest to solver recommendation
        label = "2.2k" if abs(rp_ohms - 2200) < 500 else f"{rp_ohms / 1000:.1f}k"
        self.r_sda = self.add(_mk(f"R_SDA_{label}", R_0805(f"R_SDA_{label}", label)))
        self.r_scl = self.add(_mk(f"R_SCL_{label}", R_0805(f"R_SCL_{label}", label)))
        self.r_sda[1] += self.v3v3
        self.r_sda[2] += self.sda
        self.r_scl[1] += self.v3v3
        self.r_scl[2] += self.scl
        self.cdec = self.add(_mk("C_EE_100N", C_0603("C_EE_100N", "100nF")))
        self.cdec[1] += self.v3v3
        self.cdec[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class Rs485Phy(Module):
    def __init__(self) -> None:
        super().__init__("Rs485Phy")
        self.v3v3, self.gnd = Net("3V3"), Net("DGND")
        self.a, self.b = Net("RS485_A"), Net("RS485_B")
        self.ro, self.di = Net("UART_RX"), Net("UART_TX")
        self.de = Net("RS485_DE")

        self.phy = self.add(_mk("MAX3485", MAX3485))
        self.phy["VCC"] += self.v3v3
        self.phy["GND"] += self.gnd
        self.phy["A"] += self.a
        self.phy["B"] += self.b
        self.phy["RO"] += self.ro
        self.phy["DI"] += self.di
        self.phy["DE"] += self.de
        self.phy["RE"] += self.de  # active-low RE tied to DE for half-duplex
        self.rt = self.add(_mk("R_TERM_120", R_0805("R_TERM_120", "120")))
        self.rt[1] += self.a
        self.rt[2] += self.b
        self.cdec = self.add(_mk("C_RS485_100N", C_0603("C_RS485_100N", "100nF")))
        self.cdec[1] += self.v3v3
        self.cdec[2] += self.gnd
        self.j = self.add(_mk("J_RS485", HEADER_1x04))
        self.j[1] += self.a
        self.j[2] += self.b
        self.j[3] += self.gnd
        self.j[4] += self.v3v3
        self.j.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class StatusLed(Module):
    def __init__(self) -> None:
        super().__init__("StatusLed")
        self.v3v3, self.gnd = Net("3V3"), Net("DGND")
        self.led = self.add(_mk("LED_STATUS", LED_0805("LED_STATUS")))
        self.r = self.add(_mk("R_LED_1K", R_0805("R_LED_1K", "1k")))
        self.r[1] += self.v3v3
        self.r[2] += self.led["A"]
        self.led["K"] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class SpiceProbeDivider(Module):
    """Simple 3V3 → mid → DGND divider for SPICE OP windows."""

    def __init__(self) -> None:
        super().__init__("SpiceProbeDivider")
        self.v3v3, self.gnd = Net("3V3"), Net("DGND")
        self.mid = Net("PROBE_MID")
        self.r1 = self.add(_mk("R_DIV_10K", R_0805("R_DIV_10K", "10k")))
        self.r2 = self.add(_mk("R_DIV_10K_B", R_0805("R_DIV_10K_B", "10k")))
        self.r1[1] += self.v3v3
        self.r1[2] += self.mid
        self.r2[1] += self.mid
        self.r2[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


# ---------------------------------------------------------------------------
# Board assembly
# ---------------------------------------------------------------------------


def build_board() -> Board:
    reset_default_circuit()

    ac = AcMainsInput()
    iso = IsolationBarrier()
    hc = HighCurrent12V()
    usb = UsbJack()
    cc = UsbCcStraps()
    ldo = Ldo33()
    agnd = AnalogGroundIsland()

    from openhac.compiler.context_gen import i2c_pullup_ohms

    rp = i2c_pullup_ohms(mode="fast", bus_capacitance_pf=80.0, vdd=3.3)
    # Pick 2.2k — within solver window for typical Fast-mode buses
    eeprom = I2cEeprom(rp_ohms=2200.0)
    rs485 = Rs485Phy()
    led = StatusLed()
    spice_div = SpiceProbeDivider()

    b = Board(
        (160, 100),
        layers=4,
        board_class="safety_power",
        declared_supply_voltages_v={
            "AC_LINE": 325.0,
            "VIN_12V": 12.0,
            "VBUS_5V": 5.0,
            "3V3": 3.3,
            "SEC_5V": 5.0,  # alias for HV domain pair completeness
        },
        require_cap_voltage_derating_ratio=0.5,
        ambient_operating_temp_c=40.0,
    )
    b.ambient_c = 40.0
    b.stackup = {"er": 4.4, "h_mm": 0.2, "t_mm": 0.035, "layers": 4}

    for m in (ac, iso, hc, usb, cc, ldo, agnd, eeprom, rs485, led, spice_div):
        b.add_module(m)

    # --- Wire interfaces -------------------------------------------------------
    b.connect(ac.iface, iso.pri)
    b.connect(usb.pwr, cc.pwr)
    b.connect(usb.pwr, ldo.pwr_in)
    b.connect(ldo.pwr_out, iso.sec)
    b.connect(ldo.pwr_out, agnd.pwr)
    b.connect(ldo.pwr_out, eeprom.pwr)
    b.connect(ldo.pwr_out, rs485.pwr)
    b.connect(ldo.pwr_out, led.pwr)
    b.connect(ldo.pwr_out, spice_div.pwr)
    # USB CC1/CC2 already share net names across UsbJack / UsbCcStraps

    # --- Power tree / rails / currents (CTX-001, PWR-022/024) -----------------
    b.declare_rail("AC_LINE", voltage_v=325.0)
    b.declare_rail("VIN_12V", voltage_v=12.0, max_amp=10.0)
    b.declare_rail("VBUS_5V", voltage_v=5.0, max_amp=1.0)
    b.declare_rail("3V3", voltage_v=3.3, max_amp=0.5)
    b.set_net_current(hc.vin, 10.0, note="battery / PSU feed")
    b.set_net_current(hc.load, 10.0, note="actuator load")
    b.set_net_current(ldo.v3v3, 0.25, note="logic budget")
    b.set_net_current(usb.vbus, 0.5, note="USB input")

    # --- Net roles / AGND↔DGND (SIG-016) --------------------------------------
    b.declare_net_role(agnd.agnd, "analog_ground")
    b.declare_net_role(ldo.gnd, "digital_ground")
    b.declare_net_merge_hint(agnd.agnd, ldo.gnd, via="0R_star")
    b._agnd_dgnd_tie = {"a": "AGND", "b": "DGND", "via": "R_AGND_TIE_0R"}  # type: ignore[attr-defined]

    # --- Diff pairs / impedance (SIG-010/011) ---------------------------------
    b.declare_diff_pair(usb.dp, usb.dm, zdiff=90.0, length_match_mm=0.15, name="USB2")
    b.declare_diff_pair(rs485.a, rs485.b, zdiff=120.0, length_match_mm=0.5, name="RS485")
    b.declare_controlled_impedance(usb.dp, usb.dm, z0=45.0, geometry="microstrip")
    b.declare_length_match_intent("USB_DP_DM", usb.dp, usb.dm, tolerance_mm=0.15)

    # --- HS / EMI intents (SIG-013…015) ---------------------------------------
    b._high_speed_nets = ["USB_DP", "USB_DM"]  # type: ignore[attr-defined]
    b._hs_edge_clearance_mm = 3.0  # type: ignore[attr-defined]
    b.declare_rf_module_keepout(110.0, 10.0, 25.0, 20.0, note="keep noisy RF zone clear of USB/LDO")
    b.declare_keepout_rect(5.0, 5.0, 20.0, 15.0, purpose="HV_creepage_slot")

    # --- Copper pours / mounting / fiducials (PWR-026, FAB-068) ---------------
    b.declare_copper_pour_intent(hc.vin, layer="F.Cu", purpose="high_current")
    b.declare_copper_pour_intent(hc.pgnd, layer="B.Cu", purpose="power_return")
    b.declare_copper_pour_intent(ldo.gnd, layer="In1.Cu", purpose="ground")
    b.add_fiducials(count=3, inset_mm=5.0)
    b.declare_mounting_hole(5.0, 5.0, 3.2, note="M3")
    b.declare_mounting_hole(155.0, 5.0, 3.2, note="M3")
    b.declare_mounting_hole(5.0, 95.0, 3.2, note="M3")
    b.declare_mounting_hole(155.0, 95.0, 3.2, note="M3")

    # --- Test points / stackup / spice (DOC, SPS) -----------------------------
    b.declare_testpoint(ldo.v3v3)
    b.declare_testpoint(spice_div.mid)
    b.declare_stackup_reference("docs/stackup_template.yaml", role="stackup_documentation")
    b.declare_spice_rail(ldo.v3v3, 3.3)
    b.declare_spice_rail(usb.vbus, 5.0)
    b.declare_spice_ground(ldo.gnd, agnd.agnd)
    b.declare_spice_probe(spice_div.mid, vmin=1.4, vmax=1.9)
    b.declare_spice_island(spice_div, ldo)

    # --- Quality gates / waivers ----------------------------------------------
    b.quality_gates = dict(b.quality_gates or {})
    b.quality_gates.update(
        {
            "require_hv_declarations": True,
            "require_power_net_currents": True,
            "require_decoupling_distance": False,  # placement coords not yet fixed
            "decoupling_max_mm": 3.0,
            "require_agnd_dgnd_tie": True,
        }
    )
    # Document intentional open nets on unused connector pins if any later.
    # b.waive("FAB-021", "demo: unused debug header pins left open", nets=["N/A"])

    b.keep_together(ldo, eeprom, max_center_mm=25.0)
    b.keep_together(usb, cc, max_center_mm=20.0)

    # Stash solver result for the report
    b._i2c_pullup_solution = rp  # type: ignore[attr-defined]
    return b


def run_physics_demo(board: Board, out_dir: Path) -> dict:
    """Execute remediation checks and write design report + HV DRU."""
    out_dir.mkdir(parents=True, exist_ok=True)
    summary: dict = {"ok": True, "sections": {}}

    from openhac.compiler.context_gen import (
        auto_decoupling_intents,
        i2c_pullup_ohms,
        validate_i2c_pullup_value,
    )
    from openhac.compiler.design_report import generate_design_report
    from openhac.compiler.electrical_context import build_electrical_context
    from openhac.compiler.emi_rules import run_emi_checks
    from openhac.compiler.hv_checks import check_hv_declarations
    from openhac.compiler.impedance import emit_impedance_netclasses
    from openhac.compiler.thermal import check_thermal
    from openhac.core.physics import ipc2221_width_mm, vias_required
    from openhac.core.safety_tables import clearance_mm_ipc2221, creepage_mm_iec60664
    from openhac.stdlib.power import ldo_dissipation_w

    # Load
    w10 = ipc2221_width_mm(10.0)
    v10 = vias_required(10.0)
    summary["sections"]["load"] = {
        "width_mm_10A": round(w10, 3),
        "vias_required_10A": v10,
        "ldo_pdiss_w": round(ldo_dissipation_w(5.0, 3.3, 0.25), 3),
    }

    # HV
    check_hv_declarations(board, fabrication=True)
    summary["sections"]["hv"] = {
        "clearance_mm_325V": round(clearance_mm_ipc2221(325.0), 3),
        "creepage_mm_230V_reinforced": round(
            creepage_mm_iec60664(230.0, insulation="reinforced"), 3
        ),
        "dru_bytes": len(getattr(board, "_hv_dru", "") or ""),
    }
    if getattr(board, "_hv_dru", None):
        (out_dir / "showcase.hv.kicad_dru").write_text(board._hv_dru, encoding="utf-8")

    # Impedance
    zclasses = emit_impedance_netclasses(board)
    summary["sections"]["impedance"] = zclasses

    # Thermal
    ctx = build_electrical_context(board)
    board._electrical_context = ctx  # type: ignore[attr-defined]
    therm = check_thermal(board, ctx, fabrication=True)
    summary["sections"]["thermal"] = therm

    # Context
    decap = auto_decoupling_intents(board)
    rp = getattr(board, "_i2c_pullup_solution", None) or i2c_pullup_ohms(
        mode="fast", bus_capacitance_pf=80.0, vdd=3.3
    )
    summary["sections"]["context"] = {
        "auto_decap_intents": len(decap),
        "i2c_pullup": rp,
        "i2c_2k2_ok": validate_i2c_pullup_value(2200.0, rp),
        "net_currents": dict(ctx.net_currents),
        "provenance": dict(ctx.net_current_provenance),
    }

    # EMI (advisory)
    emi = run_emi_checks(board, fabrication=False)
    summary["sections"]["emi"] = emi

    # Design report
    report = generate_design_report(
        board,
        output_path=out_dir / "showcase.design-report.md",
        electrical_context=ctx,
        thermal_results=therm,
    )
    summary["design_report"] = str(report)

    (out_dir / "showcase.summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--out",
        type=Path,
        default=Path("build/audit_remediation_showcase"),
        help="Output directory for design report / HV DRU / summary JSON",
    )
    ap.add_argument(
        "--compile",
        action="store_true",
        help="Also run Board.compile (requires KiCad pcbnew + footprints)",
    )
    args = ap.parse_args(argv)

    board = build_board()
    summary = run_physics_demo(board, args.out)

    print("=== OpenHaC audit-remediation showcase ===")
    print(f"Board: {board.size_mm[0]:.0f}×{board.size_mm[1]:.0f} mm, class={board.board_class}")
    print(f"Modules: {len(board.modules)}")
    load = summary["sections"]["load"]
    print(f"10 A rail → width {load['width_mm_10A']} mm, vias ≥ {load['vias_required_10A']}")
    print(f"LDO P_diss = {load['ldo_pdiss_w']} W @ 40 °C ambient")
    hv = summary["sections"]["hv"]
    print(
        f"HV: clearance {hv['clearance_mm_325V']} mm, "
        f"reinforced creepage {hv['creepage_mm_230V_reinforced']} mm"
    )
    print(f"Impedance netclasses: {len(summary['sections']['impedance'])}")
    print(f"Thermal rows: {len(summary['sections']['thermal'])}")
    ctx = summary["sections"]["context"]
    print(
        f"I2C pull-up window [{ctx['i2c_pullup']['rp_min']:.0f}…{ctx['i2c_pullup']['rp_max']:.0f}] Ω; "
        f"2.2k valid={ctx['i2c_2k2_ok']}"
    )
    print(f"Design report: {summary['design_report']}")
    if summary["sections"]["emi"]:
        print(f"EMI advisories: {len(summary['sections']['emi'])}")

    if args.compile:
        print("Running Board.compile (handoff)…")
        board.compile(
            project_name="audit_remediation_showcase",
            output_dir=str(args.out),
            export_schematic=True,
            auto_route=False,
        )
        print(f"Compile artifacts under {args.out}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
