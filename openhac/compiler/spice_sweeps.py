"""SPS-056 — temperature and Monte Carlo sweeps of the SPICE deck ``openhac simulate`` writes.

``openhac simulate … --temp-sweep -40,25,85`` re-runs the operating point at each temperature;
``--monte-carlo N --mc-tol 0.05`` re-runs it N times with every top-level R, C and L drawn
within ±tol of its value. Both print the deck's own probe nets (its ``.control`` prints: the
rails) and write ``<name>.openhac-spice-sweep.json`` with per-run voltages and min / max / mean
per probe. Draws are deterministic (seeded LCG), so a sweep repeats exactly.

Limits: an operating-point sweep only. Behavioural part models (the ``OH_*`` subcircuits) have
no temperature coefficients, so a temperature sweep moves only the SPICE primitives (diodes,
transistors, resistors with TC); part-model tolerances are not drawn.
"""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any


def emit_temp_sweep_control(
    temps_c: list[float],
    *,
    probe_nets: list[str],
) -> list[str]:
    """Return `.control` lines that run `.op` at each temperature and print probes."""
    lines = [".control"]
    for t in temps_c:
        lines.append(f"option temp = {float(t)}")
        lines.append("op")
        for net in probe_nets:
            tok = str(net).replace("(", "").replace(")", "")
            lines.append(f"print v({tok})")
        lines.append(f"echo TEMP_DONE {float(t)}")
    lines.append("quit")
    lines.append(".endc")
    return lines


def parse_temp_sweep_log(text: str) -> dict[str, Any]:
    """Collect per-temp probe voltages from a sweep log."""
    from openhac.compiler.ngspice_runner import parse_ngspice_op_voltages

    sections: list[tuple[float, str]] = []
    cur_temp = None
    buf: list[str] = []
    for ln in (text or "").splitlines():
        if ln.strip().startswith("TEMP_DONE"):
            parts = ln.split()
            try:
                t = float(parts[-1])
            except (IndexError, ValueError):
                t = float(cur_temp or 25.0)
            sections.append((t, "\n".join(buf)))
            buf = []
            cur_temp = t
        else:
            buf.append(ln)
    by_temp: dict[str, dict[str, float]] = {}
    for t, body in sections:
        by_temp[str(t)] = parse_ngspice_op_voltages(body)
    # Aggregate min/max per probe across temps.
    probes: dict[str, dict[str, float]] = {}
    for _t, volts in by_temp.items():
        for k, v in volts.items():
            slot = probes.setdefault(k, {"min": v, "max": v})
            slot["min"] = min(slot["min"], v)
            slot["max"] = max(slot["max"], v)
    return {"by_temp": by_temp, "probe_minmax": probes}


def monte_carlo_scale_factors(n: int, tol_frac: float = 0.01, seed: int = 1) -> list[float]:
    """Deterministic pseudo-random scale factors in [1-tol, 1+tol] for MC (SPS-056)."""
    if n <= 0:
        return []
    # LCG for reproducibility without numpy dependency.
    a, c, m = 1103515245, 12345, 2**31
    x = int(seed) & 0x7FFFFFFF
    out = []
    for _ in range(int(n)):
        x = (a * x + c) % m
        u = x / m  # [0,1)
        out.append(1.0 + (2.0 * u - 1.0) * float(tol_frac))
    return out


_SUFFIX = (("meg", 1e6), ("mil", 25.4e-6), ("t", 1e12), ("g", 1e9), ("k", 1e3), ("m", 1e-3),
           ("u", 1e-6), ("\u00b5", 1e-6), ("n", 1e-9), ("p", 1e-12), ("f", 1e-15))
_NUM = re.compile(r"^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)([a-zA-Z\u00b5]*)$")


def parse_spice_value(tok: str) -> float | None:
    """``4.7k`` → 4700.0, ``100n`` → 1e-7, ``1meg`` → 1e6; None for expressions and models."""
    m = _NUM.match(str(tok).strip())
    if not m:
        return None
    num, unit = float(m.group(1)), m.group(2).lower()
    for suf, mult in _SUFFIX:
        if unit.startswith(suf):
            return num * mult
    return num  # trailing units such as "ohm" / "F" carry no scale


def deck_probes(cir_text: str) -> list[str]:
    """Nets the deck itself prints (``print v(NET)`` in its ``.control`` block)."""
    out: list[str] = []
    for m in re.finditer(r"^\s*print\s+v\(([^)]+)\)", cir_text or "", re.M | re.I):
        if m.group(1) not in out:
            out.append(m.group(1))
    return out


def deck_without_control(cir_text: str) -> str:
    """The deck minus its ``.control … .endc`` block and final ``.end``, ready for a new control."""
    text = re.sub(r"^\.control\b.*?^\.endc\b[^\n]*\n?", "", cir_text or "", flags=re.M | re.S | re.I)
    return re.sub(r"^\.end\s*$", "", text, flags=re.M | re.I).rstrip() + "\n"


def scale_passives(cir_text: str, *, tol_frac: float, seed: int) -> tuple[str, int]:
    """Draw each top-level R / C / L value within ±tol (one factor per part). Returns (deck, n).

    Lines inside ``.subckt`` (part models) and the 1 GΩ ``RHIZ_*`` pin-holders the generator adds
    for unconnected pins are left alone.
    """
    lines = (cir_text or "").splitlines()
    idx: list[int] = []
    depth = 0
    for i, ln in enumerate(lines):
        low = ln.strip().lower()
        if low.startswith(".subckt"):
            depth += 1
        elif low.startswith(".ends"):
            depth = max(0, depth - 1)
        elif depth == 0 and low[:1] in ("r", "c", "l") and not low.startswith("rhiz_"):
            parts = ln.split()
            if len(parts) >= 4 and parse_spice_value(parts[3]) is not None:
                idx.append(i)
    factors = monte_carlo_scale_factors(len(idx), tol_frac=tol_frac, seed=seed)
    for i, f in zip(idx, factors):
        parts = lines[i].split()
        parts[3] = f"{parse_spice_value(parts[3]) * f:.6g}"
        lines[i] = " ".join(parts)
    return "\n".join(lines) + "\n", len(idx)


def _run_deck(text: str, path: Path, timeout_s: float) -> str:
    from openhac.compiler.ngspice_runner import run_ngspice_headless

    path.write_text(text, encoding="utf-8")
    log = run_ngspice_headless(path, timeout_s=timeout_s)
    return Path(log).read_text(encoding="utf-8", errors="replace")


def _stats(values: list[float]) -> dict[str, float]:
    mean = sum(values) / len(values)
    sd = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
    return {"min": min(values), "max": max(values), "mean": mean, "std": sd}


def run_temp_sweep(cir_path: str | Path, temps_c: list[float], *, probes: list[str] | None = None,
                   timeout_s: float = 60.0) -> dict[str, Any]:
    """Operating point of the deck at each temperature, in one ngspice run."""
    cir = Path(cir_path)
    text = cir.read_text(encoding="utf-8", errors="replace")
    probes = probes or deck_probes(text)
    if not probes:
        raise ValueError(f"{cir.name}: no probe nets (the deck prints none; pass --probe NET)")
    deck = deck_without_control(text) + "\n".join(emit_temp_sweep_control(temps_c, probe_nets=probes)) + "\n.end\n"
    log = _run_deck(deck, cir.with_name(cir.stem + ".temp-sweep.cir"), timeout_s)
    res = parse_temp_sweep_log(log)
    return {"kind": "temperature", "temps_c": [float(t) for t in temps_c], "probes": probes, **res}


def run_monte_carlo(cir_path: str | Path, runs: int, *, tol_frac: float = 0.05, seed: int = 1,
                    probes: list[str] | None = None, temp_c: float | None = None,
                    timeout_s: float = 60.0) -> dict[str, Any]:
    """*runs* operating points, each with every top-level R / C / L drawn within ±tol."""
    from openhac.compiler.ngspice_runner import parse_ngspice_op_voltages

    cir = Path(cir_path)
    text = cir.read_text(encoding="utf-8", errors="replace")
    probes = probes or deck_probes(text)
    if not probes:
        raise ValueError(f"{cir.name}: no probe nets (the deck prints none; pass --probe NET)")
    base = deck_without_control(text)
    control = "\n".join(emit_temp_sweep_control([27.0 if temp_c is None else temp_c], probe_nets=probes))
    per_run: list[dict[str, float]] = []
    failed: list[dict[str, Any]] = []
    scaled = 0
    for r in range(int(runs)):
        deck, scaled = scale_passives(base, tol_frac=tol_frac, seed=seed + r)
        try:
            log = _run_deck(deck + control + "\n.end\n", cir.with_name(cir.stem + ".mc.cir"), timeout_s)
            per_run.append(parse_ngspice_op_voltages(log))
        except Exception as e:  # noqa: BLE001 - one non-converging draw is a result, not a crash
            failed.append({"run": r, "seed": seed + r, "error": str(e)[:300]})
    stats: dict[str, dict[str, float]] = {}
    for p in probes:
        vals = [v[p.lower()] for v in per_run if p.lower() in v]
        if vals:
            stats[p.lower()] = _stats(vals)
    return {"kind": "monte_carlo", "runs": int(runs), "tol_frac": float(tol_frac), "seed": int(seed),
            "temp_c": 27.0 if temp_c is None else float(temp_c), "parts_drawn": scaled, "probes": probes,
            "probe_stats": stats, "failed_runs": failed, "by_run": per_run}
