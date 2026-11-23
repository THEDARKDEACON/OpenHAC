"""Golden: LDO thermal overstress must fail THM-001."""

from openhac.compiler.electrical_context import build_electrical_context
from openhac.compiler.thermal import check_thermal
from openhac.core.base import OpenHaCError
from openhac.core.board import Board
from openhac.core.circuit import default_circuit, reset_default_circuit
from openhac.core.net import Net
from openhac.core.part import Part, Pin
from openhac.stdlib.power import ldo_dissipation_w


def build():
    reset_default_circuit()
    vin, vout, gnd = Net("VIN"), Net("VOUT"), Net("GND")
    vin.set_voltage(12.0)
    vout.set_voltage(3.3)
    p = ldo_dissipation_w(12.0, 3.3, 1.0)
    ldo = Part(
        "U1",
        "Package_TO_SOT_SMD:SOT-223-3_TabPin2",
        {
            "kicad_symbol": "Regulator_Linear:AMS1117-3.3",
            "OpenHaC_Power_W": str(p),
            "OpenHaC_ThetaJA": "60.0",
            "OpenHaC_MaxTj": "125.0",
            "Value": "AMS1117-3.3",
        },
        [
            Pin("1", "GND", "power_in"),
            Pin("2", "OUT", "power_out"),
            Pin("3", "IN", "power_in"),
        ],
        value="AMS1117-3.3",
    )
    default_circuit.add_part(ldo)
    ldo["IN"] += vin
    ldo["OUT"] += vout
    ldo["GND"] += gnd
    b = Board((40, 40))
    b.ambient_c = 25.0
    # Ensure thermal sees the part via a module-less fallback: attach to board
    b._orphan_parts = [ldo]  # type: ignore[attr-defined]
    return b, p


if __name__ == "__main__":
    board, p = build()
    # Inject part into thermal scan via a tiny module shim
    class _M:
        components = []

    class _C:
        part = default_circuit.parts[0]

    _M.components = [_C()]
    board.modules = [_M()]
    ctx = build_electrical_context(board)
    try:
        check_thermal(board, ctx, fabrication=True)
        raise SystemExit("EXPECTED THM-001 failure, but check passed")
    except OpenHaCError as e:
        assert "THM-001" in str(e), e
        print(f"OK: failed as expected with P={p:.2f}W: {e}")
