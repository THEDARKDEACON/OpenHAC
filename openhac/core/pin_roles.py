"""Wire parts by pin *function* (role), resolved from the part's own pinout data.

Standard-library modules used to wire by pin number (``ldo["1"] += gnd``), which is only
right for one specific part: pin numbering differs between packages and vendors (an LDO's
GND/VOUT/VIN order, MOSFET G/D/S, diode anode/cathode). Here a role such as ``"VIN"`` is
matched against the pin *names* in the selected part's pinout (catalog / KiCad symbol /
``pins=``). Patterns are anchored, so ``EN`` never matches ``ENB`` or ``EN#``.

If the part's data does not name a pin for a role, :class:`PinRoleError` is raised: the
tool does not guess. Callers can supply an explicit ``pin_map`` (role → pin number(s))
when a pinout only carries numbers.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from openhac.core.exceptions import OpenHaCError

#: Role → anchored, case-insensitive pin-name patterns. Roles are interpreted per device
#: class (a diode module asks for ANODE/CATHODE, a BJT for BASE/EMITTER/COLLECTOR), so
#: short names such as ``C`` are unambiguous where they are used.
ROLE_PATTERNS: dict[str, tuple[str, ...]] = {
    # Supplies / regulators
    "VIN": (r"VIN\d*", r"IN\d*", r"VI", r"INPUT", r"V_IN"),
    "VOUT": (r"VOUT\d*", r"OUT\d*", r"VO", r"OUTPUT", r"V_OUT"),
    "VCC": (r"[AD]?VCC\d*", r"[AD]?VDD\d*", r"VDDIO\d*", r"V\+", r"VS", r"VSUPPLY", r"\+?3V3", r"3\.3V"),
    "GND": (r"GND\d*", r"[PAD]GND\d*", r"VSS\d*", r"V-", r"GROUND"),
    "EN": (r"EN", r"ENABLE", r"CE"),
    "ADJ": (r"ADJ", r"FB"),
    "FB": (r"FB", r"VFB", r"ADJ"),
    "SW": (r"SW\d*", r"LX\d*", r"PH"),
    "BOOT": (r"BOOT", r"BST", r"CBOOT", r"BS"),
    "VBUS": (r"VBUS\d*", r"[AB]4", r"[AB]9"),
    "BAT": (r"BAT\+?", r"BATT", r"VBAT"),
    "PROG": (r"PROG", r"ISET", r"RPROG"),
    # Relay coil (IEC A1/A2, or COIL/COIL1/COIL+ names)
    "COIL": (r"COIL[_ ]?\d*", r"COIL[+-]", r"A[12]"),
    "OUT": (r"OUT\d*", r"VIOUT", r"VOUT", r"SIGNAL", r"SIG"),
    # Two-terminal polarity
    "ANODE": (r"A\d*", r"ANODE"),
    "CATHODE": (r"K\d*", r"KA", r"C", r"CATHODE"),
    "POS": (r"\+", r"POS", r"V\+", r"PLUS", r"DC\+", r"BAT\+", r"VIN", r"VCC", r"PWR"),
    "NEG": (r"-", r"NEG", r"V-", r"MINUS", r"DC-", r"BAT-", r"GND"),
    # Transistors
    "GATE": (r"G\d*", r"GATE"),
    "DRAIN": (r"D\d*", r"DRAIN"),
    "SOURCE": (r"S\d*", r"SOURCE"),
    "BASE": (r"B", r"BASE"),
    "EMITTER": (r"E", r"EMITTER"),
    "COLLECTOR": (r"C", r"COLLECTOR"),
    # Bridge rectifier
    "AC": (r"~\d*", r"AC\d*", r"AC~?"),
    # Current sense
    "IP_POS": (r"IP\+", r"IP_?P", r"IN\+", r"I\+"),
    "IP_NEG": (r"IP-", r"IP_?N", r"IN-", r"I-"),
    # USB-C configuration channel (USB-C spec pin designators A5 / B5)
    "CC1": (r"CC1", r"A5"),
    "CC2": (r"CC2", r"B5"),
    # Serial / bus signals (pin names as datasheets print them)
    "TXD": (r"TXD?\d?", r"UART_?TXD?", r"U0TXD"),
    "RXD": (r"RXD?\d?", r"UART_?RXD?", r"U0RXD"),
    "USB_DP": (r"D\+", r"DP", r"USB_?DP", r"UD\+", r"USBDP"),
    "USB_DN": (r"D-", r"DM", r"DN", r"USB_?D[MN]", r"UD-", r"USBDM"),
    "MOSI": (r"MOSI", r"SDI", r"SI", r"DIN", r"SPI_?MOSI"),
    "MISO": (r"MISO", r"SDO", r"SO", r"DOUT", r"SPI_?MISO"),
    "SCLK": (r"SCLK", r"SCK", r"SPI_?SCL?K"),
    "CS": (r"S?CSN?", r"[N/~]?CS#?", r"SS", r"SCS[N#]?"),
    "CANH": (r"CANH", r"CAN_?H"),
    "CANL": (r"CANL", r"CAN_?L"),
    "SCL": (r"SCL", r"I2C_?SCL"),
    "SDA": (r"SDA", r"I2C_?SDA"),
}

_COMPILED = {role: [re.compile(rf"^(?:{p})$", re.IGNORECASE) for p in pats] for role, pats in ROLE_PATTERNS.items()}

PinMap = Mapping[str, "str | int | Iterable[str | int]"]


class PinRoleError(OpenHaCError):
    """The selected part's pin data does not identify the pin for a required role."""


def _part(component):
    return getattr(component, "part", component)


def _all_pins(component) -> list:
    part = _part(component)
    getter = getattr(part, "get_pins", None)
    pins = list(getter()) if callable(getter) else list(getattr(part, "pins", {}).values())
    return pins


def _describe(component) -> str:
    part = _part(component)
    name = getattr(component, "generic_name", None) or getattr(part, "value", "?")
    pins = ", ".join(f"{p.number}:{p.name}" for p in _all_pins(component))
    return f"{name!s} (pins: {pins or 'none'})"


def role_pins(component, role: str, *, pin_map: PinMap | None = None, required: bool = True) -> list:
    """Pins of *component* that serve *role*, from ``pin_map`` or the part's pin names."""
    role_u = role.upper()
    pins = _all_pins(component)
    if pin_map and role_u in {k.upper() for k in pin_map}:
        raw = next(v for k, v in pin_map.items() if k.upper() == role_u)
        wanted = [str(raw)] if isinstance(raw, (str, int)) else [str(x) for x in raw]
        by_num = {str(p.number): p for p in pins}
        missing = [w for w in wanted if w not in by_num]
        if missing:
            raise PinRoleError(f"pin_map[{role!r}] names pins {missing} that {_describe(component)} does not have")
        return [by_num[w] for w in wanted]
    if role_u not in _COMPILED:
        raise PinRoleError(f"unknown pin role {role!r}; known roles: {sorted(_COMPILED)}")
    patterns = _COMPILED[role_u]
    found = [p for p in pins if any(rx.match(str(p.name or "").strip()) for rx in patterns)]
    if not found and required:
        raise PinRoleError(
            f"{_describe(component)} has no pin named for role {role!r}. Use a part whose pinout "
            f"names its pins, or pass pin_map={{'{role}': <pin number>}}."
        )
    return found


def connect_role(component, role: str, net, *, pin_map: PinMap | None = None, required: bool = True) -> list:
    """Connect every pin serving *role* to *net*; returns the pins connected."""
    pins = role_pins(component, role, pin_map=pin_map, required=required)
    for p in pins:
        p += net
    return pins


def is_symmetric_two_terminal(component) -> bool:
    """True for a 2-pin part whose pins carry no polarity names (R, C, L, fuse, ...)."""
    pins = _all_pins(component)
    if len(pins) != 2:
        return False
    for role in ("ANODE", "CATHODE", "POS", "NEG"):
        if role_pins(component, role, required=False):
            return False
    return True


def connect_two_terminal(component, net_a, net_b, *, pos_role: str = "POS", neg_role: str = "NEG", pin_map: PinMap | None = None) -> None:
    """Connect a two-terminal part: by polarity roles when the part is polarized, else 1/2.

    ``net_a`` goes to the positive / anode side. A non-polarized part (no polarity pin
    names) is symmetric, so pin numbers are interchangeable and 1→net_a, 2→net_b is exact.
    """
    if pin_map or not is_symmetric_two_terminal(component):
        connect_role(component, pos_role, net_a, pin_map=pin_map)
        connect_role(component, neg_role, net_b, pin_map=pin_map)
        return
    pins = sorted(_all_pins(component), key=lambda p: str(p.number))
    pins[0] += net_a
    pins[1] += net_b
