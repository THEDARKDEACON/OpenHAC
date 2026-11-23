"""CTX-001: ElectricalContext aggregation."""

from __future__ import annotations

import pytest

from openhac.compiler.electrical_context import ElectricalContext, build_electrical_context
from openhac.core.board import Board
from openhac.core.net import Net


def test_build_electrical_context_declared_current_and_voltage():
    board = Board(size_mm=(40, 40), declared_supply_voltages_v={"3V3": 3.3})
    board.ambient_c = 40.0
    n = Net("3V3")
    n.set_current(1.5)
    n.set_voltage(3.3)
    board.set_net_current(n, 1.5)

    ctx = build_electrical_context(board)
    assert isinstance(ctx, ElectricalContext)
    assert ctx.ambient_c == pytest.approx(40.0)
    assert ctx.net_currents["3V3"] == pytest.approx(1.5)
    assert ctx.net_current_provenance["3V3"] == "declared"
    assert ctx.net_voltages["3V3"] == pytest.approx(3.3)


def test_spice_does_not_override_declared():
    board = Board(size_mm=(20, 20))
    board.set_net_current("VIN", 2.0)
    audit = {"op_currents_a": {"VIN": 0.1, "VDD": 0.5}}
    ctx = build_electrical_context(board, spice_audit=audit)
    assert ctx.net_currents["VIN"] == pytest.approx(2.0)
    assert ctx.net_current_provenance["VIN"] == "declared"
    assert ctx.net_currents["VDD"] == pytest.approx(0.5)
    assert ctx.net_current_provenance["VDD"] == "spice"


def test_rail_budget_provenance():
    board = Board(size_mm=(20, 20))
    board.declare_rail("5V", voltage_v=5.0, max_amp=1.0)
    ctx = build_electrical_context(board)
    assert "5V" in ctx.rails
    assert ctx.rails["5V"]["max_amp"] == pytest.approx(1.0)
    assert ctx.net_currents.get("5V") == pytest.approx(1.0)
    assert ctx.net_current_provenance["5V"] == "budget"


def test_board_waive_and_ambient_default():
    board = Board(size_mm=(10, 10))
    assert board.ambient_c == pytest.approx(25.0)
    board.waive("PWR-022", "prototype pours", nets=["GND"])
    assert board.has_waiver("PWR-022")
    assert not board.has_waiver("other")


def test_assert_power_net_currents_fabrication():
    from openhac.compiler.pcb_physics import assert_power_net_currents
    from openhac.core.base import OpenHaCError

    board = Board(size_mm=(20, 20), quality_gates={"require_power_net_currents": True})
    net = Net("VCC_PWR022_TEST")
    net.current_a = 0.0
    with pytest.raises(OpenHaCError, match="PWR-022"):
        assert_power_net_currents(board, fabrication=True)

    board.set_net_current(net, 0.5)
    assert_power_net_currents(board, fabrication=True)  # no raise
