"""Golden: USB D+/D− diff pair impedance (SIG-010/011)."""

from openhac.compiler.impedance import emit_impedance_netclasses, solve_diff_pair_mm
from openhac.core.board import Board
from openhac.core.circuit import reset_default_circuit
from openhac.core.net import Net


def build():
    reset_default_circuit()
    dp, dm = Net("USB_DP"), Net("USB_DM")
    b = Board((50, 40))
    b.stackup = {"er": 4.4, "h_mm": 0.2, "t_mm": 0.035}
    b.declare_diff_pair(dp, dm, zdiff=90.0, length_match_mm=0.15, name="USB")
    return b


if __name__ == "__main__":
    board = build()
    classes = emit_impedance_netclasses(board)
    assert classes, "expected impedance netclasses"
    d = solve_diff_pair_mm(90.0)
    assert d["width_mm"] > 0
    assert d["gap_mm"] > 0
    print("OK:", classes[0])
