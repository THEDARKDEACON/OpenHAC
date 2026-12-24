#!/usr/bin/env python3
"""Seeded-defect matrix (L4-MEA-005): inject known faults into boards that pass, count what the compile stops.

For every benchmark board whose fabrication compile passes, each operator in
``openhac.compiler.fault_inject.OPERATORS`` is applied once:

* design operators change the board description and re-run the whole fabrication compile;
* board operators change the delivered ``.kicad_pcb`` (or the design it is judged against) and run
  the compile's delivered-board gates on it.

A fault is **caught** when the compile refuses the board with an OpenHaC error, **missed** when the
board would have been released, **crashed** when the compile died of something else (a stop, but
not a diagnosis), **incidental** when a design fault only made placement or routing fail (a stop,
but the error points at the layout, not the defect), and **n/a** when the board has nothing for the
operator to act on. The rate counts only **caught**.

    python3 scripts/fault_injection.py -o /tmp/faults
    python3 scripts/fault_injection.py -o /tmp/faults --only rs485_node --ops copper_short,remove_decoupling
    python3 scripts/fault_injection.py -o /tmp/faults --reuse /tmp/bench   # passing compiles from a benchmark run

Writes ``<out>/fault-matrix.json`` and ``<out>/fault-matrix.md``. ``--min-rate`` exits 1 when the
detection rate (caught / applicable) is below it. Needs KiCad's ``pcbnew`` (system python3) and
FreeRouting, as the benchmark does.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO))

from openhac.compiler.fault_inject import OPERATORS, RESULT_FILE  # noqa: E402

_MARK = {"caught": "caught", "missed": "**MISSED**", "crashed": "crashed", "incidental": "incidental", "n/a": "n/a"}


def _env() -> dict:
    return {**os.environ, "PYTHONPATH": str(_REPO), "OPENHAC_NO_NETWORK": os.environ.get("OPENHAC_NO_NETWORK", "1"),
            "OPENHAC_NO_DOTENV": "1", "OPENHAC_FREEROUTING_GUI": "0"}


def _run(cmd: list[str], log: Path, timeout: int) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(cmd, cwd=str(_REPO), env=_env(), capture_output=True, text=True, timeout=timeout)
        log.write_text((r.stdout or "") + (r.stderr or ""))
        return r.returncode
    except subprocess.TimeoutExpired:
        log.write_text("timeout")
        return 124


def _baseline(board: dict, out: Path, reuse: Path | None, timeout: int) -> Path | None:
    """Directory of a passing fabrication compile of *board*, or None."""
    name = board["name"]
    if reuse is not None:
        d = reuse / name
        bench = reuse / "benchmark.json"
        ok = False
        if bench.is_file():
            ok = any(r["name"] == name and r.get("compile_ok") and r.get("goal") == "fabrication"
                     for r in json.loads(bench.read_text())["results"])
        if ok and (d / f"{name}.kicad_pcb").is_file():
            return d
    d = out / name / "baseline"
    cmd = [sys.executable, "-m", "openhac", "compile", str(_REPO / board["script"]), "--name", name,
           "--compile-goal", "fabrication", "-o", str(d), "--no-freerouting-gui", *board.get("args", [])]
    return d if _run(cmd, d / "compile.log", timeout) == 0 else None


def _one(board: dict, op: str, base: Path, out: Path, timeout: int) -> dict:
    o = OPERATORS[op]
    d = out / board["name"] / op
    cmd = [sys.executable, "-m", "openhac.compiler.fault_inject", o.tier, "--script", str(_REPO / board["script"]),
           "--name", board["name"], "--op", op, "-o", str(d)]
    if o.tier == "board":
        cmd += ["--from", str(base)]
    elif board.get("args"):
        cmd += ["--", *board["args"]]
    t0 = time.perf_counter()
    rc = _run(cmd, d / "run.log", timeout)
    res_file = d / RESULT_FILE
    if res_file.is_file():
        rec = json.loads(res_file.read_text())
    else:
        tail = (d / "run.log").read_text()[-600:] if (d / "run.log").is_file() else ""
        rec = {"op": op, "board": board["name"], "status": "harness_error", "error": f"exit {rc}: {tail}"}
    rec["seconds"] = round(time.perf_counter() - t0, 1)
    return rec


def summarise(results: list[dict]) -> dict:
    applicable = [r for r in results if r.get("status") in ("caught", "incidental", "missed", "crashed")]
    caught = [r for r in applicable if r["status"] == "caught"]
    by_fault: dict[str, dict] = {}
    for r in applicable:
        f = by_fault.setdefault(OPERATORS[r["op"]].fault, {"applicable": 0, "caught": 0})
        f["applicable"] += 1
        f["caught"] += r["status"] == "caught"
    return {"applicable": len(applicable), "caught": len(caught),
            "missed": sum(r["status"] == "missed" for r in applicable),
            "crashed": sum(r["status"] == "crashed" for r in applicable),
            "incidental": sum(r["status"] == "incidental" for r in applicable),
            "rate": round(len(caught) / len(applicable), 3) if applicable else None, "by_fault": by_fault}


def markdown(results: list[dict], boards: list[str], ops: list[str], summary: dict) -> str:
    cell = {(r["board"], r["op"]): r for r in results}
    lines = ["| operator | tier | fault | " + " | ".join(boards) + " |", "|" + "---|" * (3 + len(boards))]
    for op in ops:
        o = OPERATORS[op]
        row = [_MARK.get(cell.get((b, op), {}).get("status", ""), cell.get((b, op), {}).get("status", "")) for b in boards]
        lines.append(f"| {op} | {o.tier} | {o.fault} | " + " | ".join(row) + " |")
    lines += ["", f"Detection rate: {summary['caught']}/{summary['applicable']} = "
              f"{summary['rate'] if summary['rate'] is not None else 'n/a'} "
              f"(missed {summary['missed']}, crashed {summary['crashed']}, "
              f"stopped by layout or routing only {summary.get('incidental', 0)})", "",
              "| fault | caught / applicable |", "|---|---|"]
    for f, v in sorted(summary["by_fault"].items()):
        lines.append(f"| {f} | {v['caught']}/{v['applicable']} |")
    lines += ["", "Not caught:", ""]
    for r in results:
        if r.get("status") in ("missed", "crashed", "incidental", "harness_error"):
            why = (r.get("catcher") or {}).get("message", "") or r.get("error", "")
            lines.append(f"- {r['board']} / {r['op']}: {r.get('status')} - {r.get('mutation', '')}"
                         + (f" ({why[:200]})" if why else ""))
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--boards", default=str(_REPO / "benchmarks" / "boards.json"))
    ap.add_argument("--only", default="", help="comma-separated board names")
    ap.add_argument("--ops", default="", help="comma-separated operators (default: all)")
    ap.add_argument("--reuse", help="benchmark output directory whose passing fabrication compiles to start from")
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--min-rate", type=float, default=None)
    args = ap.parse_args(argv)

    boards = [b for b in json.loads(Path(args.boards).read_text())["boards"]
              if not b.get("expect_refusal") and b.get("goal", "fabrication") == "fabrication" and not b.get("network")]
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    if only:
        boards = [b for b in boards if b["name"] in only]
    ops = [s.strip() for s in args.ops.split(",") if s.strip()] or list(OPERATORS)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    reuse = Path(args.reuse) if args.reuse else None

    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        bases = dict(zip([b["name"] for b in boards],
                         pool.map(lambda b: _baseline(b, out, reuse, args.timeout), boards)))
    skipped = [n for n, d in bases.items() if d is None]
    if skipped:
        print(f"not a passing fabrication compile, skipped: {', '.join(skipped)}")
    live = [b for b in boards if bases[b["name"]] is not None]
    jobs = [(b, op) for b in live for op in ops]
    with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
        results = list(pool.map(lambda j: _one(j[0], j[1], bases[j[0]["name"]], out, args.timeout), jobs))
    for r in results:
        print(f"{r['board']:24} {r['op']:26} {r.get('status')}", flush=True)
    summary = summarise(results)
    names = [b["name"] for b in live]
    (out / "fault-matrix.json").write_text(json.dumps({"summary": summary, "skipped_boards": skipped,
                                                        "results": results}, indent=2, default=str) + "\n")
    md = markdown(results, names, ops, summary)
    (out / "fault-matrix.md").write_text(md)
    print(md)
    if args.min_rate is not None and (summary["rate"] or 0.0) < args.min_rate:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
