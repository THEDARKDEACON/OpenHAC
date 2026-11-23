"""SPS-056 — temperature / Monte Carlo / corner sweep helpers for ngspice."""

from __future__ import annotations

from typing import Any


def emit_temp_sweep_control(
    temps_c: list[float],
    *,
    probe_nets: list[str],
) -> list[str]:
    """Return `.control` lines that run `.op` at each temperature and print probes."""
    lines = [".control"]
    for t in temps_c:
        lines.append(f"set temp = {float(t)}")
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
