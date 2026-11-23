"""Golden: 10 A rail — width / via / pour ampacity (PWR-020/023/026)."""

from openhac.core.board import Board
from openhac.core.circuit import default_circuit, reset_default_circuit
from openhac.core.net import Net
from openhac.core.part import Part, Pin
from openhac.core.physics import ipc2221_width_mm, vias_required


def build():
    reset_default_circuit()
    vin = Net("VIN_12V")
    gnd = Net("GND")
    vin.set_current(10.0)
    vin.set_voltage(12.0)
    gnd.set_voltage(0.0)

    r_sense = Part(
        "R1",
        "Resistor_SMD:R_2512_6332Metric",
        {"kicad_symbol": "Device:R", "Value": "0.01"},
        [Pin("1", "1", "passive"), Pin("2", "2", "passive")],
        value="0.01",
    )
    default_circuit.add_part(r_sense)
    r_sense["1"] += vin
    r_sense["2"] += gnd

    b = Board((80, 50), board_class="power_motor")
    b.set_net_current(vin, 10.0, note="10A load rail")
    b.add_fiducials()
    return b


if __name__ == "__main__":
    board = build()
    w = ipc2221_width_mm(10.0)
    n = vias_required(10.0)
    print(f"IPC-2221 width for 10A: {w:.3f} mm; vias_required: {n}")
    assert w > 1.0
    assert n >= 2
