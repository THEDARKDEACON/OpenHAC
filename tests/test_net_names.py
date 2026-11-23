"""Supply rails are recognised by whole words, not substrings."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from openhac.compiler.rule_check import _net_requires_power_flag
from openhac.util.net_names import is_rail_name


@pytest.mark.parametrize("name", ["VCC", "3V3", "+5V", "VBUS", "USBVCC", "VCC_IO", "VDD_1V1", "USB_VBUS", "VIN", "AVCC"])
def test_rails(name):
    assert is_rail_name(name)


@pytest.mark.parametrize("name", ["VIN_HALF", "PWR_EN", "VDD_SENSE", "VBUS_DET", "SDA", "RESET", "LED_PWR_K"])
def test_signals_named_after_a_rail(name):
    assert not is_rail_name(name)


def _board(**kw):
    return SimpleNamespace(_explicit_power_net_ids=set(), power_net_prefixes=kw.get("prefixes", ()))


def test_divider_node_off_vin_gets_no_power_flag():
    """A PWR_FLAG on VIN_HALF (no module) became a dangling hierarchical sheet pin."""
    assert not _net_requires_power_flag(_board(), SimpleNamespace(name="VIN_HALF"))
    assert _net_requires_power_flag(_board(), SimpleNamespace(name="VIN"))
    assert _net_requires_power_flag(_board(), SimpleNamespace(name="GND"))
    assert _net_requires_power_flag(_board(prefixes=("vmain",)), SimpleNamespace(name="VMAIN_FILT"))
