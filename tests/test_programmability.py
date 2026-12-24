"""L4-INT-002: can each processor be given its first firmware?

Every rule has the case it catches and the near-miss it must let through."""

from __future__ import annotations

import re

import pytest

from openhac.compiler.programmability import _families, check_processors
from openhac.ir.circuit_ir import CircuitIR, ComponentNode, NetNode, PinNode

STM32 = {"1": "VDD", "2": "VSS", "3": "PA13", "4": "PA14", "5": "BOOT0", "6": "PB2", "7": "PA9", "8": "PA10"}
ESP32C3 = {"1": "3V3", "2": "GND", "3": "IO9", "4": "IO8", "5": "IO20/RXD", "6": "IO21/TXD", "7": "IO18", "8": "IO19"}


def part(ref, symbol, pins, nets, *, mpn="", types=None, footprint="", dnp=False):
    """*pins*: number -> name; *nets*: number -> net name."""
    return ComponentNode(
        fq_path=ref, refdes=ref, mpn=mpn, value="", footprint=footprint, symbol=symbol, dnp=dnp,
        pins={n: PinNode(n, name, connected_net_id=nets.get(n), pin_type=(types or {}).get(n, "passive"))
              for n, name in pins.items()})


def circuit(*parts):
    names = {p.connected_net_id for c in parts for p in c.pins.values() if p.connected_net_id}
    nets = {n: NetNode(n, n, is_ground=n == "GND", is_power=n == "3V3", voltage=3.3 if n == "3V3" else None)
            for n in names if n != "__NOCONNECT"}
    return CircuitIR("t", components={c.refdes: c for c in parts}, nets=nets)


def two(ref, symbol, a, b):
    return part(ref, symbol, {"1": "1", "2": "2"}, {"1": a, "2": b})


def header(*nets, ref="J1"):
    return part(ref, f"Connector:Conn_01x{len(nets):02}_Pin", {str(i): str(i) for i in range(1, len(nets) + 1)},
                {str(i): n for i, n in enumerate(nets, 1)})


def stm32(**nets):
    by_name = {v: k for k, v in STM32.items()}
    return part("U1", "MCU_ST_STM32F1:STM32F103C8Tx", STM32, {by_name[k]: v for k, v in nets.items()}, mpn="STM32F103C8T6")


def esp(**nets):
    by_name = {re.split(r"/", v)[0]: k for k, v in ESP32C3.items()}
    return part("U1", "RF_Module:ESP32-C3-WROOM-02", ESP32C3, {by_name[k]: v for k, v in nets.items()},
                mpn="ESP32-C3-WROOM-02-N4")


def only(*parts):
    results = check_processors(circuit(*parts))
    assert len(results) == 1
    return results[0]


def test_swd_on_a_header_passes():
    r = only(stm32(PA13="N1", PA14="N2"), header("N1", "GND", "N2"))
    assert (r.state, r.method) == ("pass", "SWD")


def test_unconnected_debug_pins_fail_and_say_why():
    r = only(stm32(BOOT0="GND"), header("N1", "GND", "N2"))
    assert r.state == "fail"
    assert "PA13, PA14" in r.message() and "BOOT0 is tied low" in r.message()


def test_unused_pins_sharing_the_no_connect_net_are_not_connected():
    """rs485_node passed because a connector's unused pins are on the same pseudo-net."""
    r = only(stm32(PA13="__NOCONNECT", PA14="__NOCONNECT"), header("__NOCONNECT", "GND"))
    assert r.state == "fail"


def test_net_names_do_not_count():
    r = only(stm32(PA13="SWDIO", PA14="SWCLK"), two("R1", "Device:R", "SWDIO", "GND"), two("R2", "Device:R", "SWCLK", "GND"))
    assert r.state == "fail"


def test_access_through_a_series_resistor_but_not_through_a_rail():
    thru = only(stm32(PA13="N1", PA14="N2"), two("R1", "Device:R", "N1", "J_IO"), header("J_IO", "N2"))
    assert thru.state == "pass"
    rail = only(stm32(PA13="N1", PA14="N2"), two("R1", "Device:R", "N1", "3V3"), two("R2", "Device:R", "N2", "GND"),
                header("3V3", "GND"))
    assert rail.state == "fail"


def test_a_capacitor_is_not_a_path():
    assert only(stm32(PA13="N1", PA14="N2"), two("C1", "Device:C", "N1", "J_IO"), header("J_IO", "N2")).state == "fail"


def test_a_part_left_off_the_board_gives_no_access():
    j = part("J1", "Connector:Conn_01x02_Pin", {"1": "1", "2": "2"}, {"1": "N1", "2": "N2"}, dnp=True)
    assert only(stm32(PA13="N1", PA14="N2"), j).state == "fail"


@pytest.mark.parametrize("extra,state", [
    ([], "fail"),                                                # only pulled high: never enters download
    ([two("SW1", "Switch:SW_Push", "BOOT", "GND")], "pass"),
    ([header("BOOT", ref="J9")], "pass"),
    ([part("Q1", "Transistor_BJT:MMBT3904", {"1": "B", "2": "E", "3": "C"}, {"1": "X", "2": "GND", "3": "BOOT"})], "pass"),
    ([two("C9", "Device:C", "BOOT", "GND")], "fail"),            # a capacitor cannot hold it low
])
def test_boot_strap_must_be_controllable(extra, state):
    base = [esp(IO9="BOOT", IO8="SDA", IO20="RX", IO21="TX"), two("R1", "Device:R", "BOOT", "3V3"),
            two("R2", "Device:R", "SDA", "3V3"), header("TX", "RX", "GND")]
    assert only(*base, *extra).state == state


def test_wrong_fixed_strap_level_is_named():
    r = only(esp(IO9="GND", IO8="GND", IO20="RX", IO21="TX"), header("TX", "RX"))
    assert r.state == "fail" and "GPIO8 is tied low and has to be high" in r.message()


def test_usb_serial_bridge_counts_only_when_its_usb_side_reaches_a_connector():
    mcu = esp(IO9="GND", IO8="3V3", IO20="RX", IO21="TX")
    pins = {"1": "TXD", "2": "RXD", "3": "UD+", "4": "UD-"}
    bridge = part("U2", "Interface_USB:CH340C", pins, {"1": "RX", "2": "TX", "3": "DP", "4": "DM"})
    cap = two("C1", "Device:C", "3V3", "GND")
    assert only(mcu, bridge, cap, header("DP", "DM")).state == "pass"
    assert only(mcu, bridge, cap, header("OTHER", "GND")).state == "fail"


def test_unknown_processor_is_incomplete_not_passed():
    r = only(part("U1", "MCU_NXP:LPC1768", {"1": "P0.0"}, {}, mpn="LPC1768FBD100"))
    assert r.state == "incomplete" and "not checked" in r.message()


def test_unknown_processor_with_named_debug_pins_is_checked():
    pins = {"1": "SWDIO", "2": "SWCLK"}
    mcu = part("U1", "MCU_Nordic:nRF52832", pins, {"1": "N1", "2": "N2"}, mpn="nRF52832-QFAA")
    assert only(mcu, header("N1", "N2")).state == "pass"
    assert only(mcu).state == "fail"


def test_ordinary_parts_are_ignored():
    eeprom = part("U1", "Memory_EEPROM:24LC256", {"1": "SDA", "2": "SCL"}, {"1": "N1", "2": "N2"}, mpn="24LC256")
    assert check_processors(circuit(eeprom, header("SWDIO", "SWCLK"))) == []


def test_every_record_cites_its_source_and_compiles():
    for fam in _families():
        re.compile(fam["mpn"])
        for m in fam["methods"]:
            assert re.search(r"p\.\d+", m["source"]), f"{fam['family']} {m['name']} has no page reference"
            assert m["pins"]
            assert all(s["level"] in ("high", "low") for s in m.get("straps", []))
