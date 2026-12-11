"""Net roles come from the pins on a net, never from the net's name."""

from __future__ import annotations

from openhac.compiler.net_roles import PinInfo, role_of


def P(name, ptype="bidirectional", symbol="MCU_ST_STM32F1:STM32F103C8Tx", ref="U1"):
    return PinInfo(ref, name, ptype, symbol)


def test_crystal_from_the_crystal_part_but_not_its_ground_pins():
    xtal = "Device:Crystal_GND24"
    assert role_of([P("1", "passive", xtal, "Y1"), P("PD0", "input")]) == "crystal"
    assert role_of([P("2", "passive", xtal, "Y1"), P("GND", "passive", xtal, "Y1"), P("VSS", "power_in")]) != "crystal"


def test_crystal_from_mcu_oscillator_pins():
    assert role_of([P("OSC_IN", "input"), P("2", "passive", "Device:C", "C1")]) == "crystal"


def test_sd0_is_i2c_on_a_mux_and_fast_on_a_flash():
    mux = "Interface_Expansion:PCA9548APW"
    assert role_of([P("SD0", "bidirectional", mux, "U4"), P("SDA", "bidirectional", "Sensor:BMP280", "U5")]) == "i2c"
    flash = "Memory_Flash:W25Q32JVSS"
    assert role_of([P("QSPI_SD0", "bidirectional", "MCU_RaspberryPi:RP2040"), P("DO(IO1)", "bidirectional", flash, "U2")]) == "fast"


def test_dual_spi_i2c_sensor_pin_on_an_i2c_bus_is_i2c():
    assert role_of([P("SDI", "bidirectional", "Sensor:BMP280", "U5"), P("PB7", "bidirectional"),
                    P("SDA", "bidirectional", "Sensor:MPU-6050", "U6")]) == "i2c"


def test_clock_reset_analog_and_plain_digital():
    assert role_of([P("SCK", "output"), P("CLK", "input", "Memory_Flash:W25Q32JVSS", "U2")]) == "clock"
    assert role_of([P("NRST", "input"), P("2", "passive", "Device:C", "C3")]) == "reset"
    assert role_of([P("+IN", "input", "Amplifier_Operational:LMV358", "U3"), P("2", "passive", "Device:R", "R1")]) == "analog"
    assert role_of([P("PA5", "bidirectional"), P("2", "passive", "Device:LED", "D1")]) == "digital"


def test_connector_pins_named_like_buses_do_not_make_a_fast_net():
    hdr = "Connector:Conn_01x04_Pin"
    assert role_of([P("DO", "passive", hdr, "J2"), P("PA3", "bidirectional")]) == "digital"


def test_ground_and_power_flags_win():
    assert role_of([P("SCK")], is_ground=True) == "ground"
    assert role_of([P("SCK")], is_power=True) == "power"
