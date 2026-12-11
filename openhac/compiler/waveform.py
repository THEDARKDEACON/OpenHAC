"""Time-domain waveforms on routed nets: the routed path from driver to receiver becomes a chain
of transmission lines (impedance and delay of each section from the 2D field solve, DC
resistance in series), driven by a ramp source behind an output resistance and loaded by the
receiver's capacitance or a termination. ngspice runs the transient; this module measures what a
scope would: overshoot, undershoot, ringback into the threshold band, monotonic crossing,
settling, and, for a bit stream, the eye opening.

Driver and receiver are behavioural (resistance, edge, capacitance), not IBIS: the values come
from the interface standard or the part's datasheet when given, else stated defaults. Vias,
stubs to other receivers and frequency-dependent loss are not modelled (listed in the result).
"""

from __future__ import annotations

import math
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

RHO_CU = 1.72e-8  # ohm m, 20 C


@dataclass
class Section:
    length_mm: float
    z0: float
    eps_eff: float
    r_ohm: float = 0.0  # DC resistance of the section
    kind: str = "line"  # "line" or "resistor" (a series part; z0/eps_eff unused, r_ohm its value)

    @property
    def delay_s(self) -> float:
        return self.length_mm * 1e-3 * math.sqrt(self.eps_eff) / 299_792_458.0 if self.kind == "line" else 0.0


@dataclass
class Driver:
    v_high: float = 3.3
    edge_s: float = 1e-9  # 10-90 %
    r_out: float = 30.0
    basis: str = "assumed: 30 ohm CMOS driver"


@dataclass
class Load:
    c_pf: float = 5.0
    r_term: float | None = None  # to ground (or to v_term)
    v_term: float = 0.0
    v_ih: float | None = None
    v_il: float | None = None
    basis: str = "assumed: 5 pF CMOS input"


@dataclass
class Result:
    t: list[float]
    v: list[float]
    metrics: dict = field(default_factory=dict)
    deck: str = ""


def coalesce(sections: list[Section], min_td_s: float) -> list[Section]:
    """Merge runs of line sections shorter than *min_td_s* (electrically short pieces: corners,
    neck-downs) into one section with the same total inductance and capacitance:
    Z = sqrt(sum L / sum C), TD = sqrt(sum L * sum C). Series resistors break a run. Keeps the
    simulator's time step tied to the edge, not to the shortest segment."""
    out: list[Section] = []
    grp: list[Section] = []

    def flush() -> None:
        if not grp:
            return
        if len(grp) == 1:
            out.append(grp[0])
        else:
            ltot = sum(x.z0 * x.delay_s for x in grp)
            ctot = sum(x.delay_s / x.z0 for x in grp if x.z0 > 0)
            length = sum(x.length_mm for x in grp)
            td = math.sqrt(ltot * ctot)
            ee = (td * 299_792_458.0 / (length * 1e-3)) ** 2 if length > 0 else 1.0
            out.append(Section(length, math.sqrt(ltot / ctot) if ctot else grp[0].z0, ee, sum(x.r_ohm for x in grp)))
        grp.clear()

    for sec in sections:
        if sec.kind != "line":
            flush()
            out.append(sec)
            continue
        grp.append(sec)
        if sum(x.delay_s for x in grp) >= min_td_s:
            flush()
    flush()
    return out


def track_resistance(length_mm: float, width_mm: float, cu_mm: float = 0.035) -> float:
    return RHO_CU * length_mm * 1e-3 / (width_mm * 1e-3 * cu_mm * 1e-3)


def _ramp_pwl(v0: float, v1: float, t0: float, edge_s: float) -> list[tuple[float, float]]:
    full = edge_s / 0.8  # 10-90 % edge -> full linear ramp
    return [(t0, v0), (t0 + full, v1)]


def prbs7(n: int, seed: int = 0x7F) -> list[int]:
    """PRBS-7 (x^7 + x^6 + 1), the usual pattern for an eye."""
    s = seed & 0x7F or 1
    out = []
    for _ in range(n):
        b = ((s >> 6) ^ (s >> 5)) & 1
        s = ((s << 1) | b) & 0x7F
        out.append(b)
    return out


def _deck(sections: list[Section], drv: Driver, load: Load, pwl: list[tuple[float, float]], t_stop: float,
          t_step: float, out_path: Path) -> str:
    L = ["* openhac waveform", f"VDRV drv 0 PWL({' '.join(f'{t:.6e} {v:.6g}' for t, v in pwl)})",
         f"RDRV drv n0 {max(drv.r_out, 1e-3):.6g}"]
    node = 0
    for k, s in enumerate(sections):
        a, b = f"n{node}", f"n{node + 1}"
        if s.kind == "resistor":
            L.append(f"RS{k} {a} {b} {max(s.r_ohm, 1e-3):.6g}")
            node += 1
            continue
        if s.r_ohm > 1e-6:
            L.append(f"RL{k} {a} m{k} {s.r_ohm:.6g}")
            a = f"m{k}"
        if s.delay_s <= 0:
            L.append(f"RZ{k} {a} {b} 1e-3")
        else:
            L.append(f"T{k} {a} 0 {b} 0 Z0={s.z0:.6g} TD={s.delay_s:.6e}")
        node += 1
    rx = f"n{node}"
    L.append(f"CRX {rx} 0 {max(load.c_pf, 1e-3)}p")
    if load.r_term:
        if load.v_term:
            L.append(f"VTT vtt 0 {load.v_term:.6g}")
            L.append(f"RTERM {rx} vtt {load.r_term:.6g}")
        else:
            L.append(f"RTERM {rx} 0 {load.r_term:.6g}")
    L += [".control", f"tran {t_step:.4e} {t_stop:.4e} 0 {t_step:.4e}", f"wrdata {out_path} v({rx})", "quit", ".endc",
          ".end"]
    return "\n".join(L) + "\n"


def _run(deck: str, work: Path) -> tuple[list[float], list[float]]:
    from openhac.compiler.ngspice_runner import parse_wrdata_file, run_ngspice_headless

    cir = work / "wave.cir"
    cir.write_text(deck)
    run_ngspice_headless(cir, log_path=work / "wave.log", timeout_s=120)
    cols = parse_wrdata_file(work / "wave.out")
    if not cols["x"]:
        raise RuntimeError("ngspice wrote no waveform: " + (work / "wave.log").read_text()[-400:])
    return cols["x"], cols["y0"]


def _metrics(t: list[float], v: list[float], v_low: float, v_high: float, t_edge0: float, load: Load,
             t_src50: float) -> dict:
    """*t_edge0*: start of the source ramp; *t_src50*: the source's 50 % point (delay reference)."""
    swing = v_high - v_low
    final = v[-1]
    vih = load.v_ih if load.v_ih is not None else v_low + 0.7 * swing
    vil = load.v_il if load.v_il is not None else v_low + 0.3 * swing
    peak, trough = max(v), min(v)
    # first crossing of 50 % and of vih
    t50 = next((ti for ti, vi in zip(t, v) if vi >= v_low + 0.5 * swing), None)
    i_ih = next((i for i, vi in enumerate(v) if vi >= vih), None)
    ringback = None
    non_mono = False
    if i_ih is not None:
        after = v[i_ih:]
        lowest = min(after)
        ringback = vih - lowest if lowest < vih else 0.0
        non_mono = lowest < vil  # re-crossed the whole threshold band
    band = 0.05 * abs(swing)
    settle = None
    for i in range(len(v) - 1, -1, -1):
        if abs(v[i] - final) > band:
            settle = t[i + 1] - t_edge0 if i + 1 < len(t) else None
            break
    return {"final_v": round(final, 4), "overshoot_v": round(max(0.0, peak - v_high), 4),
            "overshoot_pct": round(100 * max(0.0, peak - v_high) / abs(swing), 1),
            "undershoot_v": round(max(0.0, v_low - trough), 4),
            "delay_50_ps": round((t50 - t_src50) * 1e12, 1) if t50 is not None else None,
            "ringback_v": None if ringback is None else round(ringback, 4),
            "recrosses_threshold": non_mono, "settle_5pct_ns": None if settle is None else round(settle * 1e9, 3),
            "reaches_vih": i_ih is not None, "v_ih": round(vih, 3), "v_il": round(vil, 3)}


def step_response(sections: list[Section], drv: Driver, load: Load, *, work_dir: str | Path | None = None,
                  t_stop: float | None = None) -> Result:
    """Rising edge from 0 to drv.v_high at the far end of the chain."""
    total_td = sum(s.delay_s for s in sections)
    tau = (drv.r_out + sum(s.r_ohm for s in sections)) * load.c_pf * 1e-12
    t0 = 0.1e-9
    t_stop = t_stop or (t0 + drv.edge_s / 0.8 + 12 * total_td + 10 * tau + 2e-9)
    step = min(drv.edge_s / 40, max(total_td / 20, 1e-12)) if total_td else drv.edge_s / 40
    with tempfile.TemporaryDirectory(dir=work_dir) as td:
        work = Path(td)
        pwl = [(0.0, 0.0)] + _ramp_pwl(0.0, drv.v_high, t0, drv.edge_s)
        deck = _deck(sections, drv, load, pwl, t_stop, step, work / "wave.out")
        t, v = _run(deck, work)
    final_ideal = drv.v_high
    if load.r_term:
        rser = drv.r_out + sum(s.r_ohm for s in sections)
        final_ideal = load.v_term + (drv.v_high - load.v_term) * load.r_term / (load.r_term + rser)
    m = _metrics(t, v, 0.0, final_ideal, t0, load, t0 + drv.edge_s / 0.8 / 2)
    m["one_way_delay_ps"] = round(total_td * 1e12, 1)
    return Result(t, v, m, deck)


def eye(sections: list[Section], drv: Driver, load: Load, *, bit_s: float, n_bits: int = 127,
        work_dir: str | Path | None = None, differential: bool = False) -> Result:
    """PRBS-7 stream at *bit_s* per bit through the chain; eye height (at the best sampling
    phase) and width (at the mid threshold). *differential*: the stream swings +-v_high (the
    odd-mode view of a pair; the result is the differential voltage /2)."""
    bits = prbs7(n_bits)
    lo = -drv.v_high if differential else 0.0
    hi = drv.v_high
    full = drv.edge_s / 0.8
    pwl = [(0.0, lo if not bits[0] else hi)]
    for k in range(1, len(bits)):
        if bits[k] != bits[k - 1]:
            tk = k * bit_s
            pwl += [(tk, hi if bits[k - 1] else lo), (tk + full, hi if bits[k] else lo)]
    t_stop = len(bits) * bit_s
    total_td = sum(s.delay_s for s in sections)
    step = min(drv.edge_s / 20, bit_s / 50)
    with tempfile.TemporaryDirectory(dir=work_dir) as td:
        work = Path(td)
        deck = _deck(sections, drv, load, pwl, t_stop, step, work / "wave.out")
        t, v = _run(deck, work)
    skip = 8 * bit_s + total_td  # settle the start-up
    mid = (hi + lo) / 2 if not load.r_term else None
    if mid is None:
        vals = [vi for ti, vi in zip(t, v) if ti > skip]
        mid = (max(vals) + min(vals)) / 2 if vals else 0.0
    best_h, best_phase = -1e9, 0.0
    ones_lo: dict[int, float] = {}
    zeros_hi: dict[int, float] = {}
    nph = 32
    for ti, vi in zip(t, v):
        if ti < skip:
            continue
        k = int((ti - total_td) // bit_s)
        if k < 0 or k >= len(bits):
            continue
        ph = int(((ti - total_td) / bit_s - k) * nph) % nph
        if bits[k]:
            ones_lo[ph] = min(ones_lo.get(ph, 1e9), vi)
        else:
            zeros_hi[ph] = max(zeros_hi.get(ph, -1e9), vi)
    open_phases = []
    for ph in range(nph):
        if ph in ones_lo and ph in zeros_hi:
            h = ones_lo[ph] - zeros_hi[ph]
            if h > best_h:
                best_h, best_phase = h, ph / nph
            if ones_lo[ph] > mid > zeros_hi[ph]:
                open_phases.append(ph)
    width_ui = len(open_phases) / nph
    m = {"bit_rate_mbps": round(1e-6 / bit_s, 3), "eye_height_v": round(best_h, 4),
         "eye_height_pct": round(100 * best_h / (hi - lo), 1), "eye_width_ui": round(width_ui, 3),
         "best_phase_ui": round(best_phase, 3), "one_way_delay_ps": round(total_td * 1e12, 1)}
    return Result(t, v, m, deck)
