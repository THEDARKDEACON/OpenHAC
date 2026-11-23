"""Which IC each decoupling capacitor serves, so the schematic can draw it beside that IC.

A decoupling capacitor here is a two-pin capacitor from a supply rail to ground. Designs
usually keep these in their own module (``McuLocalCaps``, ``LdoCaps``), so grouping the
schematic by module puts them far from the IC whose pins they decouple. This module picks
the IC from design data only, strongest evidence first:

1. an IC in the capacitor's own module;
2. an IC in the module the capacitor's module belongs to: ``Module.cluster_with``, an
   ancestor/descendant module path, or the passive-module naming convention
   (``LdoCaps`` -> ``LdoChip``) shared with PCB cluster affinity;
3. an IC sharing signal nets with the other parts of the capacitor's module;
4. the IC with the most pins on the rail (connectors last).

Only ICs that actually have a pin on the capacitor's rail are candidates, and only on the
same schematic page.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from openhac.schematic.util import (
    is_gnd_net_name,
    is_nc_net,
    is_power_net_name,
    iter_pins,
    module_field,
    net_name,
    net_openhac_type,
    part_fields,
    part_kicad_symbol,
    part_ref,
    part_value,
)
from openhac.util.units import parse_eng_value

_CAP_SYMBOL = re.compile(r"^Device:C(?:P)?(?:_|$)", re.IGNORECASE)
_CONNECTOR_REF = re.compile(r"^(J|P|CN|X|USB)\d", re.IGNORECASE)


@dataclass(frozen=True)
class Decap:
    cap: Any
    ic: Any
    rail_pin: Any  # the capacitor pin on the rail
    gnd_pin: Any
    rail: str


def _is_gnd(net) -> bool:
    return net_openhac_type(net) == "gnd" or is_gnd_net_name(net_name(net))


def _is_rail(net) -> bool:
    return not _is_gnd(net) and (net_openhac_type(net) == "power" or is_power_net_name(net_name(net)))


def is_capacitor(part) -> bool:
    if _CAP_SYMBOL.match(part_kicad_symbol(part)):
        return True
    ref = part_ref(part).upper()
    return bool(re.match(r"^C\d", ref)) and len(iter_pins(part)) == 2


def decap_pins(part) -> tuple[Any, Any] | None:
    """(rail pin, ground pin) when *part* is a capacitor from a supply rail to ground."""
    pins = iter_pins(part)
    if len(pins) != 2 or not is_capacitor(part):
        return None
    nets = [getattr(p, "net", None) for p in pins]
    if any(n is None or is_nc_net(n) for n in nets):
        return None
    if _is_rail(nets[0]) and _is_gnd(nets[1]):
        return pins[0], pins[1]
    if _is_rail(nets[1]) and _is_gnd(nets[0]):
        return pins[1], pins[0]
    return None


def capacitance(part) -> float:
    """Capacitance in farads when the value or a field states it, else 0."""
    fields = part_fields(part)
    for raw in (part_value(part), fields.get("Capacitance"), fields.get("capacitance"), fields.get("value")):
        v = parse_eng_value(raw)
        if v is not None:
            return v
        # Generated values such as ``C_MCU_100N_A`` still carry the value as a token. For a
        # capacitor an upper-case multiplier means the SI prefix (``10U`` = 10 uF).
        for tok in re.split(r"[_\s/]+", str(raw or "")):
            if not re.fullmatch(r"\d+(?:\.\d+)?[PNUM]F?|\d+[PNU]\d+F?", tok, re.IGNORECASE):
                continue
            v = parse_eng_value(re.sub(r"(?i)f$", "", tok).lower())
            if v is not None and v < 1.0:
                return v
    return 0.0


def _last(path: str) -> str:
    return path.rsplit(".", 1)[-1]


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", name.lower())


def _cluster_parents(board) -> dict[str, set[str]]:
    """Satellite module name -> parent module names from ``cluster_with`` / naming."""
    if board is None:
        return {}
    try:
        from openhac.compiler.cluster_affinity import discover_cluster_pairs

        pairs = discover_cluster_pairs(board)
    except Exception:
        return {}
    out: dict[str, set[str]] = {}
    for parent, sat in pairs:
        out.setdefault(str(getattr(sat, "name", "")), set()).add(str(getattr(parent, "name", "")))
    return out


def _name_hint_parent(cap_mod: str, ic_mod: str) -> bool:
    from openhac.compiler.cluster_affinity import _PASSIVE_SUFFIX_RE

    m = _PASSIVE_SUFFIX_RE.match(_last(cap_mod))
    if not m or not m.group("head"):
        return False
    head = _norm(m.group("head"))
    return bool(head) and head in _norm(_last(ic_mod))


def _related_modules(cap_mod: str, ic_mod: str, parents: dict[str, set[str]]) -> bool:
    if not cap_mod or not ic_mod:
        return False
    if cap_mod.startswith(ic_mod + ".") or ic_mod.startswith(cap_mod + "."):
        return True
    if _last(ic_mod) in parents.get(_last(cap_mod), set()):
        return True
    return _name_hint_parent(cap_mod, ic_mod)


def _signal_nets(part) -> set[int]:
    out = set()
    for pin in iter_pins(part):
        n = getattr(pin, "net", None)
        if n is not None and not is_nc_net(n) and not _is_gnd(n) and not _is_rail(n):
            out.add(id(n))
    return out


def _natural(ref: str) -> tuple:
    m = re.match(r"([^\d]*)(\d+)(.*)", ref)
    return (m.group(1), int(m.group(2)), m.group(3)) if m else (ref, 0, "")


def assign_decoupling(parts: list, board=None, page: Callable[[object], object] | None = None) -> list[Decap]:
    """One :class:`Decap` per rail-to-ground capacitor that has an IC on its rail."""
    page = page or (lambda _p: None)
    ics = [p for p in parts if len(iter_pins(p)) > 2]
    if not ics:
        return []
    parents = _cluster_parents(board)
    by_module: dict[str, list] = {}
    for p in parts:
        by_module.setdefault(module_field(p), []).append(p)
    signals = {id(p): _signal_nets(p) for p in parts}
    rail_pins: dict[tuple[int, int], int] = {}  # (ic, net) -> pin count
    for ic in ics:
        for pin in iter_pins(ic):
            n = getattr(pin, "net", None)
            if n is not None:
                rail_pins[(id(ic), id(n))] = rail_pins.get((id(ic), id(n)), 0) + 1

    out = []
    for cap in parts:
        pins = decap_pins(cap)
        if pins is None:
            continue
        rail_pin, gnd_pin = pins
        rail = rail_pin.net
        cap_mod = module_field(cap)
        cands = [ic for ic in ics if (id(ic), id(rail)) in rail_pins and page(ic) == page(cap)]
        if not cands:
            continue
        neighbours: set[int] = set()
        for other in by_module.get(cap_mod, []) if cap_mod else []:
            if other is not cap:
                neighbours |= signals[id(other)]

        def key(ic, cap_mod=cap_mod, neighbours=neighbours, rail=rail):
            ic_mod = module_field(ic)
            if cap_mod and ic_mod == cap_mod:
                tier = 0
            elif _related_modules(cap_mod, ic_mod, parents):
                tier = 1
            else:
                tier = 2
            shared = len(neighbours & signals[id(ic)]) if tier == 2 else 0
            connector = bool(_CONNECTOR_REF.match(part_ref(ic)))
            return (tier, -shared, connector, -rail_pins[(id(ic), id(rail))], _natural(part_ref(ic)))

        ic = min(cands, key=key)
        out.append(Decap(cap, ic, rail_pin, gnd_pin, net_name(rail)))
    return out
