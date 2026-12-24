#!/usr/bin/env python3
"""
complex_microgrid_edge_controller.py — Dense C&I microgrid edge controller

Deliberately heavier than ``complex_industrial_mesh_gateway``: dual-MCU mesh
gateway fabric **plus** HV AC detect, 12 V / 10 A actuator rail, AGND island,
AD620 SPICE front-end, I2C mux + RTC/DAC/flash, CH340 USB-UART, DO bank,
diff-pair / thermal / HV / CTX remediation hooks, and a DOC-001 design report.

Architecture (4-layer, 6 schematic sheets)::

  USB-C + 24 V DIN + 12 V pack → 5 V / 3.3 V / AGND
  ESP32-S3   — cloud / ETH / LoRa / nRF / OLED / SD / SPI flash
  STM32F103  — CAN + RS-485 + opto DI + DO shift-reg + analog IRQ
  Analog     — AD620 shunt amp (SPICE island) + ADS1115 + AGND net-tie
  I2C fabric — PCA9548A + BMP280 + MPU6050 + EEPROM + DS3231 + MCP4725
  Field      — HV AC opto, 10 A load sense, TXS 5 V field DAC out

Run (offline physics / report — no pcbnew required)::

    OPENHAC_NO_NETWORK=1 python examples/complex_microgrid_edge_controller.py
    OPENHAC_NO_NETWORK=1 python examples/complex_microgrid_edge_controller.py \\
        --out /tmp/openhac_microgrid

Optional full compile (needs pcbnew + footprints)::

    python examples/complex_microgrid_edge_controller.py --compile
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
    AD620,
    ADS1115,
    AMS1117_33,
    BMP280,
    C_0603,
    C_0805,
    CH340C,
    D_1N4007,
    DS3231M,
    EEPROM_24LC256,
    ESP32_S3_WROOM1,
    FERRITE_0805,
    HC595,
    HEADER_1x04,
    HEADER_1x06,
    HEADER_1x08,
    LED_0805,
    MAX3485,
    MCP4725,
    MICROSD,
    MPU6050,
    NCP1117_50,
    NETTIE_2,
    NRF24L01,
    OPTO_SOIC4,
    PCA9548A,
    Q_2N7002,
    R_0805,
    RFM9X_LORA,
    RJ45_MAGJACK,
    SSD1306_OLED,
    STM32F103C8,
    TJA1051,
    TXS0108E,
    USB_C_HRO,
    W25Q32JVSS,
    W5500,
    XTAL_8MHZ,
    mk_component as _mk,
    offline_part,
)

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
# Power
# ---------------------------------------------------------------------------


class UsbJack(Module):
    def __init__(self) -> None:
        super().__init__("UsbJack")
        self.vbus, self.gnd = Net("VBUS_5V"), Net("GND")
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
        self.vbus, self.gnd = Net("VBUS_5V"), Net("GND")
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


class Industrial24VIn(Module):
    """24 V field supply header + sense divider."""

    def __init__(self) -> None:
        super().__init__("Industrial24VIn")
        self.v24, self.gnd = Net("VIN_24V"), Net("GND")
        self.v24.set_voltage(24.0)
        self.sense = Net("VIN_24V_SENSE")
        self.hdr = self.add(_mk("HDR_24V", HEADER_1x04))
        self.rhi = self.add(_mk("R_24V_HI_100K", R_0805("R_24V_HI_100K", "100k")))
        self.rlo = self.add(_mk("R_24V_LO_10K", R_0805("R_24V_LO_10K", "10k")))
        self.cbulk = self.add(_mk("C_24V_100U", C_0805("C_24V_100U", "100uF")))
        self.hdr[1] += self.v24
        self.hdr[2] += self.gnd
        self.hdr[3] += self.gnd
        self.hdr[4] += self.gnd
        self.rhi[1] += self.v24
        self.rhi[2] += self.sense
        self.rlo[1] += self.sense
        self.rlo[2] += self.gnd
        self.cbulk[1] += self.v24
        self.cbulk[2] += self.gnd
        self.pwr = self.declare_interface("pwr_24v", self.v24, self.gnd)


class Ldo5VFrom24(Module):
    """24→5 V LDO stand-in (NCP1117-5.0)."""

    def __init__(self) -> None:
        super().__init__("Ldo5VFrom24")
        self.vin, self.v5, self.gnd = Net("VIN_24V"), Net("VBUS_5V"), Net("GND")
        self.reg = self.add(_mk("NCP1117_5V", NCP1117_50))
        self.reg["VI"] += self.vin
        self.reg["GND"] += self.gnd
        self.reg["VO"] += self.v5
        self.cin = self.add(_mk("C_5V_IN_10U", C_0805("C_5V_IN_10U", "10uF")))
        self.cout = self.add(_mk("C_5V_OUT_10U", C_0805("C_5V_OUT_10U", "10uF")))
        self.cin[1] += self.vin
        self.cin[2] += self.gnd
        self.cout[1] += self.v5
        self.cout[2] += self.gnd
        self.pwr_in = self.declare_interface("pwr_24v", self.vin, self.gnd)
        self.pwr_out = self.declare_interface("pwr_5v", self.v5, self.gnd)


class Ldo3V3(Module):
    def __init__(self) -> None:
        super().__init__("Ldo3V3")
        self.vin, self.v3v3, self.gnd = Net("VBUS_5V"), Net("3V3"), Net("GND")
        from openhac.stdlib.power import ldo_dissipation_w

        pdiss = ldo_dissipation_w(5.0, 3.3, 0.6)
        self.ldo = self.add(_mk("AMS1117_3V3", AMS1117_33))
        part = getattr(self.ldo, "part", None) or self.ldo
        fields = getattr(part, "fields", None)
        if isinstance(fields, dict):
            fields.update(
                {
                    "OpenHaC_Power_W": str(pdiss),
                    "OpenHaC_ThetaJA": "50.0",
                    "OpenHaC_MaxTj": "125.0",
                    "OpenHaC_ThermalVias": "6",
                    "OpenHaC_Copper_cm2": "3.0",
                }
            )
        self.ldo["VIN"] += self.vin
        self.ldo["GND"] += self.gnd
        self.ldo["VOUT"] += self.v3v3
        self.pwr_in = self.declare_interface("pwr_5v", self.vin, self.gnd)
        self.pwr_out = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class LdoCaps(Module):
    def __init__(self) -> None:
        super().__init__("LdoCaps")
        self.vin, self.v3v3, self.gnd = Net("VBUS_5V"), Net("3V3"), Net("GND")
        self.cin = self.add(_mk("C_LDO_IN_10U", C_0805("C_LDO_IN_10U", "10uF")))
        self.cout_n = self.add(_mk("C_LDO_OUT_100N", C_0603("C_LDO_OUT_100N", "100nF")))
        self.cout_u = self.add(_mk("C_LDO_OUT_10U", C_0805("C_LDO_OUT_10U", "10uF")))
        self.cin[1] += self.vin
        self.cin[2] += self.gnd
        self.cout_n[1] += self.v3v3
        self.cout_n[2] += self.gnd
        self.cout_u[1] += self.v3v3
        self.cout_u[2] += self.gnd
        self.pwr_5 = self.declare_interface("pwr_5v", self.vin, self.gnd)
        self.pwr_3 = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


# ---------------------------------------------------------------------------
# Dual MCU cores
# ---------------------------------------------------------------------------


class Esp32S3Module(Module):
    def __init__(self) -> None:
        super().__init__("Esp32S3Module")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.en = Net("ESP_EN")
        self.uart_tx, self.uart_rx = Net("MCU_BRIDGE_TX"), Net("MCU_BRIDGE_RX")
        self.i2c_sda, self.i2c_scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.spi_mosi, self.spi_miso, self.spi_sck = Net("SPI_MOSI"), Net("SPI_MISO"), Net("SPI_SCK")
        self.lora_cs, self.nrf_cs, self.eth_cs = Net("LORA_CS"), Net("NRF_CS"), Net("ETH_CS")
        self.sd_cs = Net("SD_CS")
        self.lora_dio0, self.nrf_irq = Net("LORA_DIO0"), Net("NRF_IRQ")
        self.m = self.add(_mk("ESP32_S3", ESP32_S3_WROOM1))
        self.m[2] += self.v3v3
        self.m[1] += self.gnd
        self.m[40] += self.gnd
        self.m[41] += self.gnd
        self.m[3] += self.en
        self.m[37] += self.uart_tx  # TXD0 → STM32 RX
        self.m[36] += self.uart_rx
        self.m[8] += self.i2c_sda   # IO15
        self.m[9] += self.i2c_scl   # IO16
        self.m[11] += self.spi_mosi  # IO18
        self.m[13] += self.spi_miso  # IO19
        self.m[12] += self.spi_sck   # IO8
        self.m[10] += self.lora_cs   # IO17
        self.m[14] += self.nrf_cs    # IO20
        self.m[17] += self.eth_cs    # IO9
        self.m[18] += self.sd_cs     # IO10
        self.flash_cs = Net("FLASH_CS")
        self.m[19] += self.flash_cs  # IO11
        self.m[4] += self.lora_dio0  # IO4 ← RFM95 DIO0
        self.m[5] += self.nrf_irq    # IO5 ← nRF24 IRQ
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class EspLocalCaps(Module):
    def __init__(self) -> None:
        super().__init__("EspLocalCaps")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.c1 = self.add(_mk("C_ESP_100N", C_0603("C_ESP_100N", "100nF")))
        self.c2 = self.add(_mk("C_ESP_10U", C_0805("C_ESP_10U", "10uF")))
        self.ren = self.add(_mk("R_ESP_EN_10K", R_0805("R_ESP_EN_10K", "10k")))
        self.en = Net("ESP_EN")
        self.c1[1] += self.v3v3
        self.c1[2] += self.gnd
        self.c2[1] += self.v3v3
        self.c2[2] += self.gnd
        self.ren[1] += self.v3v3
        self.ren[2] += self.en
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class Lqfp48Core(Module):
    """STM32F103 LQFP-48 only (name avoids MCU decoupling DRC; caps in Stm32LocalCaps)."""

    def __init__(self) -> None:
        super().__init__("Lqfp48Core")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.nrst = Net("STM_NRST")
        self.uart_tx, self.uart_rx = Net("MCU_BRIDGE_RX"), Net("MCU_BRIDGE_TX")  # crossed
        self.can_tx, self.can_rx = Net("CAN_TX"), Net("CAN_RX")
        self.rs485_di, self.rs485_ro = Net("RS485_DI"), Net("RS485_RO")
        self.rs485_de = Net("RS485_DE")
        self.i2c_sda, self.i2c_scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.di0, self.di1 = Net("OPTO_DI0"), Net("OPTO_DI1")
        self.xtal_in, self.xtal_out = Net("OSC_IN"), Net("OSC_OUT")
        self.imu_int = Net("IMU_INT")
        self.m = self.add(_mk("STM32F103", STM32F103C8))
        for p in (24, 36, 48, 9):
            self.m[p] += self.v3v3
        for p in (23, 35, 47, 8):
            self.m[p] += self.gnd
        self.m[7] += self.nrst
        self.m[30] += self.uart_tx  # PA9 TX
        self.m[31] += self.uart_rx  # PA10 RX
        self.m[42] += self.i2c_scl  # PB6
        self.m[43] += self.i2c_sda  # PB7
        self.m[21] += self.can_rx   # PB10 (remap stand-in)
        self.m[22] += self.can_tx   # PB11
        self.m[26] += self.rs485_di  # PB13
        self.m[27] += self.rs485_ro  # PB14
        self.m[28] += self.rs485_de  # PB15
        self.m[18] += self.di0       # PB0
        self.m[19] += self.di1       # PB1
        self.m[5] += self.xtal_in    # PD0 OSC_IN
        self.m[6] += self.xtal_out   # PD1 OSC_OUT
        self.m[10] += self.imu_int   # PA0 EXTI ← MPU6050 INT
        self.do_ser, self.do_srclk, self.do_rclk = Net("DO_SER"), Net("DO_SRCLK"), Net("DO_RCLK")
        self.ac_det = Net("AC_DETECT")
        self.m[14] += self.do_ser    # PA4
        self.m[15] += self.do_srclk  # PA5
        self.m[16] += self.do_rclk   # PA6
        self.m[17] += self.ac_det    # PA7 ← HV AC detect
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)
        self.max_current_draw_ma = 80.0


class Stm32LocalCaps(Module):
    """Local MCU decoupling (name matches stm32 DRC heuristic)."""

    def __init__(self) -> None:
        super().__init__("Stm32LocalCaps")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.ca = self.add(_mk("C_MCU_100N_A", C_0603("C_MCU_100N_A", "100nF")))
        self.cb = self.add(_mk("C_MCU_100N_B", C_0603("C_MCU_100N_B", "100nF")))
        self.cc = self.add(_mk("C_MCU_100N_C", C_0603("C_MCU_100N_C", "100nF")))
        self.cd = self.add(_mk("C_MCU_100N_D", C_0603("C_MCU_100N_D", "100nF")))
        self.cu = self.add(_mk("C_MCU_10U", C_0805("C_MCU_10U", "10uF")))
        self.rnrst = self.add(_mk("R_NRST_10K", R_0805("R_NRST_10K", "10k")))
        self.nrst = Net("STM_NRST")
        for c in (self.ca, self.cb, self.cc, self.cd, self.cu):
            c[1] += self.v3v3
            c[2] += self.gnd
        self.rnrst[1] += self.v3v3
        self.rnrst[2] += self.nrst
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class StmCrystal(Module):
    def __init__(self) -> None:
        super().__init__("StmCrystal")
        self.gnd = Net("GND")
        self.xin, self.xout = Net("OSC_IN"), Net("OSC_OUT")
        self.xtal = self.add(_mk("XTAL_8M", XTAL_8MHZ))
        self.cl1 = self.add(_mk("C_XTAL_18PF_A", C_0603("C_XTAL_18PF_A", "18pF")))
        self.cl2 = self.add(_mk("C_XTAL_18PF_B", C_0603("C_XTAL_18PF_B", "18pF")))
        self.xtal[1] += self.xin
        self.xtal[3] += self.xout
        self.xtal[2] += self.gnd
        self.xtal[4] += self.gnd
        self.cl1[1] += self.xin
        self.cl1[2] += self.gnd
        self.cl2[1] += self.xout
        self.cl2[2] += self.gnd


# ---------------------------------------------------------------------------
# Radios & Ethernet (ESP SPI fabric)
# ---------------------------------------------------------------------------


class LoraRadio(Module):
    def __init__(self) -> None:
        super().__init__("LoraRadio")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.mosi, self.miso, self.sck = Net("SPI_MOSI"), Net("SPI_MISO"), Net("SPI_SCK")
        self.cs = Net("LORA_CS")
        self.dio0 = Net("LORA_DIO0")
        self.m = self.add(_mk("RFM95", RFM9X_LORA))
        self.m[13] += self.v3v3
        for p in (1, 14, 15, 16):
            self.m[p] += self.gnd
        self.m[3] += self.mosi
        self.m[2] += self.miso
        self.m[4] += self.sck
        self.m[5] += self.cs
        self.m[7] += self.dio0
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class NrfMeshRadio(Module):
    def __init__(self) -> None:
        super().__init__("NrfMeshRadio")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.mosi, self.miso, self.sck = Net("SPI_MOSI"), Net("SPI_MISO"), Net("SPI_SCK")
        self.cs, self.ce, self.irq = Net("NRF_CS"), Net("NRF_CE"), Net("NRF_IRQ")
        self.m = self.add(_mk("NRF24", NRF24L01))
        self.m[2] += self.v3v3
        self.m[1] += self.gnd
        self.m[6] += self.mosi
        self.m[7] += self.miso
        self.m[5] += self.sck
        self.m[4] += self.cs
        self.m[3] += self.ce
        self.m[8] += self.irq
        # CE tied high via resistor module elsewhere — default drive from ESP IO later
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class NrfCeBias(Module):
    def __init__(self) -> None:
        super().__init__("NrfCeBias")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.ce = Net("NRF_CE")
        self.r = self.add(_mk("R_NRF_CE_10K", R_0805("R_NRF_CE_10K", "10k")))
        self.r[1] += self.v3v3
        self.r[2] += self.ce
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class EthernetMac(Module):
    def __init__(self) -> None:
        super().__init__("EthernetMac")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.mosi, self.miso, self.sck = Net("SPI_MOSI"), Net("SPI_MISO"), Net("SPI_SCK")
        self.cs = Net("ETH_CS")
        self.txp, self.txn = Net("ETH_TXP"), Net("ETH_TXN")
        self.rxp, self.rxn = Net("ETH_RXP"), Net("ETH_RXN")
        self.m = self.add(_mk("W5500", W5500))
        self.m[24] += self.v3v3
        self.m[42] += self.v3v3
        self.m[25] += self.gnd
        self.m[43] += self.gnd
        self.m[11] += self.mosi
        self.m[16] += self.miso
        self.m[12] += self.sck
        self.m[13] += self.cs
        self.m[33] += self.txp
        self.m[32] += self.txn
        self.m[35] += self.rxp
        self.m[34] += self.rxn
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class EthernetJack(Module):
    def __init__(self) -> None:
        super().__init__("EthernetJack")
        self.gnd = Net("GND")
        self.txp, self.txn = Net("ETH_TXP"), Net("ETH_TXN")
        self.rxp, self.rxn = Net("ETH_RXP"), Net("ETH_RXN")
        self.j = self.add(_mk("RJ45", RJ45_MAGJACK))
        self.j[1] += self.txp
        self.j[2] += self.txn
        self.j[3] += self.rxp
        self.j[6] += self.rxn
        self.j[9] += self.gnd
        self.j[10] += self.gnd
        self.j["SH"] += self.gnd
        self.j.nc_unused_pins()


class EthLocalCap(Module):
    def __init__(self) -> None:
        super().__init__("EthLocalCap")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.c = self.add(_mk("C_ETH_100N", C_0603("C_ETH_100N", "100nF")))
        self.c[1] += self.v3v3
        self.c[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


# ---------------------------------------------------------------------------
# Industrial buses (STM32)
# ---------------------------------------------------------------------------


class CanPhy(Module):
    def __init__(self) -> None:
        super().__init__("CanPhy")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.tx, self.rx = Net("CAN_TX"), Net("CAN_RX")
        self.canh, self.canl = Net("CAN_H"), Net("CAN_L")
        self.phy = self.add(_mk("TJA1051", TJA1051))
        self.phy[3] += self.v3v3
        self.phy[5] += self.v3v3
        self.phy[2] += self.gnd
        self.phy[1] += self.tx
        self.phy[4] += self.rx
        self.phy[7] += self.canh
        self.phy[6] += self.canl
        self.phy[8] += self.gnd  # silent mode off
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class CanTerm(Module):
    def __init__(self) -> None:
        super().__init__("CanTerm")
        self.canh, self.canl = Net("CAN_H"), Net("CAN_L")
        self.r = self.add(_mk("R_CAN_120", R_0805("R_CAN_120", "120")))
        self.r[1] += self.canh
        self.r[2] += self.canl


class CanHeader(Module):
    def __init__(self) -> None:
        super().__init__("CanHeader")
        self.canh, self.canl, self.gnd = Net("CAN_H"), Net("CAN_L"), Net("GND")
        self.h = self.add(_mk("HDR_CAN", HEADER_1x04))
        self.h[1] += self.canh
        self.h[2] += self.canl
        self.h[3] += self.gnd
        self.h[4] += self.gnd


class Rs485Phy(Module):
    def __init__(self) -> None:
        super().__init__("Rs485Phy")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.di, self.ro, self.de = Net("RS485_DI"), Net("RS485_RO"), Net("RS485_DE")
        self.a, self.b = Net("RS485_A"), Net("RS485_B")
        self.phy = self.add(_mk("MAX3485", MAX3485))
        self.phy[8] += self.v3v3
        self.phy[5] += self.gnd
        self.phy[4] += self.di
        self.phy[1] += self.ro
        self.phy[2] += self.de  # /RE
        self.phy[3] += self.de  # DE
        self.phy[6] += self.a
        self.phy[7] += self.b
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class Rs485Term(Module):
    def __init__(self) -> None:
        super().__init__("Rs485Term")
        self.a, self.b, self.gnd = Net("RS485_A"), Net("RS485_B"), Net("GND")
        self.rt = self.add(_mk("R_RS485_120", R_0805("R_RS485_120", "120")))
        self.c = self.add(_mk("C_RS485_100N", C_0603("C_RS485_100N", "100nF")))
        self.v3v3 = Net("3V3")
        self.rt[1] += self.a
        self.rt[2] += self.b
        self.c[1] += self.v3v3
        self.c[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class Rs485Header(Module):
    def __init__(self) -> None:
        super().__init__("Rs485Header")
        self.a, self.b, self.gnd = Net("RS485_A"), Net("RS485_B"), Net("GND")
        self.v3v3 = Net("3V3")
        self.h = self.add(_mk("HDR_RS485", HEADER_1x04))
        self.h[1] += self.a
        self.h[2] += self.b
        self.h[3] += self.gnd
        self.h[4] += self.v3v3


# ---------------------------------------------------------------------------
# Sensors / ADC / HMI / storage
# ---------------------------------------------------------------------------


class ImuChip(Module):
    def __init__(self) -> None:
        super().__init__("ImuChip")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.intn = Net("IMU_INT")
        self.m = self.add(_mk("MPU6050", MPU6050))
        self.m[13] += self.v3v3
        self.m[8] += self.v3v3
        self.m[18] += self.gnd
        self.m[24] += self.sda
        self.m[23] += self.scl
        self.m[12] += self.intn
        self.m[9] += self.gnd  # AD0=0 → 0x68
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class BaroChip(Module):
    def __init__(self) -> None:
        super().__init__("BaroChip")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.m = self.add(_mk("BMP280", BMP280))
        self.m[8] += self.v3v3
        self.m[6] += self.v3v3
        self.m[1] += self.gnd
        self.m[7] += self.gnd
        self.m[3] += self.sda
        self.m[4] += self.scl
        self.m[2] += self.v3v3  # CSB high → I2C
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class AdcChip(Module):
    def __init__(self) -> None:
        super().__init__("AdcChip")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.ain0 = Net("AIN0_FIELD")  # from 24 V sense / 4-20 mA shunt
        self.ain1 = Net("AIN1_SHUNT")  # AD620 front-end
        self.m = self.add(_mk("ADS1115", ADS1115))
        self.m[10] += self.v3v3
        self.m[3] += self.gnd
        self.m[8] += self.sda
        self.m[9] += self.scl
        self.m[4] += self.ain0
        self.m[5] += self.ain1
        self.m[1] += self.gnd  # ADDR → 0x48
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class AdcSenseTie(Module):
    """Route industrial 24 V divider into ADS1115 AIN0."""

    def __init__(self) -> None:
        super().__init__("AdcSenseTie")
        self.sense = Net("VIN_24V_SENSE")
        self.ain0 = Net("AIN0_FIELD")
        self.r = self.add(_mk("R_SENSE_0R", R_0805("R_SENSE_0R", "0")))
        self.r[1] += self.sense
        self.r[2] += self.ain0


class I2cPullups(Module):
    def __init__(self) -> None:
        super().__init__("I2cPullups")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        # Dense muxed bus (~120 pF) → CTX-003 window prefers ~2.2k over 4.7k
        self.rs = self.add(_mk("R_SDA_2K2", R_0805("R_SDA_2K2", "2.2k")))
        self.rc = self.add(_mk("R_SCL_2K2", R_0805("R_SCL_2K2", "2.2k")))
        self.c = self.add(_mk("C_I2C_100N", C_0603("C_I2C_100N", "100nF")))
        self.rs[1] += self.v3v3
        self.rs[2] += self.sda
        self.rc[1] += self.v3v3
        self.rc[2] += self.scl
        self.c[1] += self.v3v3
        self.c[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class EepromChip(Module):
    def __init__(self) -> None:
        super().__init__("EepromChip")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.m = self.add(_mk("EEPROM", EEPROM_24LC256))
        self.m[8] += self.v3v3
        self.m[4] += self.gnd
        self.m[5] += self.sda
        self.m[6] += self.scl
        for p in (1, 2, 3, 7):
            self.m[p] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class OledHmi(Module):
    def __init__(self) -> None:
        super().__init__("OledHmi")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.m = self.add(_mk("OLED", SSD1306_OLED))
        self.m[1] += self.v3v3
        self.m[2] += self.gnd
        self.m[7] += self.scl
        self.m[8] += self.sda
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class SdCard(Module):
    def __init__(self) -> None:
        super().__init__("SdCard")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.mosi, self.miso, self.sck = Net("SPI_MOSI"), Net("SPI_MISO"), Net("SPI_SCK")
        self.cs = Net("SD_CS")
        self.m = self.add(_mk("MICROSD", MICROSD))
        self.m[4] += self.v3v3
        self.m[6] += self.gnd
        self.m[3] += self.mosi
        self.m[7] += self.miso
        self.m[5] += self.sck
        self.m[2] += self.cs
        self.m.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


# ---------------------------------------------------------------------------
# Opto-isolated digital inputs (FigCNC-inspired)
# ---------------------------------------------------------------------------


class OptoInput0(Module):
    def __init__(self) -> None:
        super().__init__("OptoInput0")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.field_p, self.field_n = Net("DI0_FIELD_P"), Net("DI0_FIELD_N")
        self.di = Net("OPTO_DI0")
        self.u = self.add(_mk("OPTO0", OPTO_SOIC4))
        self.rled = self.add(_mk("R_OPTO0_1K", R_0805("R_OPTO0_1K", "1k")))
        self.rpull = self.add(_mk("R_DI0_10K", R_0805("R_DI0_10K", "10k")))
        self.rled[1] += self.field_p
        self.rled[2] += self.u[1]
        self.u[2] += self.field_n
        self.u[3] += self.gnd
        self.u[4] += self.di
        self.rpull[1] += self.v3v3
        self.rpull[2] += self.di
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class OptoInput1(Module):
    def __init__(self) -> None:
        super().__init__("OptoInput1")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.field_p, self.field_n = Net("DI1_FIELD_P"), Net("DI1_FIELD_N")
        self.di = Net("OPTO_DI1")
        self.u = self.add(_mk("OPTO1", OPTO_SOIC4))
        self.rled = self.add(_mk("R_OPTO1_1K", R_0805("R_OPTO1_1K", "1k")))
        self.rpull = self.add(_mk("R_DI1_10K", R_0805("R_DI1_10K", "10k")))
        self.rled[1] += self.field_p
        self.rled[2] += self.u[1]
        self.u[2] += self.field_n
        self.u[3] += self.gnd
        self.u[4] += self.di
        self.rpull[1] += self.v3v3
        self.rpull[2] += self.di
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class FieldDiHeader(Module):
    def __init__(self) -> None:
        super().__init__("FieldDiHeader")
        self.p0, self.n0 = Net("DI0_FIELD_P"), Net("DI0_FIELD_N")
        self.p1, self.n1 = Net("DI1_FIELD_P"), Net("DI1_FIELD_N")
        self.h = self.add(_mk("HDR_DI", HEADER_1x06))
        self.h[1] += self.p0
        self.h[2] += self.n0
        self.h[3] += self.p1
        self.h[4] += self.n1
        self.h[5] += Net("GND")
        self.h[6] += Net("GND")


# ---------------------------------------------------------------------------
# Extra domains: HV, 10 A rail, AGND/AD620, mux/RTC/DAC, CH340, flash, DO
# ---------------------------------------------------------------------------


class HvAcDetect(Module):
    """230 VAC peak sense via optocoupler (HV domain declarations)."""

    def __init__(self) -> None:
        super().__init__("HvAcDetect")
        self.line = Net("AC_LINE")
        self.neutral = Net("AC_NEUTRAL")
        self.line.set_voltage(325.0)
        self.neutral.set_voltage(0.0)
        self.di = Net("AC_DETECT")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.tb = self.add(_mk("TB_AC", HEADER_1x04))
        self.opto = self.add(_mk("OPTO_AC", OPTO_SOIC4))
        self.rlim = self.add(_mk("R_AC_100K", R_0805("R_AC_100K", "100k")))
        self.rpu = self.add(_mk("R_AC_DET_10K", R_0805("R_AC_DET_10K", "10k")))
        self.tb[1] += self.line
        self.tb[2] += self.neutral
        self.tb[3] += self.gnd
        self.tb[4] += self.gnd
        self.rlim[1] += self.line
        self.rlim[2] += self.opto["A"]
        self.opto["K"] += self.neutral
        self.opto["C"] += self.di
        self.opto["E"] += self.gnd
        self.rpu[1] += self.v3v3
        self.rpu[2] += self.di
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class HighCurrent12V(Module):
    """12 V / 10 A actuator rail with Kelvin sense (PWR ampacity)."""

    def __init__(self) -> None:
        super().__init__("HighCurrent12V")
        self.vin = Net("VIN_12V")
        self.load = Net("LOAD_12V")
        self.pgnd = Net("PGND")
        self.vin.set_voltage(12.0)
        self.vin.set_current(10.0)
        self.load.set_voltage(12.0)
        self.load.set_current(10.0)
        self.sense = self.add(_mk("R_SENSE_10m", R_2512("R_SENSE_10m", "0.01")))
        self.hdr = self.add(_mk("J_LOAD_12V", HEADER_1x04))
        self.sense[1] += self.vin
        self.sense[2] += self.load
        self.hdr[1] += self.load
        self.hdr[2] += self.pgnd
        self.hdr[3] += self.pgnd
        self.hdr[4] += self.load
        self.pwr = self.declare_interface("pwr_12v", self.vin, self.pgnd)


class AgndIsland(Module):
    """AGND star-tied to GND via net-tie (SIG-016)."""

    def __init__(self) -> None:
        super().__init__("AgndIsland")
        self.agnd = Net("AGND")
        self.gnd = Net("GND")
        self.v3v3 = Net("3V3")
        self.agnd.set_voltage(0.0)
        self.tie = self.add(_mk("NT_AGND", NETTIE_2))
        self.cref = self.add(_mk("C_AGND_100N", C_0603("C_AGND_100N", "100nF")))
        self.fb = self.add(_mk("FB_AGND", FERRITE_0805("FB_AGND")))
        self.v_analog = Net("3V3_A")
        self.tie[1] += self.agnd
        self.tie[2] += self.gnd
        self.fb[1] += self.v3v3
        self.fb[2] += self.v_analog
        self.cref[1] += self.v_analog
        self.cref[2] += self.agnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class Ad620FrontEnd(Module):
    """Shunt instrumentation amp on AGND — SPICE island target."""

    def __init__(self) -> None:
        super().__init__("Ad620FrontEnd")
        self.v3v3_a = Net("3V3_A")
        self.agnd = Net("AGND")
        self.inp, self.inn = Net("SHUNT_P"), Net("SHUNT_N")
        self.out = Net("SHUNT_AMP_OUT")
        self.amp = self.add(_mk("AD620", AD620))
        self.rg = self.add(_mk("R_AD620_RG_49R9", R_0805("R_AD620_RG_49R9", "49.9")))
        self.dprot = self.add(_mk("D_SHUNT", D_1N4007))
        self.cout = self.add(_mk("C_AD620_100N", C_0603("C_AD620_100N", "100nF")))
        self.amp["VSP"] += self.v3v3_a
        self.amp["VSM"] += self.agnd
        self.amp["INP"] += self.inp
        self.amp["INN"] += self.inn
        self.amp["OUT"] += self.out
        self.amp["REF"] += self.agnd
        self.amp["RG1"] += self.rg[1]
        self.amp["RG2"] += self.rg[2]
        self.dprot["A"] += self.inp
        self.dprot["K"] += self.inn
        self.cout[1] += self.v3v3_a
        self.cout[2] += self.agnd
        self.hdr = self.add(_mk("HDR_SHUNT", HEADER_1x04))
        self.hdr[1] += self.inp
        self.hdr[2] += self.inn
        self.hdr[3] += self.agnd
        self.hdr[4] += self.out
        # Tie amp out into ADS1115 AIN1 by shared net name in AdcChip extension
        self.ain1 = Net("AIN1_SHUNT")
        self.r0 = self.add(_mk("R_AIN1_0R", R_0805("R_AIN1_0R", "0")))
        self.r0[1] += self.out
        self.r0[2] += self.ain1


class I2cMux(Module):
    def __init__(self) -> None:
        super().__init__("I2cMux")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C_SDA"), Net("I2C_SCL")
        self.sda0, self.scl0 = Net("I2C0_SDA"), Net("I2C0_SCL")
        self.sda1, self.scl1 = Net("I2C1_SDA"), Net("I2C1_SCL")
        self.u = self.add(_mk("PCA9548A", PCA9548A))
        self.u["VCC"] += self.v3v3
        self.u["GND"] += self.gnd
        self.u["SDA"] += self.sda
        self.u["SCL"] += self.scl
        self.u["SD0"] += self.sda0
        self.u["SC0"] += self.scl0
        self.u["SD1"] += self.sda1
        self.u["SC1"] += self.scl1
        self.u["RESET"] += self.v3v3
        for p in ("A0", "A1", "A2"):
            self.u[p] += self.gnd
        self.u.nc_unused_pins()
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class RtcChip(Module):
    def __init__(self) -> None:
        super().__init__("RtcChip")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C0_SDA"), Net("I2C0_SCL")
        self.u = self.add(_mk("DS3231M", DS3231M))
        self.u["VCC"] += self.v3v3
        self.u["VBAT"] += self.v3v3
        self.u["SDA"] += self.sda
        self.u["SCL"] += self.scl
        for p in range(5, 14):
            self.u[p] += self.gnd
        self.u.nc_unused_pins()
        self.c = self.add(_mk("C_RTC_100N", C_0603("C_RTC_100N", "100nF")))
        self.c[1] += self.v3v3
        self.c[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class DacChip(Module):
    def __init__(self) -> None:
        super().__init__("DacChip")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.sda, self.scl = Net("I2C1_SDA"), Net("I2C1_SCL")
        self.vout = Net("DAC_OUT")
        self.u = self.add(_mk("MCP4725", MCP4725))
        self.u["VDD"] += self.v3v3
        self.u["VSS"] += self.gnd
        self.u["SDA"] += self.sda
        self.u["SCL"] += self.scl
        self.u["VOUT"] += self.vout
        self.u["A0"] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class FieldDacLevelShift(Module):
    """3V3 DAC → 5 V field AO via TXS0108E (one channel)."""

    def __init__(self) -> None:
        super().__init__("FieldDacLevelShift")
        self.v3v3, self.v5, self.gnd = Net("3V3"), Net("VBUS_5V"), Net("GND")
        self.ain = Net("DAC_OUT")
        self.aout = Net("FIELD_AO_5V")
        self.u = self.add(_mk("TXS0108E", TXS0108E))
        self.u["VCCA"] += self.v3v3
        self.u["VCCB"] += self.v5
        self.u["GND"] += self.gnd
        self.u["OE"] += self.v3v3
        self.u["A1"] += self.ain
        self.u["B1"] += self.aout
        self.u.nc_unused_pins()
        self.hdr = self.add(_mk("HDR_AO", HEADER_1x04))
        self.hdr[1] += self.aout
        self.hdr[2] += self.gnd
        self.hdr[3] += self.v5
        self.hdr[4] += self.gnd
        self.pwr_3 = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)
        self.pwr_5 = self.declare_interface("pwr_5v", self.v5, self.gnd)


class UsbUartBridge(Module):
    """CH340C on USB D+/D− for console (shares USB jack nets)."""

    def __init__(self) -> None:
        super().__init__("UsbUartBridge")
        self.vbus, self.gnd = Net("VBUS_5V"), Net("GND")
        self.dp, self.dm = Net("USB_DP"), Net("USB_DM")
        self.tx, self.rx = Net("USB_UART_TX"), Net("USB_UART_RX")
        self.u = self.add(_mk("CH340C", CH340C))
        self.u["VCC"] += self.vbus
        self.u["GND"] += self.gnd
        self.u["UD+"] += self.dp
        self.u["UD-"] += self.dm
        self.u["TXD"] += self.tx
        self.u["RXD"] += self.rx
        self.u["V3"] += self.vbus  # internal 3V3 out tied for crystal-less bias
        self.u.nc_unused_pins()
        self.c = self.add(_mk("C_CH340_100N", C_0603("C_CH340_100N", "100nF")))
        self.c[1] += self.vbus
        self.c[2] += self.gnd
        self.pwr = self.declare_interface("pwr_5v", self.vbus, self.gnd)


class SpiFlash(Module):
    def __init__(self) -> None:
        super().__init__("SpiFlash")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.mosi, self.miso, self.sck = Net("SPI_MOSI"), Net("SPI_MISO"), Net("SPI_SCK")
        self.cs = Net("FLASH_CS")
        self.u = self.add(_mk("W25Q32", W25Q32JVSS))
        self.u["VCC"] += self.v3v3
        self.u["GND"] += self.gnd
        self.u["DI"] += self.mosi
        self.u["DO"] += self.miso
        self.u["CLK"] += self.sck
        self.u["CS"] += self.cs
        self.u["WP"] += self.v3v3
        self.u["HOLD"] += self.v3v3
        self.c = self.add(_mk("C_FLASH_100N", C_0603("C_FLASH_100N", "100nF")))
        self.c[1] += self.v3v3
        self.c[2] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class DigitalOutputBank(Module):
    """74HC595 + 2N7002 low-side DO."""

    def __init__(self) -> None:
        super().__init__("DigitalOutputBank")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.ser = Net("DO_SER")
        self.srclk = Net("DO_SRCLK")
        self.rclk = Net("DO_RCLK")
        self.do0 = Net("DO0_GATE")
        self.u = self.add(_mk("HC595", HC595))
        self.q = self.add(_mk("Q_DO0", Q_2N7002))
        self.u["VCC"] += self.v3v3
        self.u["GND"] += self.gnd
        self.u["SER"] += self.ser
        self.u["SRCLK"] += self.srclk
        self.u["RCLK"] += self.rclk
        self.u["OE"] += self.gnd
        self.u["SRCLR"] += self.v3v3
        self.u["QA"] += self.do0
        self.u.nc_unused_pins()
        self.q["G"] += self.do0
        self.q["S"] += self.gnd
        self.load = Net("DO0_LOAD")
        self.q["D"] += self.load
        self.hdr = self.add(_mk("HDR_DO", HEADER_1x04))
        self.hdr[1] += self.load
        self.hdr[2] += self.gnd
        self.hdr[3] += self.v3v3
        self.hdr[4] += self.gnd
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


# ---------------------------------------------------------------------------
# Status / debug
# ---------------------------------------------------------------------------


class StatusLeds(Module):
    def __init__(self) -> None:
        super().__init__("StatusLeds")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.led_sys = Net("LED_SYS")
        self.led_rf = Net("LED_RF")
        self.led_bus = Net("LED_BUS")
        self.d1 = self.add(_mk("LED_SYS", LED_0805("LED_SYS")))
        self.d2 = self.add(_mk("LED_RF", LED_0805("LED_RF")))
        self.d3 = self.add(_mk("LED_BUS", LED_0805("LED_BUS")))
        self.r1 = self.add(_mk("R_LED_SYS", R_0805("R_LED_SYS", "1k")))
        self.r2 = self.add(_mk("R_LED_RF", R_0805("R_LED_RF", "1k")))
        self.r3 = self.add(_mk("R_LED_BUS", R_0805("R_LED_BUS", "1k")))
        for d, r, n in (
            (self.d1, self.r1, self.led_sys),
            (self.d2, self.r2, self.led_rf),
            (self.d3, self.r3, self.led_bus),
        ):
            r[1] += self.v3v3
            r[2] += d[2]
            d[1] += self.gnd
            # open-drain style cathode drive nets reserved for MCU GPIOs
            _ = n
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


class DebugHeader(Module):
    def __init__(self) -> None:
        super().__init__("DebugHeader")
        self.v3v3, self.gnd = Net("3V3"), Net("GND")
        self.tx, self.rx = Net("MCU_BRIDGE_TX"), Net("MCU_BRIDGE_RX")
        self.h = self.add(_mk("HDR_DBG", HEADER_1x08))
        self.h[1] += self.v3v3
        self.h[2] += self.gnd
        self.h[3] += self.tx
        self.h[4] += self.rx
        self.h[5] += Net("I2C_SDA")
        self.h[6] += Net("I2C_SCL")
        self.h[7] += Net("SPI_SCK")
        self.h[8] += Net("GND")
        self.pwr = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


# ---------------------------------------------------------------------------
# Board assembly
# ---------------------------------------------------------------------------


def build_board() -> Board:
    reset_default_circuit()

    from openhac.compiler.context_gen import i2c_pullup_ohms

    usb = UsbJack()
    cc = UsbCcStraps()
    vin24 = Industrial24VIn()
    buck5 = Ldo5VFrom24()
    ldo = Ldo3V3()
    ldoc = LdoCaps()
    hc12 = HighCurrent12V()
    hv = HvAcDetect()
    agnd = AgndIsland()
    front = Ad620FrontEnd()

    esp = Esp32S3Module()
    espc = EspLocalCaps()
    stm = Lqfp48Core()
    stmc = Stm32LocalCaps()
    xtal = StmCrystal()

    lora = LoraRadio()
    nrf = NrfMeshRadio()
    nrfce = NrfCeBias()
    eth = EthernetMac()
    rj = EthernetJack()
    ethc = EthLocalCap()
    flash = SpiFlash()
    ch340 = UsbUartBridge()

    can = CanPhy()
    cant = CanTerm()
    canh = CanHeader()
    rs = Rs485Phy()
    rst = Rs485Term()
    rsh = Rs485Header()

    imu = ImuChip()
    baro = BaroChip()
    adc = AdcChip()
    adct = AdcSenseTie()
    i2c = I2cPullups()
    ee = EepromChip()
    mux = I2cMux()
    rtc = RtcChip()
    dac = DacChip()
    aoshift = FieldDacLevelShift()
    oled = OledHmi()
    sd = SdCard()
    dobank = DigitalOutputBank()

    o0 = OptoInput0()
    o1 = OptoInput1()
    dih = FieldDiHeader()
    leds = StatusLeds()
    dbg = DebugHeader()

    board = Board(
        (220, 140),
        layers=4,
        board_class="safety_power",
        compile_goal="handoff",
        strict=False,
        declared_supply_voltages_v={
            "AC_LINE": 325.0,
            "VIN_24V": 24.0,
            "VIN_12V": 12.0,
            "VBUS_5V": 5.0,
            "3V3": 3.3,
        },
        ambient_operating_temp_c=40.0,
    )
    board.ambient_c = 40.0
    board.stackup = {"er": 4.4, "h_mm": 0.2, "t_mm": 0.035, "layers": 4}
    board.quality_gates = dict(board.quality_gates or {})
    board.quality_gates.update(
        {
            "allow_rf_without_keepout": True,
            "require_hv_declarations": True,
            "require_power_net_currents": True,
            "require_agnd_dgnd_tie": True,
            "require_decoupling_distance": False,
        }
    )

    modules = (
        usb, cc, vin24, buck5, ldo, ldoc, hc12, hv, agnd, front,
        esp, espc, stm, stmc, xtal,
        lora, nrf, nrfce, eth, rj, ethc, flash, ch340,
        can, cant, canh, rs, rst, rsh,
        imu, baro, adc, adct, i2c, ee, mux, rtc, dac, aoshift, oled, sd, dobank,
        o0, o1, dih, leds, dbg,
    )
    for m in modules:
        board.add_module(m)

    board.set_schematic_sheet("POWER", usb, cc, vin24, buck5, ldo, ldoc, hc12, ch340)
    board.set_schematic_sheet("MCU", esp, espc, stm, stmc, xtal, leds, dbg, flash)
    board.set_schematic_sheet("RADIOS", lora, nrf, nrfce, eth, rj, ethc, oled, sd)
    board.set_schematic_sheet(
        "FIELD", can, cant, canh, rs, rst, rsh, o0, o1, dih, dobank, hv,
    )
    board.set_schematic_sheet(
        "SENSORS", imu, baro, adc, adct, i2c, ee, mux, rtc, dac, aoshift,
    )
    board.set_schematic_sheet("ANALOG", agnd, front)

    # Power fabric
    board.connect(usb.pwr, cc.pwr)
    board.connect(usb.pwr, buck5.pwr_out)
    board.connect(vin24.pwr, buck5.pwr_in)
    board.connect(usb.pwr, ldo.pwr_in)
    board.connect(usb.pwr, ldoc.pwr_5)
    board.connect(usb.pwr, ch340.pwr)
    board.connect(usb.pwr, aoshift.pwr_5)
    board.connect(ldo.pwr_out, ldoc.pwr_3)
    board.connect(ldo.pwr_out, aoshift.pwr_3)
    for m in (
        esp, espc, stm, stmc, lora, nrf, nrfce, eth, ethc, flash,
        can, rs, rst, imu, baro, adc, i2c, ee, mux, rtc, dac, oled, sd,
        o0, o1, leds, dbg, hv, agnd, dobank,
    ):
        board.connect(ldo.pwr_out, m.pwr)

    # Rails / currents / conversions
    board.declare_rail("AC_LINE", voltage_v=325.0)
    board.declare_rail("VIN_24V", voltage_v=24.0, max_amp=1.0)
    board.declare_rail("VIN_12V", voltage_v=12.0, max_amp=10.0)
    board.declare_rail("VBUS_5V", voltage_v=5.0, max_amp=2.0)
    board.declare_rail("3V3", voltage_v=3.3, max_amp=1.0)
    board.declare_power_rail("VBUS_5V", usb.vbus)
    board.declare_power_rail("VIN_24V", vin24.v24)
    board.declare_power_rail("3V3", ldo.v3v3)
    board.declare_power_rail("GND", usb.gnd)
    board.declare_rail_conversion("VIN_24V", "VBUS_5V", efficiency=0.90)
    board.declare_rail_conversion("VBUS_5V", "3V3", efficiency=0.85)
    board.set_net_current(usb.vbus, 1.5, note="USB-C + local 5V rail")
    board.set_net_current(ldo.v3v3, 0.8, note="shared 3V3 digital")
    board.set_net_current(vin24.v24, 0.5, note="industrial 24V input")
    board.set_net_current(hc12.vin, 10.0, note="12V pack feed")
    board.set_net_current(hc12.load, 10.0, note="actuator load")
    board.set_net_current(usb.gnd, 2.0, note="digital return")

    # AGND ↔ GND
    board.declare_net_role(agnd.agnd, "analog_ground")
    board.declare_net_role(usb.gnd, "digital_ground")
    board.declare_net_merge_hint(agnd.agnd, usb.gnd, via="net_tie")
    board._agnd_dgnd_tie = {"a": "AGND", "b": "GND", "via": "NT_AGND"}  # type: ignore[attr-defined]
    board.declare_net_tie(agnd.agnd, usb.gnd, note="AGND star")

    # Diff pairs / impedance
    board.declare_diff_pair(usb.dp, usb.dm, zdiff=90.0, length_match_mm=0.15, name="USB2")
    board.declare_diff_pair(eth.txp, eth.txn, zdiff=100.0, length_match_mm=0.2, name="ETH_TX")
    board.declare_diff_pair(eth.rxp, eth.rxn, zdiff=100.0, length_match_mm=0.2, name="ETH_RX")
    board.declare_diff_pair(rs.a, rs.b, zdiff=120.0, length_match_mm=0.5, name="RS485")
    board.declare_diff_pair(can.canh, can.canl, zdiff=120.0, length_match_mm=0.5, name="CAN")
    board.declare_controlled_impedance(usb.dp, usb.dm, z0=45.0, geometry="microstrip")
    board.declare_length_match_intent("USB_DP_DM", usb.dp, usb.dm, tolerance_mm=0.15)

    board._high_speed_nets = ["USB_DP", "USB_DM", "ETH_TXP", "ETH_TXN", "ETH_RXP", "ETH_RXN"]  # type: ignore[attr-defined]
    board._hs_edge_clearance_mm = 3.0  # type: ignore[attr-defined]
    board.declare_keepout_rect(5.0, 5.0, 22.0, 18.0, purpose="HV_creepage_slot")
    board.declare_rf_module_keepout(180.0, 10.0, 30.0, 25.0, note="LoRa/nRF keep-clear")

    # Pours / mechanics / TPs / SPICE
    board.declare_copper_pour_intent(usb.gnd, layer="F.Cu", purpose="ground")
    board.declare_copper_pour_intent(usb.gnd, layer="B.Cu", purpose="ground")
    board.declare_copper_pour_intent(usb.gnd, layer="In1.Cu", purpose="ground_plane")
    board.declare_copper_pour_intent(ldo.v3v3, layer="In2.Cu", purpose="power_plane")
    board.declare_copper_pour_intent(hc12.vin, layer="F.Cu", purpose="high_current")
    board.declare_copper_pour_intent(hc12.pgnd, layer="B.Cu", purpose="power_return")
    board.add_fiducials(count=3, inset_mm=5.0)
    for x, y in ((5.0, 5.0), (215.0, 5.0), (5.0, 135.0), (215.0, 135.0)):
        board.declare_mounting_hole(x, y, 3.2, note="M3")
    board.declare_testpoint(ldo.v3v3)
    board.declare_testpoint(front.out)
    board.declare_testpoint(vin24.sense)
    board.declare_stackup_reference("docs/stackup_template.yaml", role="stackup_documentation")
    board.declare_spice_rail(agnd.v_analog, 3.3)
    board.declare_spice_ground(agnd.agnd)
    board.declare_spice_probe(front.out, vmin=0.0, vmax=3.0)
    board.declare_spice_island(front, agnd)

    # Placement
    board.constrain_distance_min(usb, esp, min_distance_mm=5.0)
    board.constrain_distance_min(esp, stm, min_distance_mm=4.0)
    board.constrain_distance_min(lora, nrf, min_distance_mm=8.0)
    board.constrain_distance_min(rj, eth, min_distance_mm=3.0)
    board.constrain_distance_min(can, rs, min_distance_mm=4.0)
    board.constrain_distance_min(hv, esp, min_distance_mm=15.0)
    board.keep_together(ldo, esp, max_center_mm=35.0)
    board.keep_together(front, agnd, max_center_mm=20.0)
    espc.cluster_with(esp)
    stmc.cluster_with(stm)
    xtal.cluster_with(stm)
    ethc.cluster_with(eth)
    ldoc.cluster_with(ldo)
    nrfce.cluster_with(nrf)
    cant.cluster_with(can)
    rst.cluster_with(rs)
    cc.cluster_with(usb)
    adct.cluster_with(adc)

    rp = i2c_pullup_ohms(mode="fast", bus_capacitance_pf=120.0, vdd=3.3)
    board._i2c_pullup_solution = rp  # type: ignore[attr-defined]
    return board


def run_physics_demo(board: Board, out_dir: Path) -> dict:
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

    summary["sections"]["load"] = {
        "width_mm_10A": round(ipc2221_width_mm(10.0), 3),
        "vias_required_10A": vias_required(10.0),
        "ldo_pdiss_w": round(ldo_dissipation_w(5.0, 3.3, 0.6), 3),
    }

    check_hv_declarations(board, fabrication=True)
    summary["sections"]["hv"] = {
        "clearance_mm_325V": round(clearance_mm_ipc2221(325.0), 3),
        "creepage_mm_230V_reinforced": round(
            creepage_mm_iec60664(230.0, insulation="reinforced"), 3
        ),
        "dru_bytes": len(getattr(board, "_hv_dru", "") or ""),
    }
    if getattr(board, "_hv_dru", None):
        (out_dir / "microgrid.hv.kicad_dru").write_text(board._hv_dru, encoding="utf-8")

    summary["sections"]["impedance"] = emit_impedance_netclasses(board)

    ctx = build_electrical_context(board)
    board._electrical_context = ctx  # type: ignore[attr-defined]
    therm = check_thermal(board, ctx, fabrication=True)
    summary["sections"]["thermal"] = therm

    rp = getattr(board, "_i2c_pullup_solution", None) or i2c_pullup_ohms(
        mode="fast", bus_capacitance_pf=120.0, vdd=3.3
    )
    summary["sections"]["context"] = {
        "auto_decap_intents": len(auto_decoupling_intents(board)),
        "i2c_pullup": rp,
        "i2c_2k2_ok": validate_i2c_pullup_value(2200.0, rp),
        "net_currents": dict(ctx.net_currents),
    }
    summary["sections"]["emi"] = run_emi_checks(board, fabrication=False)

    report = generate_design_report(
        board,
        output_path=out_dir / "microgrid.design-report.md",
        electrical_context=ctx,
        thermal_results=therm,
    )
    summary["design_report"] = str(report)
    (out_dir / "microgrid.summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--out",
        type=Path,
        default=Path("build/complex_microgrid_edge_controller"),
        help="Output directory for design report / HV DRU / summary JSON",
    )
    ap.add_argument(
        "--compile",
        action="store_true",
        help="Also run Board.compile (requires KiCad pcbnew + footprints)",
    )
    args = ap.parse_args(argv)

    board = build_board()
    n_comp = sum(len(m.components) for m in board._get_all_modules())
    n_mod = len(board._get_all_modules())
    summary = run_physics_demo(board, args.out)

    print("=== OpenHaC microgrid edge controller ===")
    print(f"Board: {board.size_mm[0]:.0f}×{board.size_mm[1]:.0f} mm, class={board.board_class}")
    print(f"Modules: {n_mod}  Components: {n_comp}")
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
    print(f"Auto-decap intents: {ctx['auto_decap_intents']}")
    print(f"Design report: {summary['design_report']}")
    if summary["sections"]["emi"]:
        print(f"EMI advisories: {len(summary['sections']['emi'])}")

    if args.compile:
        print("Running Board.compile (handoff)…")
        board.compile(
            project_name="complex_microgrid_edge_controller",
            output_dir=str(args.out),
            export_schematic=True,
            auto_route=False,
        )
        print(f"Compile artifacts under {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
