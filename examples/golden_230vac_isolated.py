"""Golden: 230 VAC isolated domain — HV-001/002/003 declarations."""

from openhac.compiler.hv_checks import check_hv_declarations
from openhac.core.board import Board
from openhac.core.circuit import reset_default_circuit
from openhac.core.net import Net
from openhac.core.safety_tables import clearance_mm_ipc2221, creepage_mm_iec60664


def build():
    reset_default_circuit()
    line = Net("AC_LINE")
    neutral = Net("AC_NEUTRAL")
    sec = Net("SEC_5V")
    gnd = Net("GND")
    line.set_voltage(325.0)
    neutral.set_voltage(0.0)
    sec.set_voltage(5.0)
    gnd.set_voltage(0.0)

    b = Board(
        (100, 60),
        board_class="safety_power",
        declared_supply_voltages_v={"AC_LINE": 325.0, "SEC_5V": 5.0},
    )
    b.quality_gates = dict(b.quality_gates or {})
    b.quality_gates["require_hv_declarations"] = True
    return b


if __name__ == "__main__":
    board = build()
    check_hv_declarations(board, fabrication=True)
    clear = clearance_mm_ipc2221(325.0)
    creep = creepage_mm_iec60664(230.0, insulation="reinforced")
    assert clear > 0.5
    assert creep > 3.0
    assert getattr(board, "_hv_dru", None)
    print(f"OK: clearance={clear:.2f} mm creepage={creep:.2f} mm")
