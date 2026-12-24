"""Is this board one OpenHaC can be trusted to make (L4-MEA-001, L4-STD-006)?

The limits of each envelope are data (``openhac/envelope/*.json``). Every compile measures the board
against the active one and writes ``<name>.openhac-envelope.json``. ``fabrication`` refuses a board
beyond it, naming each limit it breaks; ``handoff`` still builds it and says so. The first half
(size of the design, voltage, current, mains) runs before layout, the second (density, pitch, outline)
on the placed board, before any time is spent routing.

A limit is lifted only by name: ``board.waive("ENV-VOLTAGE", "reviewed by ...")``.
"""

from __future__ import annotations

import json
import math
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from openhac.core.exceptions import OpenHaCError
from openhac.ir.circuit_ir import CircuitIR
from openhac.util.sexpr import child, children, parse, xy

#: The widest envelope whose stage has started (L4 readiness spec 2.1).
ACTIVE = "e0"
_DIR = Path(__file__).resolve().parent.parent / "envelope"

#: Parts that exist only to connect to or convert mains, whatever voltage the design declares.
_MAINS_PART = re.compile(r"^(Converter_ACDC:|Connector:IEC_60320|Connector_IEC|Transformer_.*Mains)", re.I)
_CHIP_SYMBOL = re.compile(r"^[^:]*:(R|C|L|FerriteBead|Ferrite_Bead)(_|$)", re.I)


class OutOfEnvelopeError(OpenHaCError):
    """The board is beyond what OpenHaC releases for fabrication. Trying again cannot help."""

    retryable = False


@dataclass
class LimitResult:
    rule: str
    what: str
    measured: Any
    limit: Any
    ok: bool
    margin: float | None = None  # share of the limit left; negative when broken
    detail: str = ""
    waived: bool = False

    def message(self) -> str:
        return f"{self.rule}: {self.detail or f'{self.what} is {self.measured}, the limit is {self.limit}'}"


@dataclass
class EnvelopeReport:
    envelope: str
    summary: str
    results: list[LimitResult] = field(default_factory=list)
    not_checked: list[str] = field(default_factory=list)
    layout_checked: bool = False

    @property
    def broken(self) -> list[LimitResult]:
        return [r for r in self.results if not r.ok and not r.waived]

    @property
    def state(self) -> str:
        broken = {r.rule for r in self.broken}
        if broken - {"ENV-VOLTAGE-UNKNOWN"}:
            return "out_of_envelope"
        return "pass" if self.layout_checked and not broken else "incomplete"

    def as_dict(self) -> dict[str, Any]:
        return {"schema": "openhac.envelope_check.v1", "envelope": self.envelope, "state": self.state,
                "layout_checked": self.layout_checked, "limits": [asdict(r) for r in self.results],
                "not_checked": list(self.not_checked)}


def load_envelope(name: str = ACTIVE) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((_DIR / f"{name.lower()}.json").read_text(encoding="utf-8"))
    return data


def _at_most(rule: str, what: str, value: float, limit: float | None, detail: str = "") -> list[LimitResult]:
    if limit is None:
        return []
    margin = round(1 - value / limit, 3) if limit else None
    return [LimitResult(rule, what, round(value, 3), limit, value <= limit + 1e-9, margin, detail)]


def _largest(values: dict[str, float]) -> tuple[str, float]:
    return max(values.items(), key=lambda kv: (kv[1], kv[0])) if values else ("", 0.0)


def _supply_nets(board: Any, cir: CircuitIR, currents: dict[str, float]) -> set[str]:
    """Nets that deliver power: declared as a rail, given a current, or fed by a supply output pin.

    Not decided by name, and grounds do not count."""
    rails = {str(r["net"]) for r in getattr(board, "_power_rail_intents", None) or []}
    out: set[str] = set()
    grounds = {n.name for n in cir.nets.values() if n.is_ground}
    for comp in cir.components.values():  # AGND tied to GND at one point is a ground too
        nets = {p.connected_net_id for p in comp.pins.values() if p.connected_net_id in cir.nets}
        if (comp.footprint or "").startswith("NetTie") and nets & grounds:
            grounds |= nets
    for node in cir.nets.values():
        if node.name in grounds or not node.connected_pin_paths:
            continue
        if node.is_power or node.name in rails or node.name in currents:
            out.add(node.name)
    for comp in cir.components.values():
        if comp.virtual or comp.dnp:
            continue
        for pin in comp.pins.values():
            fed = cir.nets.get(pin.connected_net_id or "")
            if pin.pin_type == "power_out" and fed is not None and fed.name not in grounds:
                out.add(fed.name)
    return out


def check_design(board: Any, cir: CircuitIR, envelope: dict[str, Any] | None = None) -> EnvelopeReport:
    """The limits that need only the design."""
    from openhac.compiler.advanced_board_policy import footprint_looks_like_bga
    from openhac.compiler.hv_checks import _declared_voltages
    from openhac.compiler.pcb_physics import collect_net_currents_a

    env = envelope or load_envelope()
    lim = env["limits"]
    rep = EnvelopeReport(env["name"], env["summary"])
    parts = [c for c in cir.components.values() if not c.virtual and not c.dnp and c.pins]
    rep.results += _at_most("ENV-PARTS", "part count", len(parts), lim.get("parts"))

    # A net nobody gave a voltage reads 0.0, so 0 means "not stated". Declarations may also carry a
    # lower-case alias of each net; only real nets count.
    volts = {n: abs(v) for n, v in _declared_voltages(board).items() if v and n in cir.nets}
    for node in cir.nets.values():
        if node.voltage:
            volts[node.name] = max(volts.get(node.name, 0.0), abs(float(node.voltage)))
    currents = {str(k): float(x) for k, x in collect_net_currents_a(board).items() if str(k) in cir.nets}
    net, v = _largest(volts)
    rep.results += _at_most("ENV-VOLTAGE", "highest voltage", v, lim.get("voltage_v"),
                            f"net {net} is at {v:g} V, the limit is {lim.get('voltage_v'):g} V" if net else "")
    unknown = sorted(_supply_nets(board, cir, currents) - set(volts))
    rep.results.append(LimitResult("ENV-VOLTAGE-UNKNOWN", "power nets with no known voltage", unknown, 0, not unknown, None,
                                   f"the voltage of {', '.join(unknown[:8])}{' ...' if len(unknown) > 8 else ''} is not declared, "
                                   "so the voltage limit cannot be checked; add it to declared_supply_voltages_v" if unknown else ""))

    mains = sorted(c.refdes for c in parts if _MAINS_PART.match(c.symbol or "") or _MAINS_PART.match(c.footprint or ""))
    rep.results.append(LimitResult("ENV-MAINS", "mains parts", mains, 0, not mains, None,
                                   f"{', '.join(mains)} connect(s) to mains; mains boards are not supported" if mains else ""))

    net, a = _largest(currents)
    rep.results += _at_most("ENV-CURRENT", "highest current", a, lim.get("current_a"),
                            f"net {net} carries {a:g} A, the limit is {lim.get('current_a'):g} A" if net else "")

    layers = int(getattr(board, "layers", 2) or 2)
    rep.results.append(LimitResult("ENV-LAYERS", "copper layers", layers, lim["layers"], layers in lim["layers"]))

    if lim.get("grid_array_packages") is not None:
        bga = sorted(c.refdes for c in parts if footprint_looks_like_bga(c.footprint or ""))
        rep.results.append(LimitResult("ENV-BGA", "ball-grid packages", bga, 0, not bga, None,
                                       f"{', '.join(bga)}: ball-grid packages are not supported" if bga else ""))

    allowed = set(lim.get("pair_standards") or [])
    fast, unnamed = [], []
    for p in getattr(board, "_diff_pairs", None) or []:
        names = str(p.get("name", "?"))
        if p.get("standard") is None:
            unnamed.append(names)
        elif p["standard"] not in allowed:
            fast.append(f"{names} ({p['standard']})")
    rep.results.append(LimitResult("ENV-SIGNALS", "differential standards", fast, sorted(allowed), not fast, None,
                                   f"{', '.join(fast)} is faster than {env['name']} supports" if fast else ""))
    if unnamed:
        rep.not_checked.append(f"speed of differential pair(s) {', '.join(unnamed)}: no standard declared")
    rep.not_checked.append("single-ended signal speed: designs do not state it")
    _apply_waivers(rep, board)
    return rep


def check_layout(rep: EnvelopeReport, board: Any, cir: CircuitIR, pcb_path: str | Path,
                 envelope: dict[str, Any] | None = None) -> EnvelopeReport:
    """Add the limits that need the placed board, replacing any from an earlier attempt."""
    env = envelope or load_envelope()
    lim = env["limits"]
    rules = {"ENV-PADS", "ENV-DENSITY", "ENV-SIZE", "ENV-PITCH", "ENV-CHIP-SIZE", "ENV-BACK-SIDE"}
    rep.results = [r for r in rep.results if r.rule not in rules]
    m = measure_pcb(pcb_path, cir)

    rep.results += _at_most("ENV-PADS", "connected pads", m["netted_pads"], lim.get("netted_pads"))
    if m["area_cm2"]:
        rep.results += _at_most("ENV-DENSITY", "connected pads per cm²", m["netted_pads"] / m["area_cm2"],
                                lim.get("pads_per_cm2"))
    if lim.get("board_w_mm"):
        (long, short), (ml, ms) = sorted(m["size_mm"], reverse=True), sorted((lim["board_w_mm"], lim["board_h_mm"]), reverse=True)
        rep.results.append(LimitResult("ENV-SIZE", "board size (mm)", [long, short], [ml, ms],
                                       long <= ml + 0.01 and short <= ms + 0.01, round(1 - max(long / ml, short / ms), 3)))
    layers = str(int(getattr(board, "layers", 2) or 2))
    finest = lim["pin_pitch_mm"].get(layers)
    if finest and m["pitch_mm"]:
        ref, pitch = min(m["pitch_mm"].items(), key=lambda kv: (kv[1], kv[0]))
        rep.results.append(LimitResult("ENV-PITCH", "finest pin pitch (mm)", pitch, finest, pitch >= finest - 0.011,
                                       round(pitch / finest - 1, 3),
                                       f"{ref} has {pitch:g} mm pin pitch, the finest supported on {layers} layers is {finest:g} mm"))
    small = sorted(r for r, d in m["chip_spacing_mm"].items() if d < lim["chip_pad_spacing_mm"])
    rep.results.append(LimitResult("ENV-CHIP-SIZE", "chip parts below the smallest supported size", small, 0, not small, None,
                                   f"{', '.join(small[:8])} {'are' if len(small) > 1 else 'is'} smaller than the chip sizes "
                                   f"{env['name']} supports" if small else ""))
    if lim.get("parts_on_back") is not None:
        back = m["back_side"]
        rep.results.append(LimitResult("ENV-BACK-SIDE", "parts on the back", back, 0, not back, None,
                                       f"{', '.join(back[:8])}: parts on the back are not supported" if back else ""))
    rep.layout_checked = True
    _apply_waivers(rep, board)
    return rep


def measure_pcb(pcb_path: str | Path, cir: CircuitIR) -> dict[str, Any]:
    """Size, connected pads, pin pitch per part and pad spacing of chip R/C/L, from the board file."""
    from openhac.compiler.board_metrics import pcb_file_metrics

    root = parse(Path(pcb_path).read_text(encoding="utf-8", errors="replace"))
    size = pcb_file_metrics(pcb_path)
    out: dict[str, Any] = {"size_mm": [size["board_w_mm"], size["board_h_mm"]], "area_cm2": size["board_area_mm2"] / 100.0,
                           "netted_pads": 0, "pitch_mm": {}, "chip_spacing_mm": {}, "back_side": []}
    for fp in children(root, "footprint"):
        ref = next((p[2] for p in children(fp, "property") if len(p) > 2 and p[1] == "Reference"), "?")
        pads: dict[str, list[tuple[float, float]]] = {}
        smd = False
        for pad in children(fp, "pad"):
            net = child(pad, "net")
            name = str(net[-1]) if net is not None else ""
            if name and not name.startswith("unconnected-"):
                out["netted_pads"] += 1
            if pad[1] and pad[2] != "np_thru_hole":
                pads.setdefault(str(pad[1]), []).append((xy(child(pad, "at"))[0], xy(child(pad, "at"))[1]))
                smd = smd or pad[2] == "smd"
        if not pads:
            continue
        if (child(fp, "layer") or ["", ""])[1] == "B.Cu":
            out["back_side"].append(ref)
        gaps = [math.dist(a, b) for n, ps in pads.items() for k, qs in pads.items() if n < k for a in ps for b in qs]
        gaps = [g for g in gaps if g > 0.05]  # two names for one pad (USB-C A1/B12)
        if not gaps:
            continue
        comp = cir.components.get(ref)
        if len(pads) > 2:
            out["pitch_mm"][ref] = round(min(gaps), 3)
        elif smd and comp is not None and (_CHIP_SYMBOL.match(comp.symbol or "") or re.fullmatch(r"(R|C|L|FB)\d+", ref)):
            out["chip_spacing_mm"][ref] = round(min(gaps), 3)
    out["back_side"].sort()
    return out


def _apply_waivers(rep: EnvelopeReport, board: Any) -> None:
    has = getattr(board, "has_waiver", None)
    for r in rep.results:
        r.waived = bool(not r.ok and has and has(r.rule))


def write_report(rep: EnvelopeReport, out_dir: str | os.PathLike[str] | None, name: str) -> Path:
    path = Path(out_dir or ".") / f"{name}.openhac-envelope.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(rep.as_dict(), indent=2) + "\n", encoding="utf-8")
    return path


def refusal(rep: EnvelopeReport) -> str:
    return (f"This board is outside what OpenHaC can release for fabrication ({rep.envelope}: {rep.summary}):\n"
            + "\n".join(f"  • {r.message()}" for r in rep.broken)
            + "\nBring it within the limits, build it for review with compile_goal='handoff', or accept a limit by name "
              "with board.waive(rule, reason).")


__all__ = ["ACTIVE", "EnvelopeReport", "LimitResult", "OutOfEnvelopeError", "check_design", "check_layout",
           "load_envelope", "measure_pcb", "refusal", "write_report"]
