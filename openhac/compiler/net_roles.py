"""What each net does, from the functions of the pins on it (datasheet pin names and KiCad
electrical types, the part's symbol library) and never from the net's own name.

Roles, strongest first: ``ground``, ``power``, ``crystal``, ``clock``, ``fast`` (high-speed data:
QSPI/SPI/SD/USB/Ethernet), ``analog``, ``reset``, ``i2c``, ``digital``. A net takes the first
role any of its pins gives it. Each role carries a default edge time for the signal-integrity
check; the report states it as an assumption unless a datasheet or a declared standard gives one.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Default 10-90 % edge times (s) by role, used only when no datasheet or standard gives one.
DEFAULT_EDGE_S = {"clock": 1e-9, "fast": 1e-9, "crystal": 10e-9, "digital": 3e-9, "reset": 10e-9, "i2c": 20e-9,
                  "analog": None}
SENSITIVE = frozenset({"crystal", "analog", "reset"})
AGGRESSORS = frozenset({"clock", "fast", "digital"})

_TOK = re.compile(r"[^A-Z0-9+\-]+")


_PART = re.compile(r"[\s/(),~{}]+")


def _tokens(name: str) -> list[str]:
    """The pin name, its slash/paren-separated alternates (``DO(IO1)``, ``PB7/SDA``) and their
    underscore-separated pieces."""
    up = (name or "").upper().strip()
    parts = [x for x in _PART.split(up) if x]
    out = [up, *parts]
    for x in parts:
        out += [t for t in _TOK.split(x) if t]
    return list(dict.fromkeys(out))


_CRYSTAL_PIN = re.compile(r"XTAL\d*|XI|XO|XIN|XOUT|OSC_?IN|OSC_?OUT|OSC\d|XTAL_?(IN|OUT)|HSE_?(IN|OUT)|X\d")
_CLOCK_PIN = re.compile(r"(Q?SPI_?)?S?CLK\w*|SCK\d*|SCLK|MCO\d*|CLKOUT|CLKIN|[XPBML]CLK|LRCLK|FL_CLK|SD_?CLK")
_FAST_PIN = re.compile(r"QSPI\w*|SD_?DAT\d|DAT\d(_\w+)?|CMD(_\w+)?|MOSI\d*|MISO\d*|SDI|SDO|DI|DO|"
                       r"D[+-]|UD[+-]|DP|DM|USB_?D[PMN+-]|T[XD]_?[PN]|R[XD]_?[PN]|TXP|TXN|RXP|RXN|CS|SS|NSS|SCS")
_ANALOG_PIN = re.compile(r"AIN\d*|ADC\d*|A?REF\w*|VREF\w*|REF|INP|INN|IN[+-]|IN[AB][+-]|RG\d|VIN[PN]|AOUT|OUT[AB]?|"
                         r"VOUT|BIAS|COMP|FB|SENSE")
_RESET_PIN = re.compile(r"N?RESET|N?RST\w*|MCLR|EN|CHIP_?EN|RUN|NRST")
_I2C_PIN = re.compile(r"SDA\d*|SCL\d*")
_GROUND_PIN = re.compile(r"[A-Z]?GND\d*|VSS\w*|EP|PAD")
_ANALOG_LIBS = ("amplifier_", "analog_adc", "analog_dac", "reference_voltage", "sensor_current", "comparator")


@dataclass(frozen=True)
class PinInfo:
    ref: str
    name: str
    ptype: str
    symbol: str


def role_of(pins: list[PinInfo], *, is_ground: bool = False, is_power: bool = False) -> str:
    if is_ground:
        return "ground"
    if is_power:
        return "power"
    names = [(p, _tokens(p.name)) for p in pins]

    def any_pin(rx, *, lib=None) -> bool:
        for p, toks in names:
            if lib is not None and not lib(p):
                continue
            if any(rx.fullmatch(t) for t in toks):
                return True
        return False

    # A crystal's case/ground pins sit on a net that also has power pins: that net is a supply.
    has_power_pin = any(p.ptype in ("power_in", "power_out") for p in pins)
    crystal_part = not has_power_pin and any(
        ("crystal" in p.symbol.lower() or "resonator" in p.symbol.lower())
        and not any(_GROUND_PIN.fullmatch(t) for t in _tokens(p.name)) for p in pins)
    if crystal_part or any_pin(_CRYSTAL_PIN, lib=lambda p: not p.symbol.lower().startswith("connector")):
        return "crystal"
    # I2C first: SDA/SCL by name, or a mux's channel pins (SDn/SCn). A sensor's dual SPI/I2C
    # pin (SDI) on such a net does not make it a fast bus.
    if any_pin(re.compile(r"SDA\d*|SCL\d*")) or any_pin(re.compile(r"SD\d|SC\d"), lib=_is_i2c_mux):
        return "i2c"
    if any_pin(_CLOCK_PIN):
        return "clock"
    if any_pin(_FAST_PIN, lib=lambda p: not p.symbol.lower().startswith("connector:conn_")):
        return "fast"
    if any(p.symbol.lower().split(":")[0].startswith(_ANALOG_LIBS) and p.ptype not in ("power_in", "power_out")
           and not any(_I2C_PIN.fullmatch(t) for t in _tokens(p.name)) for p in pins) or any_pin(_ANALOG_PIN):
        return "analog"
    if any_pin(_RESET_PIN):
        return "reset"
    return "digital"


def _is_i2c_mux(p: PinInfo) -> bool:
    s = p.symbol.lower()
    return "pca954" in s or "tca954" in s or "i2c_mux" in s


def net_roles(cir, *, ground: set[str] | None = None, power: set[str] | None = None) -> dict[str, str]:
    """Role of every net of an elaborated CircuitIR. *ground* / *power*: nets already known to
    be ground or supply (from pin data or declarations)."""
    ground = ground or set()
    power = power or set()
    out: dict[str, str] = {}
    for net in cir.nets.values():
        pins = []
        for path in net.connected_pin_paths:
            if "." not in path:
                continue
            ref, num = path.rsplit(".", 1)
            comp = cir.components.get(ref)
            if comp is None or comp.virtual:
                continue
            pin = comp.pins.get(num)
            if pin is not None:
                pins.append(PinInfo(ref, pin.name or "", (pin.pin_type or "").lower(), comp.symbol or ""))
        out[net.name] = role_of(pins, is_ground=net.name in ground, is_power=net.name in power)
    return out


def board_net_roles(board, cir=None) -> dict[str, str]:
    """Roles of a board's nets: ground and supply from pin data (and declared rails), the rest
    from ``net_roles``, then ``Board.declare_signal(role=...)`` overrides."""
    from openhac.compiler.power_mesh import ground_nets_from_pins

    if cir is None:
        from openhac.compiler.elaborator import elaborate

        cir = elaborate(board=board)
    net_pins: dict[str, list[tuple[str, str]]] = {}
    for net in cir.nets.values():
        rows = []
        for path in net.connected_pin_paths:
            if "." not in path:
                continue
            r, n = path.rsplit(".", 1)
            comp = cir.components.get(r)
            pin = comp.pins.get(n) if comp is not None and not comp.virtual else None
            if pin is not None:
                rows.append((pin.pin_type or "", pin.name or ""))
        net_pins[net.name] = rows
    ground = ground_nets_from_pins(net_pins)
    rails = {str(k): float(v) for k, v in (getattr(board, "declared_supply_voltages_v", None) or {}).items()}
    ground |= {k for k, v in rails.items() if v == 0.0}
    power = (set(rails) | {n for n, pins in net_pins.items() if any(t in ("power_in", "power_out") for t, _ in pins)}) \
        - ground
    roles = net_roles(cir, ground=ground, power=power)
    for n, d in (getattr(board, "_signal_intents", None) or {}).items():
        if d.get("role"):
            roles[n] = d["role"]
    return roles
