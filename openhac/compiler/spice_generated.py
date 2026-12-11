"""SPICE models generated from a part's own datasheet parameters (L4-ANA-001).

A part with no vendor or bundled model gets a behavioural ``.subckt`` built from the numbers in
``database/datasheet_params.json``: a regulator from its output voltage, dropout and ground
current, an op-amp from its gain, output swing and supply current, a MOSFET from Vth and
Rds(on), a transceiver, memory, sensor or MCU as the supply load and pin bias its datasheet
states. Each model's header lists every value it uses with the document, page and table.

Nothing is guessed. A family whose required parameters are not on record gets no model, and
:func:`generate_model` says which parameter is missing. Choices the datasheet cannot make for
us (the operating state assumed for an operating point, how a supply current falls to zero
below the stated supply voltage, a smoothing width) are written into the model as assumptions.

Pins with no datasheet DC behaviour (an MCU I/O pin, a reference bypass pin) are reported as
high-impedance. The deck ties each to ground through 1 Gohm so the operating point solves, and
the benchmark counts the nodes held only by those resistors (``spice_hiz_nodes``): their
operating-point voltage is not meaningful.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

_PARAMS_FILE = Path(__file__).resolve().parent.parent / "database" / "datasheet_params.json"

HIZ_PREFIX = "RHIZ_"
HIZ_OHMS = "1G"
DC_DIRECTIVE = "*@dc"
_VT = 0.025852  # thermal voltage at 27 C, for diode saturation current from Vf@If


@dataclass
class GeneratedModel:
    subckt: str
    text: str
    terminals: list[tuple[str, str]]  # (pin number, pin name) in .subckt order
    dc_groups: list[list[str]]  # pin numbers mutually DC-connected through the model
    hiz: list[str]  # pin numbers with no DC path in the model
    basis: list[str] = field(default_factory=list)  # provenance lines
    assumptions: list[str] = field(default_factory=list)
    ranges: list[tuple[str, str, float | None, float | None, str]] = field(default_factory=list)
    # (pin number, reference pin number, min V, max V, label): datasheet supply limits to check
    drives: list[str] = field(default_factory=list)  # pin numbers whose voltage the model sets (LDO output)
    mpn: str = ""
    family: str = ""


class NotGenerated(Exception):
    """A model could not be generated; the message says why (missing parameter, pinout)."""


# ---------------------------------------------------------------------------------------
# Datasheet records
# ---------------------------------------------------------------------------------------


def _norm(s: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(s or "").upper())


@lru_cache(maxsize=1)
def _records() -> tuple[dict, ...]:
    try:
        data = json.loads(_PARAMS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ()
    return tuple(r for r in data.get("parts", []) if isinstance(r, dict))


def reset_cache() -> None:
    _records.cache_clear()


def datasheet_record(mpn: str) -> dict | None:
    """The datasheet record whose MPN or alias matches *mpn* (punctuation and case ignored)."""
    key = _norm(mpn)
    if not key:
        return None
    for rec in _records():
        names = [rec.get("mpn", "")] + list(rec.get("aliases") or [])
        if key in {_norm(n) for n in names if n}:
            return rec
    return None


def part_mpn(part: Any) -> str:
    fields = getattr(part, "fields", None) or {}
    comp = getattr(part, "_comp_data", None) or getattr(part, "comp_data", None) or {}
    return str(fields.get("MPN") or fields.get("mpn") or comp.get("mpn") or getattr(part, "mpn", "") or "")


def record_for_part(part: Any) -> dict | None:
    return datasheet_record(part_mpn(part))


# ---------------------------------------------------------------------------------------
# Parameter access with provenance
# ---------------------------------------------------------------------------------------


class _P:
    """Parameter reader for one record; records the basis of each value used."""

    def __init__(self, rec: dict):
        self.rec = rec
        self.params = rec.get("params") or {}
        src = rec.get("source") or {}
        self.doc = f"{src.get('doc', '?')}, {src.get('rev', '?')}"
        self.basis: list[str] = []

    def has(self, name: str) -> bool:
        return name in self.params

    def value(self, name: str, *, prefer: tuple[str, ...] = ("typ",), allow_midpoint: bool = False) -> float:
        p = self.params.get(name)
        if not isinstance(p, dict):
            raise NotGenerated(f"datasheet value {name!r} not on record")
        for col in prefer:
            if isinstance(p.get(col), (int, float)):
                self._note(name, p, col, float(p[col]))
                return float(p[col])
        if allow_midpoint and isinstance(p.get("min"), (int, float)) and isinstance(p.get("max"), (int, float)):
            v = (float(p["min"]) + float(p["max"])) / 2.0
            self._note(name, p, "midpoint of min and max (no typical printed)", v)
            return v
        raise NotGenerated(f"datasheet value {name!r} has no {'/'.join(prefer)} column")

    def rows(self, name: str, x: str, *, col: str = "typ") -> list[tuple[float, float]]:
        p = self.params.get(name)
        if isinstance(p, dict) and isinstance(p.get("rows"), list):
            pts = sorted((float(r[x]), float(r[col])) for r in p["rows"] if x in r and isinstance(r.get(col), (int, float)))
            if pts:
                self.basis.append(
                    f"{name} = {', '.join(f'{v:g} at {x}={k:g}' for k, v in pts)} {p.get('unit', '')} ({col}); "
                    f"{p.get('cond', '')}; {self.doc}, {p.get('where', '')}"
                )
                return pts
        if isinstance(p, dict):
            return [(0.0, self.value(name, prefer=(col,)))]
        raise NotGenerated(f"datasheet value {name!r} not on record")

    def text(self, name: str) -> str:
        p = self.params.get(name)
        if not isinstance(p, dict) or not p.get("text"):
            raise NotGenerated(f"datasheet value {name!r} not on record")
        self.basis.append(f"{name} = {p['text']}; {self.doc}, {p.get('where', '')}")
        return str(p["text"])

    def _note(self, name: str, p: dict, col: str, v: float) -> None:
        self.basis.append(
            f"{name} = {v:g} {p.get('unit', '')} ({col}); {p.get('cond', '')}; {self.doc}, {p.get('where', '')}".replace(" ;", ";")
        )


def _pwl(var: str, pts: list[tuple[float, float]]) -> str:
    if len(pts) == 1:
        return f"{pts[0][1]:.6g}"
    body = ", ".join(f"{x:.6g},{y:.6g}" for x, y in pts)
    return f"pwl({var}, {body})"


# ---------------------------------------------------------------------------------------
# Pins
# ---------------------------------------------------------------------------------------


def part_pins(part: Any) -> list[tuple[str, str]]:
    """(number, name) of each physical pin, in natural number order, duplicates removed."""
    pins = getattr(part, "pins", None) or {}
    seq = pins.values() if isinstance(pins, dict) else pins
    seen: set[int] = set()
    out: list[tuple[str, str]] = []
    for p in seq:
        if id(p) in seen:
            continue
        seen.add(id(p))
        out.append((str(getattr(p, "num", "") or ""), str(getattr(p, "name", "") or "")))
    from openhac.util.sort_keys import natural_key

    out.sort(key=lambda t: natural_key(t[0]))
    return out


def _term(num: str) -> str:
    return "P" + re.sub(r"[^A-Za-z0-9]", "_", num)


class _Roles:
    def __init__(self, pins: list[tuple[str, str]]):
        self.pins = pins
        self.used: set[str] = set()

    def find(self, pattern: str, *, required: bool = True, what: str = "") -> str | None:
        rx = re.compile(pattern, re.IGNORECASE)
        for num, name in self.pins:
            if num not in self.used and rx.fullmatch(name.strip()):
                self.used.add(num)
                return num
        if required:
            raise NotGenerated(f"no pin named like {what or pattern} on the symbol")
        return None

    def find_all(self, pattern: str) -> list[str]:
        rx = re.compile(pattern, re.IGNORECASE)
        got = [n for n, name in self.pins if n not in self.used and rx.fullmatch(name.strip())]
        self.used.update(got)
        return got

    def rest(self) -> list[str]:
        return [n for n, _ in self.pins if n not in self.used]


_SUPPLY_SCALE = "min(1, max(0, V({a},{b})))"
_SUPPLY_SCALE_NOTE = (
    "a supply current is applied in full at 1 V and above and scales linearly to zero below 1 V, so an "
    "unpowered part draws nothing; the datasheet states the current only at its test voltage"
)


def _model_name(mpn: str) -> str:
    return "OH_" + re.sub(r"[^A-Za-z0-9]", "_", mpn).strip("_").upper()


def _assemble(name: str, terminals: list[tuple[str, str]], body: list[str], m: GeneratedModel) -> None:
    head = [f"* OpenHaC generated model {name} for {m.mpn} (behavioural; fidelity = behavioural)",
            "* Built from datasheet values only. Basis:"]
    head += [f"*   {b}" for b in m.basis]
    if m.assumptions:
        head.append("* Assumptions (not datasheet values):")
        head += [f"*   {a}" for a in m.assumptions]
    if m.hiz:
        head.append("* High-impedance pins (no DC model): " + ", ".join(
            f"{n} {nm}" for n, nm in terminals if n in m.hiz))
    ports = " ".join(_term(n) for n, _ in terminals)
    m.text = "\n".join(head + [f".subckt {name} {ports}"] + body + [f".ends {name}"]) + "\n"
    m.subckt = name
    m.terminals = terminals


# ---------------------------------------------------------------------------------------
# Family builders
# ---------------------------------------------------------------------------------------


def _regulator(p: _P, pins: list[tuple[str, str]], m: GeneratedModel) -> list[str]:
    if p.has("adjustable"):
        raise NotGenerated("adjustable regulators need their feedback divider; only fixed outputs are generated")
    r = _Roles(pins)
    vin = _term(r.find(r"VIN|VI|IN|INPUT|VCC", what="VIN"))
    vout = _term(r.find(r"VOUT|VO|OUT|OUTPUT", what="VOUT"))
    gnd = _term(r.find(r"GND|ADJ|ADJ/GND|GND/ADJ|VSS|GND_?\d*", what="GND"))
    en_num = r.find(r"EN|ENABLE|ON/OFF|ON_OFF|~?SHDN|~\{SHDN\}|CE", required=False)
    extra_gnd = r.find_all(r"GND_?\d*|EP|PAD|TAB")
    vnom = p.value("vout")
    vdo = _pwl("abs(I(VSNS))", p.rows("dropout", "iout"))
    iq = _pwl("abs(I(VSNS))", p.rows("iq", "iout"))
    body = []
    enable = "1"
    group = [n for n, _ in pins if _term(n) in (vin, vout, gnd)]
    gnd_num = next(n for n, _ in pins if _term(n) == gnd)
    vin_num = next(n for n, _ in pins if _term(n) == vin)
    if en_num:
        en = _term(en_num)
        if not (p.has("v_en_on") and p.has("v_en_off")):
            raise NotGenerated("regulator has an enable pin but its ON/OFF thresholds are not on record")
        von = p.value("v_en_on")
        voff = p.value("v_en_off")
        vth = (von + voff) / 2.0
        enable = f"(0.5*(1+tanh((V({en},{gnd})-{vth:.4g})/0.05)))"
        m.assumptions.append(
            f"enable switches at {vth:.3g} V, midway between the typical OFF ({voff:g} V) and ON ({von:g} V) "
            "levels, with a 50 mV smoothing width")
        if p.has("i_en_high"):
            ien = p.value("i_en_high")
            body.append(f"REN {en} {gnd} {5.0 / ien:.6g}")
            m.basis.append(f"enable input resistance {5.0 / ien:.4g} ohm = 5 V / ON/OFF input current at 5 V")
            group.append(en_num)
        else:
            m.hiz.append(en_num)
    body += [
        f"BREG nreg {gnd} V = {enable} * max(0, min({vnom:.6g}, V({vin},{gnd}) - {vdo}))",
        "VSNS nreg " + vout + " DC 0",
        f"FIN {vin} {gnd} VSNS 1",
        f"BIQ {vin} {gnd} I = ({iq}) * {_SUPPLY_SCALE.format(a=vin, b=gnd)}",
    ]
    m.assumptions.append("output current is drawn from VIN one-for-one (ground current added separately)")
    m.assumptions.append("the output sources current only through an ideal source; current limit and "
                         "thermal shutdown are not modelled")
    m.assumptions.append(_SUPPLY_SCALE_NOTE)
    m.dc_groups.append(group)
    m.drives.append(next(n for n, _ in pins if _term(n) == vout))
    m.hiz += extra_gnd + [n for n in r.rest()]
    vin_hi = float(p.params["vin_max"]["max"]) if p.has("vin_max") else None
    rows = sorted((r for r in (p.params.get("dropout", {}).get("rows") or []) if isinstance(r.get("typ"), (int, float))),
                  key=lambda r: float(r.get("iout", 0.0)))
    vin_lo = vnom + float(rows[0]["typ"]) if rows else None
    if vin_lo is not None:
        m.basis.append(f"minimum input {vin_lo:.4g} V = VOUT {vnom:g} V + typical dropout "
                       f"{float(rows[0]['typ']):g} V at {float(rows[0].get('iout', 0)):g} A (lowest current on record)")
    if vin_hi is not None or vin_lo is not None:
        m.ranges.append((vin_num, gnd_num, vin_lo, vin_hi, "input voltage"))
    return body


_OPAMP_OUT = re.compile(r"^(?:V?OUT|O)_?([A-D1-4])?$", re.I)
_OPAMP_IN = re.compile(r"^(?:IN_?([A-D1-4])?([+-])|([+-])IN_?([A-D1-4])?|IN([+-])_?([A-D1-4])?)$", re.I)


def _opamp(p: _P, pins: list[tuple[str, str]], m: GeneratedModel) -> list[str]:
    r = _Roles(pins)
    vp = _term(r.find(r"V\+|VCC|VDD|V_?PLUS|VS\+|\+VS", what="V+"))
    vm = _term(r.find(r"V-|VEE|VSS|GND|V_?MINUS|VS-|-VS", what="V-"))
    chans: dict[str, dict[str, str]] = {}
    for num, name in pins:
        n = name.strip()
        mo = _OPAMP_OUT.match(n)
        if mo:
            chans.setdefault((mo.group(1) or "A").upper(), {})["out"] = num
            continue
        mi = _OPAMP_IN.match(n)
        if mi:
            ch = (mi.group(1) or mi.group(4) or mi.group(6) or "A").upper()
            sign = mi.group(2) or mi.group(3) or mi.group(5)
            chans.setdefault(ch, {})["inp" if sign == "+" else "inn"] = num
    chans = {k: v for k, v in chans.items() if {"out", "inp", "inn"} <= set(v)}
    if not chans:
        raise NotGenerated("no complete op-amp channel (OUT, IN+, IN-) found among the pin names")
    avd = p.value("avd")
    voh = p.value("v_oh_drop")
    vol = p.value("v_ol")
    icc = p.value("icc_total")
    ios = p.value("ios")
    rout = 5.0 / ios
    m.basis.append(f"output resistance {rout:.4g} ohm = 5 V / output short-circuit current, at VCC = 5 V")
    body = [f"BIQ {vp} {vm} I = {icc:.6g} * {_SUPPLY_SCALE.format(a=vp, b=vm)}"]
    for ch, t in sorted(chans.items()):
        o, ip, im = _term(t["out"]), _term(t["inp"]), _term(t["inn"])
        r.used.update(t.values())
        body += [
            f"BO{ch} no{ch} {vm} V = min(max({avd:.6g}*V({ip},{im}), {vol:.6g}), V({vp},{vm})-{voh:.6g})",
            f"RO{ch} no{ch} {o} {rout:.6g}",
        ]
        m.dc_groups.append([t["out"]])
        m.hiz += [t["inp"], t["inn"]]
    vp_num = next(n for n, _ in pins if _term(n) == vp)
    vm_num = next(n for n, _ in pins if _term(n) == vm)
    # Each output is DC-connected to the rails through its output stage.
    m.dc_groups = [[vp_num, vm_num] + [g[0] for g in m.dc_groups]]
    if p.has("vcc_range"):
        lim = p.params["vcc_range"]
        m.ranges.append((vp_num, vm_num, lim.get("min"), lim.get("max"), "supply"))
    m.assumptions.append("input offset voltage and bias current are not applied (their sign is not specified)")
    m.assumptions.append("the output stage is an ideal clamp to the stated swing behind a fixed output resistance")
    m.assumptions.append(f"supply current is split evenly only in the sense that all {len(chans)} channel(s) share "
                         "the stated total; " + _SUPPLY_SCALE_NOTE)
    m.hiz += r.rest()
    return body


def _mosfet(p: _P, pins: list[tuple[str, str]], m: GeneratedModel) -> list[str]:
    r = _Roles(pins)
    d = _term(r.find(r"D|DRAIN|D_?\d*", what="D"))
    g = _term(r.find(r"G|GATE", what="G"))
    s = _term(r.find(r"S|SOURCE|S_?\d*", what="S"))
    ch = p.text("channel").upper()[:1]
    if ch not in ("N", "P"):
        raise NotGenerated("MOSFET channel type not on record")
    vth = p.value("vth")
    rows = p.params.get("rds_on", {}).get("rows") or []
    if not rows:
        raise NotGenerated("Rds(on) not on record")
    best = max(rows, key=lambda row: abs(float(row["vgs"])))
    rds, vgs = float(best["typ"]), float(best["vgs"])
    over = abs(vgs) - abs(vth)
    if over <= 0:
        raise NotGenerated("Rds(on) test VGS is not above the threshold voltage")
    kp = 1.0 / (rds * over)
    m.basis.append(f"rds_on = {rds:g} ohm (typ) at VGS = {vgs:g} V; {p.doc}, {p.params['rds_on'].get('where', '')}")
    m.basis.append(f"KP = 1 / (Rds(on) * (|VGS| - |Vth|)) = {kp:.4g} A/V^2 (LEVEL-1, W = L)")
    for row in rows:
        if row is best:
            continue
        ov = abs(float(row["vgs"])) - abs(vth)
        if ov > 0:
            pred = 1.0 / (kp * ov)
            m.assumptions.append(
                f"LEVEL-1 fit check: predicts Rds(on) = {pred * 1e3:.0f} mohm at VGS = {float(row['vgs']):g} V, "
                f"datasheet typ {float(row['typ']) * 1e3:.0f} mohm")
    mtype = "PMOS" if ch == "P" else "NMOS"
    body = [f"M1 {d} {g} {s} {s} MOD_{mtype} L=1u W=1u",
            f".model MOD_{mtype} {mtype} (LEVEL=1 VTO={vth:.6g} KP={kp:.6g})"]
    if p.has("vsd"):
        vsd = abs(p.value("vsd"))
        isd = abs(p.value("is_diode", prefer=("typ", "max"))) if p.has("is_diode") else 0.0
        if isd > 0:
            i_s = isd / math.exp(vsd / _VT)
            a, k = (d, s) if ch == "P" else (s, d)
            body += [f"DBODY {a} {k} MOD_DBODY", f".model MOD_DBODY D (IS={i_s:.4g} N=1)"]
            m.basis.append(f"body diode IS = {i_s:.3g} A from VSD = {vsd:g} V at IS = {isd:g} A")
            m.assumptions.append("body diode emission coefficient N = 1")
    if p.has("ciss"):
        body.append(f"CGS {g} {s} {p.value('ciss'):.6g}")
        m.assumptions.append("Ciss is placed gate-to-source (Cgd not separated)")
    m.dc_groups.append([n for n, _ in pins if _term(n) in (d, s)])
    m.hiz += [n for n, _ in pins if _term(n) == g] + r.rest()
    return body


def _two_terminal_open(p: _P, pins: list[tuple[str, str]], m: GeneratedModel, *, crystal: bool) -> list[str]:
    term_pins = [(n, nm) for n, nm in pins if not re.fullmatch(r"GND_?\d*|CASE|NC", nm.strip(), re.I)]
    if len(term_pins) != 2:
        raise NotGenerated(f"expected 2 signal terminals, found {len(term_pins)}")
    a, b = _term(term_pins[0][0]), _term(term_pins[1][0])
    rins = p.value("r_insulation", prefer=("typ", "min"))
    body = [f"RINS {a} {b} {rins:.6g}"]
    if crystal:
        if p.has("c0"):
            body.append(f"C0 {a} {b} {p.value('c0', prefer=('typ', 'max')):.6g}")
        m.assumptions.append("motional branch omitted: motional capacitance C1 is not stated, so this model is "
                             "valid for DC and low-frequency analysis only, not oscillation")
    else:
        if p.has("contact_form"):
            p.text("contact_form")
        m.assumptions.append("operating point with the switch not pressed (contact open)")
    m.dc_groups.append([term_pins[0][0], term_pins[1][0]])
    m.hiz += [n for n, _ in pins if n not in (term_pins[0][0], term_pins[1][0])]
    return body


def _can_transceiver(p: _P, pins: list[tuple[str, str]], m: GeneratedModel) -> list[str]:
    r = _Roles(pins)
    vcc = _term(r.find(r"VCC", what="VCC"))
    gnd = _term(r.find(r"GND", what="GND"))
    vio_num = r.find(r"VIO", required=False)
    vio = _term(vio_num) if vio_num else vcc
    txd = _term(r.find(r"TXD", what="TXD"))
    rxd = _term(r.find(r"RXD", what="RXD"))
    canh = _term(r.find(r"CANH", what="CANH"))
    canl = _term(r.find(r"CANL", what="CANL"))
    s_num = r.find(r"S|STB|RS", required=False)
    icc = p.value("icc")
    ratio = p.value("v_bus_rec_ratio")
    ri = p.value("ri_bus")
    itx = p.value("i_txd_pullup")
    ioh = p.value("rxd_ioh")
    rrxd = 0.4 / ioh
    m.basis.append(f"RXD output resistance {rrxd:.4g} ohm = 0.4 V / IOH")
    body = [
        f"BICC {vcc} {gnd} I = {icc:.6g} * {_SUPPLY_SCALE.format(a=vcc, b=gnd)}",
        f"EBIAS nbias {gnd} VALUE = {{ {ratio:.6g} * V({vcc},{gnd}) }}",
        f"RIH {canh} nbias {ri:.6g}",
        f"RIL {canl} nbias {ri:.6g}",
        f"BTXD {vio} {txd} I = {itx:.6g} * min(1, max(0, V({vio},{txd})/0.2))",
        f"RRXD {rxd} {vio} {rrxd:.6g}",
    ]
    if vio_num and p.has("iio"):
        body.append(f"BIIO {vio} {gnd} I = {p.value('iio'):.6g} * {_SUPPLY_SCALE.format(a=vio, b=gnd)}")
    group = [vcc, gnd, vio, txd, rxd, canh, canl]
    if s_num and p.has("i_s_pulldown"):
        s = _term(s_num)
        body.append(f"BS {s} {gnd} I = {p.value('i_s_pulldown'):.6g} * min(1, max(0, V({s},{gnd})/0.2))")
        group.append(s)
    elif s_num:
        m.hiz.append(s_num)
    m.assumptions.append(str(m_state(p) or "Normal mode, bus recessive"))
    m.assumptions.append("pin pull currents saturate within 0.2 V of their rail (the datasheet gives the current at one "
                         "pin voltage only)")
    m.assumptions.append("RXD is modelled high (recessive bus) through the resistance implied by IOH at VIO - 0.4 V")
    m.assumptions.append(_SUPPLY_SCALE_NOTE)
    m.dc_groups.append([n for n, _ in pins if _term(n) in group])
    m.hiz += r.rest()
    vcc_num = next(n for n, _ in pins if _term(n) == vcc)
    gnd_num = next(n for n, _ in pins if _term(n) == gnd)
    for key, pin_num, label in (("vcc_range", vcc_num, "VCC supply"), ("vio_range", vio_num, "VIO supply")):
        if pin_num and p.has(key):
            lim = p.params[key]
            m.ranges.append((pin_num, gnd_num, lim.get("min"), lim.get("max"), label))
    return body


def m_state(p: _P) -> str:
    st = p.rec.get("op_state")
    return f"operating state: {st}" if st else ""


def _digital_load(p: _P, pins: list[tuple[str, str]], m: GeneratedModel) -> list[str]:
    names = {n: nm.strip().upper() for n, nm in pins}

    def pick(prefs: list[str], fallback: str) -> list[str]:
        got: list[str] = []
        for pref in prefs:
            rx = re.compile(rf"{re.escape(pref.upper())}(_?\d+)?")
            got += [n for n, nm in names.items() if rx.fullmatch(nm) and n not in got]
        if not got:
            rx = re.compile(fallback, re.I)
            got = [n for n, nm in names.items() if rx.fullmatch(nm)]
        return got

    sup = pick(list(p.rec.get("supply_pins") or []), r"VCC|VDD|3V3|VIN")
    gnd = pick(list(p.rec.get("ground_pins") or []), r"GND(_?\d+)?|VSS(_?\d+)?")
    if not sup or not gnd:
        raise NotGenerated("supply or ground pin not identified")
    icc_name = "icc_active" if p.has("icc_active") else "icc_idle"
    icc = p.value(icc_name, prefer=("typ", "max"))
    if not isinstance((p.params.get(icc_name) or {}).get("typ"), (int, float)):
        m.assumptions.append(f"{icc_name}: the datasheet prints no typical value, so the maximum is used "
                             "(worst-case load on the rail)")
    v, g = _term(sup[0]), _term(gnd[0])
    body = [f"BICC {v} {g} I = {icc:.6g} * {_SUPPLY_SCALE.format(a=v, b=g)}"]
    group = [sup[0], gnd[0]]
    rst = p.rec.get("reset_pin")
    if rst and p.has("r_reset_pullup"):
        rn = [n for n, nm in names.items() if nm == str(rst).upper()]
        if rn:
            rpu = p.value("r_reset_pullup", allow_midpoint=True)
            body.append(f"RRST {_term(rn[0])} {v} {rpu:.6g}")
            group.append(rn[0])
    st = m_state(p)
    if st:
        m.assumptions.append(st)
    m.assumptions.append("supply current is drawn on the first supply pin only; other supply and ground pins and all "
                         "I/O pins are high-impedance (I/O leakage is at most the datasheet's input leakage)")
    m.assumptions.append(_SUPPLY_SCALE_NOTE)
    m.dc_groups.append(group)
    m.hiz += [n for n, _ in pins if n not in group]
    if p.has("vcc_range"):
        lim = p.params["vcc_range"]
        m.ranges.append((sup[0], gnd[0], lim.get("min"), lim.get("max"), "supply"))
    return body


_BUILDERS = {
    "regulator_linear": _regulator,
    "opamp": _opamp,
    "mosfet": _mosfet,
    "crystal": lambda p, pins, m: _two_terminal_open(p, pins, m, crystal=True),
    "switch": lambda p, pins, m: _two_terminal_open(p, pins, m, crystal=False),
    "memory": _digital_load,
    "sensor": _digital_load,
    "mcu": _digital_load,
}


def generate_model(part: Any) -> GeneratedModel:
    """Generated model for *part*, or :class:`NotGenerated` with the reason."""
    rec = record_for_part(part)
    if rec is None:
        raise NotGenerated(f"no datasheet parameters on record for MPN {part_mpn(part) or '(none)'}")
    family = str(rec.get("family") or "")
    p = _P(rec)
    pins = part_pins(part)
    if not pins:
        raise NotGenerated("part has no pins")
    m = GeneratedModel(subckt="", text="", terminals=[], dc_groups=[], hiz=[], mpn=str(rec.get("mpn")), family=family)
    if family == "interface" and p.has("ri_bus"):
        body = _can_transceiver(p, pins, m)
    elif family in _BUILDERS:
        body = _BUILDERS[family](p, pins, m)
    else:
        raise NotGenerated(f"no generator for family {family!r}")
    if rec.get("variant_note"):
        m.assumptions.insert(0, str(rec["variant_note"]))
    m.basis = p.basis + m.basis
    m.hiz = [n for n in dict.fromkeys(m.hiz)]
    _assemble(_model_name(str(rec.get("mpn"))), pins, body, m)
    return m


def try_generate(part: Any) -> tuple[GeneratedModel | None, str]:
    try:
        return generate_model(part), ""
    except NotGenerated as e:
        return None, str(e)


def range_violations(model: GeneratedModel, pin_node: dict[str, str], node_volts: dict[str, float]) -> list[str]:
    """Datasheet supply limits broken by declared rail voltages. *pin_node* maps pin number to deck node."""
    out = []
    for pin, ref, vmin, vmax, label in model.ranges:
        a, b = node_volts.get(pin_node.get(pin, "")), node_volts.get(pin_node.get(ref, ""), None)
        if pin_node.get(ref) == "0":
            b = 0.0
        if a is None or b is None:
            continue
        v = a - b
        if (vmin is not None and v < vmin) or (vmax is not None and v > vmax):
            lo = f"{vmin:g}" if vmin is not None else "-"
            hi = f"{vmax:g}" if vmax is not None else "-"
            out.append(f"{model.mpn} {label} is {v:g} V, outside the datasheet range {lo} to {hi} V")
    return out
