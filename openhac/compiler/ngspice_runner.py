from __future__ import annotations

import re
import shutil
import subprocess
import warnings
from pathlib import Path

from openhac.core.base import OpenHaCError

_V_EQ = re.compile(r"v\(\s*([^)]+?)\s*\)\s*=\s*([-+0-9.eE]+)", re.IGNORECASE)
_PRINT_PAIR = re.compile(r"^([A-Za-z_][\w().]*)\s*=\s*([-+0-9.eE]+)\s*$")
_I_EQ = re.compile(r"i\(\s*([^)]+?)\s*\)\s*=\s*([-+0-9.eE]+)", re.IGNORECASE)


def parse_ngspice_log(text: str) -> dict:
    """Deprecated (SPS-060): substring log summary — prefer typed parsers."""
    warnings.warn(
        "parse_ngspice_log is deprecated (SPS-060); use parse_ngspice_op_voltages / "
        "parse_wrdata_file / tran_stats instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    s = text or ""
    low = s.lower()
    return {
        "log_bytes": int(len(s.encode("utf-8", errors="replace"))),
        "error_line_count": int(sum(1 for ln in low.splitlines() if "error" in ln)),
        "warning_line_count": int(sum(1 for ln in low.splitlines() if "warn" in ln)),
    }


def parse_ngspice_op_currents(text: str) -> dict[str, float]:
    """SPS-061: extract branch currents ``i(xxx) =`` from OP printout."""
    out: dict[str, float] = {}
    for m in _I_EQ.finditer(text or ""):
        try:
            out[m.group(1).strip().lower()] = float(m.group(2))
        except ValueError:
            continue
    return out


def parse_wrdata_file(path: str | Path) -> dict[str, list[float]]:
    """SPS-055: parse ngspice ``wrdata`` ASCII (column 0 = x, then y columns)."""
    p = Path(path)
    text = p.read_text(encoding="utf-8", errors="replace")
    cols: dict[str, list[float]] = {"x": [], "y0": []}
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln or ln.startswith("*") or ln.startswith("#"):
            continue
        parts = ln.split()
        if len(parts) < 2:
            continue
        try:
            cols["x"].append(float(parts[0]))
            cols["y0"].append(float(parts[1]))
            for i, tok in enumerate(parts[2:], start=1):
                cols.setdefault(f"y{i}", []).append(float(tok))
        except ValueError:
            continue
    return cols


def tran_stats(series: list[float]) -> dict[str, float]:
    """SPS-055: max/min/mean/ripple for a transient series."""
    if not series:
        return {"max": 0.0, "min": 0.0, "mean": 0.0, "ripple_pp": 0.0}
    mx = max(series)
    mn = min(series)
    mean = sum(series) / len(series)
    return {"max": mx, "min": mn, "mean": mean, "ripple_pp": mx - mn}


def ac_gain_phase_at(
    freq_hz: float,
    freqs: list[float],
    mags_db: list[float],
    phases_deg: list[float] | None = None,
) -> dict[str, float]:
    """SPS-055: interpolate gain/phase at *freq_hz*."""
    if not freqs or not mags_db:
        return {"freq_hz": freq_hz, "gain_db": float("nan"), "phase_deg": float("nan")}
    # Nearest-neighbor for simplicity / stability.
    idx = min(range(len(freqs)), key=lambda i: abs(freqs[i] - freq_hz))
    out = {"freq_hz": float(freqs[idx]), "gain_db": float(mags_db[idx])}
    if phases_deg and idx < len(phases_deg):
        out["phase_deg"] = float(phases_deg[idx])
    else:
        out["phase_deg"] = float("nan")
    return out


def phase_margin_deg(freqs: list[float], mags_db: list[float], phases_deg: list[float]) -> float:
    """Estimate phase margin: phase at unity-gain (0 dB) crossing + 180°."""
    if len(freqs) < 2:
        return float("nan")
    for i in range(1, len(mags_db)):
        if mags_db[i - 1] >= 0 >= mags_db[i] or mags_db[i - 1] <= 0 <= mags_db[i]:
            ph = phases_deg[i] if i < len(phases_deg) else float("nan")
            return float(ph + 180.0)
    return float("nan")


def floating_nodes_in_netlist(cir_text: str, *, ignore_prefixes: tuple[str, ...] = ()) -> list[str]:
    """SPS-058: nodes with no DC path to 0 (undirected adjacency over devices).

    A subcircuit instance joins all its terminals, unless ``*@dc <instance> n1 n2 ...`` lines
    follow it (generated models): then only the nodes listed together are joined. Devices whose
    name starts with one of *ignore_prefixes* (e.g. ``RHIZ_``) are left out, which finds the
    nodes held only by those devices.
    """
    # Tokenize device lines: first token is ref, remaining tokens until value are nodes.
    adj: dict[str, set[str]] = {}
    dc_groups: dict[str, list[list[str]]] = {}
    for ln in (cir_text or "").splitlines():
        if ln.startswith("*@dc "):
            toks = ln.split()[1:]
            if len(toks) >= 2:
                dc_groups.setdefault(toks[0].lower(), []).append([t.lower() for t in toks[1:]])
    ignore = tuple(x.lower() for x in ignore_prefixes)
    # Device lines only: ``[ \t]`` (not ``\s``) so a control word such as ``run`` cannot
    # swallow the next line, and the .control ... .endc script is not netlist at all.
    device_re = re.compile(r"^([RCLVIDEFGHTWXYQJM]\S*)[ \t]+(.+)$", re.IGNORECASE)
    netlist = re.sub(r"(?ims)^\s*\.control\b.*?^\s*\.endc\b", "", cir_text or "")
    # Subcircuit bodies are internal to their instances, not top-level devices.
    netlist = re.sub(r"(?ims)^\s*\.subckt\b.*?^\s*\.ends\b[^\n]*", "", netlist)
    for m in filter(None, (device_re.match(ln) for ln in netlist.splitlines())):
        rest = m.group(2).strip()
        if rest.startswith("*"):
            continue
        ref = m.group(1).lower()
        if ignore and ref.startswith(ignore):
            continue
        if ref in dc_groups:
            for group in dc_groups[ref]:
                for a in group:
                    adj.setdefault(a, set()).update(x for x in group if x != a)
            # Terminals outside every group still exist as nodes.
            for t in rest.split()[:-1]:
                adj.setdefault(t.lower() if t != "0" else "0", set())
            continue
        toks = rest.split()
        # Drop trailing model/value tokens that are clearly not nodes (contain units / leading digit only value)
        nodes = []
        for t in toks:
            tl = t.lower()
            if tl.startswith(".") or tl in (".model",):
                break
            # Heuristic: values look like 10k, 1u, 3.3 — skip after ≥2 nodes collected for R/C/L
            if re.fullmatch(r"[-+]?\d+(\.\d+)?([a-zµμ]+)?", tl) and len(nodes) >= 2:
                break
            if re.fullmatch(r"[a-z_][a-z0-9_]*|0", tl) or t == "0":
                nodes.append("0" if t == "0" else t.lower())
            elif len(nodes) < 8:
                nodes.append(t.lower())
        for i, a in enumerate(nodes):
            adj.setdefault(a, set())
            for b in nodes:
                if a != b:
                    adj[a].add(b)
    if "0" not in adj and not adj:
        return []
    # BFS from 0
    seen = {"0"}
    stack = ["0"]
    while stack:
        cur = stack.pop()
        for nxt in adj.get(cur, ()):
            if nxt not in seen:
                seen.add(nxt)
                stack.append(nxt)
    floating = sorted(n for n in adj if n not in seen and n != "0")
    return floating


_NO_CONVERGENCE = (
    "source stepping failed",
    "simulation(s) aborted",
    "iteration limit reached",
    "no convergence",
)


def op_did_not_converge(log_text: str) -> str | None:
    """The ngspice message saying the operating point did not converge, or None.

    ngspice can print node voltages after every convergence aid failed; those values are not a
    solution. ``gmin stepping failed`` alone is not a failure (source stepping may still succeed).
    """
    low = (log_text or "").lower()
    for msg in _NO_CONVERGENCE:
        if msg in low:
            return msg
    return None


def parse_ngspice_op_voltages(text: str) -> dict[str, float]:
    """Extract node voltages from ngspice batch log / print output (SPS-032).

    Keys are lowercased node tokens without ``v()``.
    """
    out: dict[str, float] = {}
    s = text or ""
    for m in _V_EQ.finditer(s):
        node = m.group(1).strip().lower()
        if node.startswith("v(") and node.endswith(")"):
            node = node[2:-1]
        try:
            out[node] = float(m.group(2))
        except ValueError:
            continue
    for ln in s.splitlines():
        m = _PRINT_PAIR.match(ln.strip())
        if not m:
            continue
        node = m.group(1).strip().lower()
        if node.startswith("v(") and node.endswith(")"):
            node = node[2:-1]
        try:
            out[node] = float(m.group(2))
        except ValueError:
            continue
    return out


def run_ngspice_headless(
    cir_path: str | Path,
    *,
    log_path: str | Path | None = None,
    timeout_s: float = 30.0,
) -> str:
    """Run ngspice in batch mode for a `.cir` file.

    Returns the path to the log file written.
    """
    exe = shutil.which("ngspice")
    if not exe:
        raise OpenHaCError("ngspice not found on PATH (install ngspice or disable run_ngspice).")
    cir = Path(cir_path)
    if not cir.is_file():
        raise OpenHaCError(f"SPICE netlist not found: {str(cir)!r}")
    if log_path is None:
        log_path = cir.with_suffix(cir.suffix + ".ngspice.log")
    logp = Path(log_path)

    try:
        cp = subprocess.run(
            [exe, "-b", "-o", str(logp), str(cir)],
            capture_output=True,
            text=True,
            timeout=float(timeout_s),
        )
    except subprocess.TimeoutExpired as e:
        raise OpenHaCError(f"ngspice timed out after {timeout_s}s for {str(cir)!r}") from e

    if cp.returncode != 0:
        extra = ""
        if cp.stderr and cp.stderr.strip():
            extra = "\n" + cp.stderr.strip()
        if logp.is_file():
            try:
                tail = logp.read_text(encoding="utf-8", errors="replace")[-2000:]
            except OSError:
                tail = ""
            if tail.strip():
                extra += "\n--- ngspice log ---\n" + tail.strip()
        raise OpenHaCError(f"ngspice failed (exit={cp.returncode}) for {str(cir)!r}{extra}")

    # Some ngspice builds write status to stdout/stderr even on success; the log is the primary artifact.
    return str(logp)

