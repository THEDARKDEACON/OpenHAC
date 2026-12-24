#!/usr/bin/env python3
"""Hands-off board benchmark: compile every reference board with no human input and score it.

For each board in ``benchmarks/boards.json`` this runs ``openhac compile`` (placement and,
when FreeRouting is available, routing) and records:

* completion: compile exit code, netlist parts placed on the PCB
* copper:     KiCad DRC errors, unconnected items, tracks, vias, track length, board area
* schematic:  KiCad ERC errors and readability defects (openhac.schematic.quality)
* time

Boards are compiled for ``fabrication``, the goal that has to be right. A board marked
``"expect_refusal": ["ENV-..."]`` is beyond the supported range: fabrication must refuse it for
exactly those limits, and it is then compiled for ``handoff`` so its routing is still measured.

Results go to ``<out>/benchmark.json`` and ``<out>/benchmark.md``. With ``--baseline`` the run
fails when any board regresses against the recorded baseline (``--update-baseline`` rewrites
it). Run with an interpreter that has KiCad's ``pcbnew`` bindings (often system python3).

    python3 scripts/benchmark.py -o /tmp/bench
    python3 scripts/benchmark.py -o /tmp/bench --baseline benchmarks/baseline.json --check
    python3 scripts/benchmark.py -o /tmp/bench --only rs485_node --update-baseline benchmarks/baseline.json

Boards marked ``"network": true`` fetch footprints while compiling; they are skipped unless
``--network`` (or ``--only``) selects them. Everything else runs with ``OPENHAC_NO_NETWORK=1``.
Routing is seeded, but a time limit can still cut it short, so copper metrics can vary with load;
the compiler keeps the best of ``OPENHAC_ROUTE_ATTEMPTS`` routes.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO))

from openhac.compiler.board_metrics import pcb_drc_metrics, pcb_file_metrics, sch_erc_metrics  # noqa: E402
from openhac.schematic.quality import assess_schematic  # noqa: E402

# Lower is better for these; higher is better for "placed" and "compile_ok".
_LOWER_BETTER = ("drc_errors", "unconnected", "erc_errors", "sch_defects")

# Result states (L4 spec 1.3). A metric from a phase that crashed, was skipped or timed out
# is ``not_run``: never 0 errors and never a pass.
STATES = ("not_run", "fail", "incomplete", "pass")  # worst .. best
_STATE_KEYS = ("routing_state", "erc_state", "schematic_state", "spice_state", "constraints_state", "pi_state",
               "si_state")

# Which compile phase produces each group of metrics.
_NEEDS = {
    "routing": ("phase_layout", "phase_autoroute", "phase_kicad_pcb_drc"),
    "erc": ("phase_schematic",),
    "schematic": ("phase_schematic",),
    "constraints": ("phase_verify_constraints",),
}


def _phases_done(out: Path, name: str) -> set[str]:
    """Phases the compile finished, from its manifest. No manifest: the compile died early."""
    manifest = out / f"{name}.openhac-manifest.json"
    if not manifest.is_file():
        return set()
    try:
        return set((json.loads(manifest.read_text()).get("compile_pipeline_phase_ms") or {}))
    except (OSError, ValueError):
        return set()


def _not_run(res: dict, group: str, keys: tuple[str, ...], done: set[str]) -> bool:
    """Mark *group* not_run (clearing its numbers) unless its producing phases completed."""
    missing = [p for p in _NEEDS[group] if p not in done]
    if not missing:
        return False
    for k in keys:
        res[k] = None
    res[f"{group}_state"] = "not_run"
    res[f"{group}_reason"] = f"phase did not complete: {', '.join(missing)}"
    return True


def _envelope(out: Path, name: str) -> dict:
    path = out / f"{name}.openhac-envelope.json"
    return json.loads(path.read_text()) if path.is_file() else {}


def _refusal(expected: list[str], rc: int, env: dict) -> dict:
    """Was this out-of-range board refused, and for the limits it really breaks?"""
    broken = sorted(r["rule"] for r in env.get("limits", []) if not r["ok"] and not r["waived"])
    ok = rc != 0 and env.get("state") == "out_of_envelope" and broken == sorted(expected)
    res: dict = {"refusal_ok": ok, "refused_for": broken}
    if not ok:
        res["refusal_reason"] = (f"fabrication exit code {rc}, scope state {env.get('state', 'not_run')}, "
                                 f"broke {broken}, expected {sorted(expected)}")
    return res


def _compile_cmd(board: dict, goal: str, out: Path) -> list[str]:
    cmd = [sys.executable, "-m", "openhac", "compile", str(_REPO / board["script"]), "--name", board["name"],
           "--compile-goal", goal, "-o", str(out), "--no-freerouting-gui", *board.get("args", [])]
    if not board.get("schematic", True):
        cmd.append("--no-schematic")
    return cmd


def _run_board(board: dict, out_root: Path, *, timeout: int) -> dict:
    name = board["name"]
    out = out_root / name
    out.mkdir(parents=True, exist_ok=True)
    expected = board.get("expect_refusal")
    goal = "handoff" if expected else board.get("goal", "fabrication")
    cmd = _compile_cmd(board, goal, out)
    offline = "0" if board.get("network") else os.environ.get("OPENHAC_NO_NETWORK", "1")
    # Hermetic and headless: ignore the developer's .env (it force-overrides FreeRouting
    # settings, including the GUI) and never open a FreeRouting window.
    env = {**os.environ, "PYTHONPATH": str(_REPO), "OPENHAC_NO_NETWORK": offline,
           "OPENHAC_NO_DOTENV": "1", "OPENHAC_FREEROUTING_GUI": "0"}
    refusal: dict = {}
    if expected:
        rout = out / "refusal"
        rout.mkdir(exist_ok=True)
        (rout / f"{name}.openhac-envelope.json").unlink(missing_ok=True)
        try:
            r = subprocess.run(_compile_cmd(board, "fabrication", rout), cwd=str(_REPO), env=env, capture_output=True,
                               text=True, timeout=timeout)
            rc, log = r.returncode, (r.stdout or "") + (r.stderr or "")
        except subprocess.TimeoutExpired:
            rc, log = 124, "timeout"
        (rout / "compile.log").write_text(log)
        refusal = _refusal(expected, rc, _envelope(rout, name))
    t0 = time.perf_counter()
    try:
        r = subprocess.run(cmd, cwd=str(_REPO), env=env, capture_output=True, text=True, timeout=timeout)
        rc, log = r.returncode, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        rc, log = 124, "timeout"
    res: dict = {"name": name, "class": board.get("class", "?"), "goal": goal, **refusal,
                 "compile_ok": rc == 0, "exit_code": rc, "seconds": round(time.perf_counter() - t0, 1)}
    (out / "compile.log").write_text(log)
    if rc != 0:
        tail = [ln for ln in log.splitlines() if ln.strip() and "Debug: Adding" not in ln][-3:]
        res["error"] = " | ".join(tail)[:400]

    res["envelope_state"] = _envelope(out, name).get("state", "not_run")
    manifest = out / f"{name}.openhac-manifest.json"
    if manifest.is_file():
        parity = (json.loads(manifest.read_text()).get("fab_audit") or {}).get("pcb_parity") or {}
        res["parts"] = parity.get("expected")
        res["placed"] = parity.get("placed")
        res["autoroute_path"] = json.loads(manifest.read_text()).get("autoroute_path")
    done = _phases_done(out, name)
    pcb = out / f"{name}.kicad_pcb"
    if pcb.is_file():
        res.update(pcb_file_metrics(pcb))
        res.update(pcb_drc_metrics(pcb))
    if not _not_run(res, "routing", ("unconnected", "drc_errors", "vias"), done):
        if not res.get("drc_ran"):
            res.update(routing_state="not_run", routing_reason="kicad-cli DRC did not run",
                       unconnected=None, drc_errors=None)
        else:
            res["routing_state"] = ("fail" if res.get("drc_errors") else
                                    "incomplete" if res.get("unconnected") else "pass")
    sch = out / f"{name}.kicad_sch"
    if sch.is_file():
        res.update(sch_erc_metrics(sch))
        q = assess_schematic(sch)  # follows hierarchical child sheets itself
        res["sch_defects"] = q.defects
        res["sch_sheets"] = 1 + len(list(out.glob(f"{name}.*.kicad_sch")))
        res["sch_quality"] = q.as_dict()
    if board.get("schematic", True):
        if not _not_run(res, "erc", ("erc_errors",), done):
            res["erc_state"] = ("not_run" if not res.get("erc_ran") else
                                "fail" if res.get("erc_errors") else "pass")
        if not _not_run(res, "schematic", ("sch_defects",), done):
            res["schematic_state"] = "fail" if res.get("sch_defects") else "pass"
    checks = out / f"{name}.openhac-constraint-check.json"
    if not _not_run(res, "constraints", (), done):
        states = [c.get("state") for c in (json.loads(checks.read_text()).get("checks") or [])] if checks.is_file() else []
        res["constraints_state"] = (STATES[min(STATES.index(s) for s in states)] if states else "pass")
    run_rec = out / f"{name}.openhac-routing-run.json"
    if run_rec.is_file():
        rr = json.loads(run_rec.read_text())
        res["routing_reproducible"] = rr.get("reproducible")
        if rr.get("not_reproducible_because"):
            res["routing_reproducible_reason"] = "; ".join(rr["not_reproducible_because"])
    res.update(_run_spice(board, out / "spice", env, timeout=timeout))
    if pcb.is_file():
        res.update(_run_fab(pcb, out / "fab", res))
        res.update(_run_power(board, pcb, out / "power", env, timeout=timeout))
        res.update(_run_si(board, pcb, out / "si", env, timeout=timeout))
    return res


def _run_si(board: dict, pcb: Path, out: Path, env: dict, *, timeout: int) -> dict:
    """Signal integrity and interference pre-compliance on the routed copper."""
    cmd = [sys.executable, "-m", "openhac", "si-check", str(_REPO / board["script"]), "--name", board["name"],
           "--pcb", str(pcb), "-o", str(out), *board.get("args", [])]
    out.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(cmd, cwd=str(_REPO), env=env, capture_output=True, text=True, timeout=timeout)
        log = (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        log = "timeout"
    (out / "si-check.log").write_text(log)
    rep_path = out / f"{board['name']}.openhac-signal-integrity.json"
    if not rep_path.is_file():
        return {"si_state": "not_run", "si_reason": "no report written" if log != "timeout" else "timeout"}
    rep = json.loads(rep_path.read_text())
    res: dict = {"si_state": rep.get("state", "not_run")}
    res["si_pairs"] = {p["name"]: {k: p.get(k) for k in ("zdiff_avg_ohm", "coupled_pct", "skew_mm", "state")}
                       for p in rep.get("pairs", [])}
    res["si_crosstalk_fail"] = sum(1 for x in rep.get("crosstalk", []) if x["state"] == "fail")
    res["si_return_fail"] = sum(1 for x in rep.get("return_path", {}).values() if x["state"] == "fail")
    reasons = [f"{p['name']}: {n}" for p in rep.get("pairs", []) if p["state"] != "pass" for n in p["notes"]]
    reasons += [f"{x['aggressor']}->{x['victim']} {max(x['next_mv'], x['fext_mv'])} mV > {x['budget_mv']} mV"
                for x in rep.get("crosstalk", []) if x["state"] == "fail"]
    reasons += [f"{n}: {'; '.join(x['notes'])}" for n, x in rep.get("return_path", {}).items() if x["state"] == "fail"]
    if reasons:
        res["si_reason"] = "; ".join(reasons[:12])
    res["si_warnings"] = rep.get("warnings", [])
    return res


def _run_power(board: dict, pcb: Path, out: Path, env: dict, *, timeout: int) -> dict:
    """DC voltage drop on the routed power nets (L4-ANA-008)."""
    cmd = [sys.executable, "-m", "openhac", "power-check", str(_REPO / board["script"]), "--name", board["name"],
           "--pcb", str(pcb), "-o", str(out), *board.get("args", [])]
    out.mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(cmd, cwd=str(_REPO), env=env, capture_output=True, text=True, timeout=timeout)
        log = (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        log = "timeout"
    (out / "power-check.log").write_text(log)
    rep_path = out / f"{board['name']}.openhac-power-integrity.json"
    if not rep_path.is_file():
        return {"pi_state": "not_run", "pi_reason": "no report written" if log != "timeout" else "timeout"}
    rep = json.loads(rep_path.read_text())
    res: dict = {"pi_state": rep.get("state", "not_run")}
    res["pi_drop_mv"] = {n: r.get("worst_drop_mv", r.get("worst_rise_mv")) for n, r in rep.get("nets", {}).items()}
    th = rep.get("thermal") or {}
    if th:
        res["thermal_hottest_c"] = (th.get("hottest") or {}).get("temp_c")
        res["thermal_total_w"] = th.get("total_w")
    notes = [f"{n}: {x}" for n, r in rep.get("nets", {}).items() for x in r.get("notes", [])]
    bad = [f"{p['ref']} {p['check']} {p['at_pins_v']} V < {p['min_v']} V" for p in rep.get("parts", []) if not p.get("ok")]
    if bad or notes:
        res["pi_reason"] = "; ".join(bad + notes)
    return res


def _run_fab(pcb: Path, out: Path, res: dict) -> dict:
    """Can this board be ordered? Fab files, each fab profile, each assembler profile."""
    from openhac.compiler.fab_verify import verify_board_outputs

    report = verify_board_outputs(pcb, out, unconnected=res.get("unconnected"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "fab-verify.json").write_text(json.dumps(report, indent=2, default=str))

    def names(group: dict, status: str) -> list[str]:
        return sorted(k for k, v in group.items() if v["status"] == status)

    fab, asm = report["fab"], report["assembly"]
    return {
        "fab_files_ok": report["files"]["status"] == "ok",
        "fab_ok": names(fab, "ok"),
        "fab_fail": names(fab, "fail"),
        "asm_ok": names(asm, "ok"),
        "asm_fail": names(asm, "fail"),
        "fab_issues": {k: v["issues"] for k, v in {**fab, **{f"asm:{a}": b for a, b in asm.items()}}.items()
                       if v["status"] == "fail"},
        "fab_summary": f"{len(names(fab, 'ok'))}/{len(fab) - len(names(fab, 'n/a'))}",
        "asm_summary": f"{len(names(asm, 'ok'))}/{len(asm)}",
    }


def _run_spice(board: dict, out: Path, env: dict, *, timeout: int) -> dict:
    """Handoff SPICE operating point: does the deck build and solve, and what does it leave out."""
    cmd = [sys.executable, "-m", "openhac", "simulate", str(_REPO / board["script"]), "--name", board["name"],
           "-o", str(out), "--spice-preset", "op", "--run-ngspice", *board.get("args", [])]
    try:
        r = subprocess.run(cmd, cwd=str(_REPO), env=env, capture_output=True, text=True, timeout=timeout)
        ok, log = r.returncode == 0, (r.stdout or "") + (r.stderr or "")
    except subprocess.TimeoutExpired:
        ok, log = False, "timeout"
    out.mkdir(parents=True, exist_ok=True)
    (out / "simulate.log").write_text(log)
    res: dict = {}
    cir = out / f"{board['name']}.cir"
    if not cir.is_file():
        # No deck: the simulate step itself died (or timed out). Nothing was measured.
        res.update(spice_state="not_run", spice_reason="no SPICE deck written" if log != "timeout" else "timeout")
    if cir.is_file():
        text = cir.read_text(errors="replace")
        skipped = [ln for ln in text.splitlines() if ln.startswith("* skipped ")]
        res["spice_skipped_parts"] = len(skipped)
        res["spice_unmodelled_parts"] = sum(1 for ln in skipped if "no SPICE model" in ln)
        from openhac.compiler.ngspice_runner import floating_nodes_in_netlist

        floating = floating_nodes_in_netlist(text)
        res["spice_floating_nodes"] = len(floating)
        # Nodes held only by the 1 Gohm ties of high-impedance pins (MCU I/O, an unplugged USB
        # line): the deck solves, but their operating-point voltage means nothing. No-connect
        # pins are excluded. Reported, not failed: the real circuit is high-impedance there too.
        from openhac.compiler.spice_generated import HIZ_PREFIX

        hiz = set(floating_nodes_in_netlist(text, ignore_prefixes=(HIZ_PREFIX,))) - set(floating)
        res["spice_hiz_nodes"] = len([n for n in hiz if not n.startswith("nc_")])
        res["spice_generated_models"] = len({ln.split()[1] for ln in text.splitlines()
                                             if ln.startswith(".subckt OH_")})
        res["spice_datasheet_range_warnings"] = sum(1 for ln in text.splitlines()
                                                    if ln.startswith("* datasheet-range "))
        # A pass means the circuit was actually modelled (L4-ANA-001): a deck that solves with
        # floating nodes or unmodelled parts is incomplete, not ok.
        if not ok:
            res.update(spice_state="fail", spice_reason="ngspice did not solve the deck")
        elif res["spice_datasheet_range_warnings"]:
            # A declared rail outside a part's datasheet supply range is a design error.
            res.update(spice_state="fail",
                       spice_reason=f"{res['spice_datasheet_range_warnings']} supply rail(s) outside the datasheet range")
        elif res["spice_floating_nodes"] or res["spice_unmodelled_parts"]:
            res.update(spice_state="incomplete",
                       spice_reason=f"{res['spice_floating_nodes']} floating node(s), "
                                    f"{res['spice_unmodelled_parts']} unmodelled part(s)")
        else:
            res["spice_state"] = "pass"
            if res["spice_hiz_nodes"]:
                res["spice_reason"] = f"{res['spice_hiz_nodes']} high-impedance node(s) with no meaningful OP voltage"
    return res


def _regressions(cur: dict, base: dict) -> list[str]:
    out = []
    if base.get("compile_ok") and not cur.get("compile_ok"):
        out.append("compile no longer succeeds")
    if base.get("refusal_ok") and not cur.get("refusal_ok"):
        out.append(f"no longer refused correctly for fabrication: {cur.get('refusal_reason', 'not checked')}")
    if base.get("goal") == "fabrication" and cur.get("goal") != "fabrication":
        out.append("no longer compiled for fabrication")
    for key in _STATE_KEYS:
        if key in base and STATES.index(cur.get(key) or "not_run") < STATES.index(base[key]):
            out.append(f"{key} {cur.get(key) or 'not_run'} < {base[key]}")
    if base.get("fab_files_ok") and not cur.get("fab_files_ok"):
        out.append("fab files (Gerbers / drill / job file) no longer complete")
    for key, what in (("fab_ok", "fab"), ("asm_ok", "assembler")):
        lost = sorted(set(base.get(key) or []) - set(cur.get(key) or []))
        if lost:
            out.append(f"no longer orderable at {what} {', '.join(lost)}")
    if (cur.get("placed") or 0) < (base.get("placed") or 0):
        out.append(f"placed {cur.get('placed')} < {base.get('placed')}")
    for k in _LOWER_BETTER:
        if k in base and (cur.get(k) is None or cur[k] > base[k]):
            out.append(f"{k} {cur.get(k)} > {base[k]}")
    return out


def _markdown(results: list[dict]) -> str:
    cols = ["name", "class", "goal", "refusal_ok", "compile_ok", "placed", "parts", "routing_state", "unconnected", "drc_errors", "vias",
            "board_area_mm2", "erc_state", "sch_defects", "constraints_state", "spice_state", "pi_state", "si_state",
            "fab_summary", "asm_summary", "seconds"]
    lines = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for r in results:
        lines.append("| " + " | ".join(str(r.get(c, "")) for c in cols) + " |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--boards", default=str(_REPO / "benchmarks" / "boards.json"))
    ap.add_argument("--only", default="", help="comma-separated board names")
    ap.add_argument("--baseline", help="baseline JSON to compare against")
    ap.add_argument("--check", action="store_true", help="exit 1 on any regression vs --baseline")
    ap.add_argument("--update-baseline", metavar="PATH", help="write these results as the new baseline")
    ap.add_argument("--timeout", type=int, default=1800)
    ap.add_argument("--network", action="store_true",
                    help="also run boards marked 'network' (they download footprints at compile time)")
    args = ap.parse_args(argv)

    try:
        import pcbnew  # noqa: F401
    except ImportError:
        print("benchmark: this interpreter has no KiCad pcbnew bindings; use the one KiCad installed.",
              file=sys.stderr)
        return 2

    boards = json.loads(Path(args.boards).read_text())["boards"]
    only = {s.strip() for s in args.only.split(",") if s.strip()}
    if only:
        boards = [b for b in boards if b["name"] in only]
    elif not args.network:
        skipped = [b["name"] for b in boards if b.get("network")]
        boards = [b for b in boards if not b.get("network")]
        if skipped:
            print(f"skipping network boards (pass --network): {', '.join(skipped)}")
    out_root = Path(args.output)
    out_root.mkdir(parents=True, exist_ok=True)
    results = []
    for b in boards:
        print(f"== {b['name']}", flush=True)
        r = _run_board(b, out_root, timeout=args.timeout)
        print(f"   compile_ok={r['compile_ok']} placed={r.get('placed')}/{r.get('parts')} "
              f"unconnected={r.get('unconnected')} drc_errors={r.get('drc_errors')} "
              f"sch_defects={r.get('sch_defects')} ({r['seconds']} s)", flush=True)
        results.append(r)

    (out_root / "benchmark.json").write_text(json.dumps({"results": results}, indent=2))
    (out_root / "benchmark.md").write_text(_markdown(results))
    print(_markdown(results))

    failed = []
    if args.baseline and Path(args.baseline).is_file():
        base = {r["name"]: r for r in json.loads(Path(args.baseline).read_text())["results"]}
        for r in results:
            if r["name"] in base:
                for msg in _regressions(r, base[r["name"]]):
                    failed.append(f"{r['name']}: {msg}")
    if args.update_baseline:
        keep = ("name", "class", "goal", "refusal_ok", "compile_ok", "parts", "placed", "fab_files_ok", "fab_ok", "asm_ok",
                *_STATE_KEYS, *_LOWER_BETTER)
        merged = {}
        if Path(args.update_baseline).is_file():
            merged = {r["name"]: r for r in json.loads(Path(args.update_baseline).read_text())["results"]}
        for r in results:
            merged[r["name"]] = {k: r[k] for k in keep if k in r}
        Path(args.update_baseline).write_text(json.dumps({"results": list(merged.values())}, indent=2) + "\n")
        print(f"baseline written: {args.update_baseline}")
    if failed:
        print("REGRESSIONS:\n  " + "\n  ".join(failed))
        return 1 if args.check else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
