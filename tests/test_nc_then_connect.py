"""Early nc_unused_pins() must not leave a pin on both NC and a real net."""

from __future__ import annotations

from openhac.core.net import NC, Net
from openhac.core.part import Part, Pin
from openhac.schematic.util import is_nc_net


def test_pin_leaves_nc_when_connected_to_signal():
    NC.pins.clear()
    pin = Pin("A5", "CC1")
    Part("J1", "Connector:USB", {}, [pin])
    pin += NC
    assert is_nc_net(pin.net)
    assert pin in NC.pins

    sig = Net("USB_CC1")
    pin += sig
    assert pin.net is sig
    assert pin in sig.pins
    assert pin not in NC.pins


def test_net_add_pin_detaches_from_nc():
    NC.pins.clear()
    pin = Pin("B5", "CC2")
    Part("J2", "Connector:USB", {}, [pin])
    pin += NC
    sig = Net("USB_CC2")
    sig.add_pin(pin)
    assert pin.net is sig
    assert pin not in NC.pins


def test_schematic_skips_stale_nc_membership():
    """Even with a stale NC.pins entry, layout must not emit NC beside a signal label."""
    from openhac.schematic.layout import build_ir
    from openhac.core.board import Board

    NC.pins.clear()
    pin = Pin("A5", "CC1")
    part = Part("J15", "Connector_USB:USB_C_Receptacle_USB2.0_Xiao", {"Value": "USB"}, [pin])
    pin += NC
    sig = Net("USB_CC1")
    # Simulate the old bug: pin.net updated but still listed on NC.
    pin.net = sig
    if pin not in sig.pins:
        sig.pins.append(pin)
    if pin not in NC.pins:
        NC.pins.append(pin)

    board = Board(size_mm=(50, 50))
    ir = build_ir([part], [sig, NC], board)
    nc_at_pin = [
        nc
        for nc in ir.no_connects
        if ir.pin_xy.get(("J15", "A5"))
        and abs(nc.x - ir.pin_xy[("J15", "A5")][0]) < 0.05
        and abs(nc.y - ir.pin_xy[("J15", "A5")][1]) < 0.05
    ]
    assert not nc_at_pin, "stale NC membership must not place an NC X on a labeled signal pin"
