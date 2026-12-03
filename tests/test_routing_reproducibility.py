"""Routing reproducibility and the hands-off benchmark's bookkeeping (no KiCad needed)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from openhac.compiler import compile_pipeline as cp
from openhac.compiler.autoroute_cli import pad_dsn_clearances, router_clearance_margin_mm
from openhac.compiler.board_metrics import pcb_file_metrics
from openhac.compiler.pcb_placement import _refdes_sort_key

_REPO = Path(__file__).resolve().parents[1]


def _load_benchmark():
    spec = importlib.util.spec_from_file_location("openhac_benchmark", _REPO / "scripts" / "benchmark.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


# --- DSN clearance margin --------------------------------------------------------------


def test_pad_dsn_clearances_adds_margin_in_file_units(tmp_path: Path):
    dsn = tmp_path / "b.dsn"
    dsn.write_text(
        "(pcb b (resolution um 10) (unit um)\n"
        "  (structure (rule (width 250) (clearance 200) (clearance 50 (type smd_smd))))\n"
        "  (network (class kicad_default (rule (clearance 200.5)))))\n"
    )
    assert pad_dsn_clearances(dsn, 0.01) == 2
    text = dsn.read_text()
    assert "(clearance 210)" in text and "(clearance 210.5)" in text
    assert "(clearance 50 (type smd_smd))" in text  # typed rules untouched


def test_pad_dsn_clearances_mm_units_and_zero_margin(tmp_path: Path):
    dsn = tmp_path / "b.dsn"
    dsn.write_text("(pcb b (unit mm) (structure (rule (clearance 0.2))))")
    assert pad_dsn_clearances(dsn, 0.0) == 0
    assert pad_dsn_clearances(dsn, 0.01) == 1
    assert "(clearance 0.21)" in dsn.read_text()


def test_router_clearance_margin_env(monkeypatch):
    monkeypatch.delenv("OPENHAC_ROUTER_CLEARANCE_MARGIN_MM", raising=False)
    assert router_clearance_margin_mm() == pytest.approx(0.01)
    monkeypatch.setenv("OPENHAC_ROUTER_CLEARANCE_MARGIN_MM", "0.025")
    assert router_clearance_margin_mm() == pytest.approx(0.025)
    monkeypatch.setenv("OPENHAC_ROUTER_CLEARANCE_MARGIN_MM", "junk")
    assert router_clearance_margin_mm() == pytest.approx(0.01)


# --- Best-of-N routing -----------------------------------------------------------------


def _fake_router(pcb: Path, results: list[tuple[int, int, int]], monkeypatch):
    """Each call 'routes' by appending its attempt number; the score comes from *results*."""
    calls: list[str] = []

    def route_once():
        n = len(calls) + 1
        calls.append(pcb.read_text())  # what the router started from
        pcb.write_text(f"routed-{n}")
        return "freerouting"

    def score(path):
        n = int(Path(path).read_text().split("-")[1])
        return results[n - 1]

    monkeypatch.setattr(cp, "_route_score", score)
    return route_once, calls


def test_route_best_of_stops_when_clean(tmp_path: Path, monkeypatch):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("placed")
    monkeypatch.setenv("OPENHAC_ROUTE_ATTEMPTS", "5")
    route_once, calls = _fake_router(pcb, [(0, 0, 9), (0, 0, 1)], monkeypatch)
    assert cp._route_best_of(pcb, route_once) == "freerouting"
    assert len(calls) == 1 and pcb.read_text() == "routed-1"


def test_route_best_of_retries_from_placed_board_and_keeps_best(tmp_path: Path, monkeypatch):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("placed")
    monkeypatch.setenv("OPENHAC_ROUTE_ATTEMPTS", "3")
    route_once, calls = _fake_router(pcb, [(2, 0, 5), (1, 0, 9), (3, 0, 1)], monkeypatch)
    cp._route_best_of(pcb, route_once)
    assert calls == ["placed", "placed", "placed"]  # every attempt starts from the placement
    assert pcb.read_text() == "routed-2"  # fewest unconnected wins
    assert sorted(p.name for p in tmp_path.iterdir()) == ["b.kicad_pcb"]  # temp copies removed


def test_route_best_of_without_drc_keeps_first_result(tmp_path: Path, monkeypatch):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("placed")
    monkeypatch.setattr(cp, "_route_score", lambda _p: None)
    calls = []

    def route_once():
        calls.append(1)
        pcb.write_text("routed")
        return "freerouting"

    cp._route_best_of(pcb, route_once)
    assert len(calls) == 1 and pcb.read_text() == "routed"


def test_route_attempts_env(monkeypatch):
    monkeypatch.delenv("OPENHAC_ROUTE_ATTEMPTS", raising=False)
    assert cp.route_attempts() == 3
    monkeypatch.setenv("OPENHAC_ROUTE_ATTEMPTS", "0")
    assert cp.route_attempts() == 1
    monkeypatch.setenv("OPENHAC_ROUTE_ATTEMPTS", "99")
    assert cp.route_attempts() == 20


# --- Deterministic footprint order -----------------------------------------------------


class _P:
    def __init__(self, ref):
        self.ref = ref


def test_refdes_sort_is_natural():
    refs = ["R10", "C2", "R2", "U1", "C10", "J1", "R1"]
    assert [p.ref for p in sorted(map(_P, refs), key=_refdes_sort_key)] == [
        "C2", "C10", "J1", "R1", "R2", "R10", "U1"
    ]


# --- Board metrics and benchmark bookkeeping -------------------------------------------


def test_pcb_file_metrics_counts_copper_and_outline(tmp_path: Path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text(
        "(kicad_pcb (version 20240108)\n"
        ' (gr_rect (start 0 0) (end 40 25) (layer "Edge.Cuts"))\n'
        ' (footprint "R" (at 5 5)) (footprint "C" (at 9 5))\n'
        ' (segment (start 0 0) (end 3 4) (width 0.25) (layer "F.Cu") (net 1))\n'
        ' (segment (start 3 4) (end 3 10) (width 0.25) (layer "F.Cu") (net 1))\n'
        " (via (at 3 10) (size 0.6) (drill 0.3) (net 1))\n"
        ")\n"
    )
    m = pcb_file_metrics(pcb)
    assert m["footprints"] == 2 and m["vias"] == 1 and m["track_segments"] == 2
    assert m["track_length_mm"] == pytest.approx(11.0)
    assert m["board_area_mm2"] == pytest.approx(1000.0)


def test_benchmark_regressions():
    bench = _load_benchmark()
    base = {"compile_ok": True, "placed": 9, "drc_errors": 0, "unconnected": 0, "erc_errors": 0, "sch_defects": 2}
    same = dict(base)
    assert bench._regressions(same, base) == []
    better = {**base, "sch_defects": 0}
    assert bench._regressions(better, base) == []
    worse = {**base, "compile_ok": False, "placed": 8, "unconnected": 1, "sch_defects": 3}
    msgs = bench._regressions(worse, base)
    assert any("compile" in m for m in msgs) and any("placed" in m for m in msgs)
    assert any("unconnected" in m for m in msgs) and any("sch_defects" in m for m in msgs)
    missing = {k: v for k, v in base.items() if k != "erc_errors"}
    assert any("erc_errors" in m for m in bench._regressions(missing, base))


def test_benchmark_board_list_is_well_formed():
    boards = json.loads((_REPO / "benchmarks" / "boards.json").read_text())["boards"]
    names = [b["name"] for b in boards]
    assert len(names) == len(set(names))
    for b in boards:
        assert (_REPO / b["script"]).is_file(), b
        assert b.get("goal", "handoff") in ("handoff", "fabrication")
    base = json.loads((_REPO / "benchmarks" / "baseline.json").read_text())["results"]
    assert {r["name"] for r in base} <= set(names)


# --- Router time limit -----------------------------------------------------------------


def test_job_timeout_sits_inside_the_kill_timeout(monkeypatch):
    from openhac.compiler.autoroute_cli import freerouting_job_timeout_arg

    monkeypatch.delenv("OPENHAC_FREEROUTING_GUI", raising=False)
    monkeypatch.setenv("OPENHAC_FREEROUTING_TIMEOUT_S", "300")
    assert freerouting_job_timeout_arg() == ["--router.job_timeout=00:04:15"]  # 85% of 300 s
    monkeypatch.setenv("OPENHAC_FREEROUTING_TIMEOUT_S", "3600")
    assert freerouting_job_timeout_arg() == ["--router.job_timeout=00:51:00"]
    monkeypatch.setenv("OPENHAC_FREEROUTING_TIMEOUT_S", "0")  # unlimited: no job limit either
    assert freerouting_job_timeout_arg() == []


def test_no_dotenv_skips_repo_env_files(monkeypatch, tmp_path):
    from openhac.core import dotenv_load

    env = tmp_path / ".env"
    env.write_text("OPENHAC_FREEROUTING_GUI=1\n")
    monkeypatch.setattr(dotenv_load, "_repo_root", lambda: tmp_path)
    monkeypatch.setenv("OPENHAC_FREEROUTING_GUI", "0")
    monkeypatch.setenv("OPENHAC_NO_DOTENV", "1")
    dotenv_load.load_repo_dotenv()
    assert __import__("os").environ["OPENHAC_FREEROUTING_GUI"] == "0"
    monkeypatch.delenv("OPENHAC_NO_DOTENV")
    dotenv_load.load_repo_dotenv()  # FreeRouting keys in .env force-override the shell
    assert __import__("os").environ["OPENHAC_FREEROUTING_GUI"] == "1"


def test_benchmark_flags_lost_fabs_and_assemblers():
    bench = _load_benchmark()
    base = {"compile_ok": True, "fab_files_ok": True, "fab_ok": ["jlc", "oshpark_2layer"], "asm_ok": ["generic"]}
    same = dict(base)
    assert bench._regressions(same, base) == []
    gained = {**base, "fab_ok": ["generic_2layer", "jlc", "oshpark_2layer"], "asm_ok": ["generic", "jlc"]}
    assert bench._regressions(gained, base) == []
    worse = {**base, "fab_files_ok": False, "fab_ok": ["jlc"], "asm_ok": []}
    msgs = bench._regressions(worse, base)
    assert any("fab files" in m for m in msgs)
    assert any("fab oshpark_2layer" in m for m in msgs) and any("assembler generic" in m for m in msgs)


def test_heartbeat_sleep_never_goes_negative():
    """L4-RTE-000: a deadline passing between the check and the sleep crashed the compile."""
    import time

    from openhac.compiler.autoroute_cli import _sleep_slice

    assert _sleep_slice(10.0, 10.25) == 0.0  # deadline already passed
    assert _sleep_slice(10.0, 9.8) == pytest.approx(0.2)
    assert _sleep_slice(10.0, 1.0) == 0.5
    time.sleep(_sleep_slice(1.0, 2.0))  # must not raise


def test_inner_plane_layers_become_power_layers(tmp_path):
    """ADR 0001: KiCad exports plane layers as signal layers; FreeRouting then routes on them."""
    from openhac.compiler.autoroute_cli import mark_plane_layers_power

    dsn = tmp_path / "b.dsn"
    dsn.write_text(
        "(pcb b\n  (structure\n"
        "    (layer F.Cu (type signal) (property (index 0)))\n"
        "    (layer In1.Cu (type signal) (property (index 1)))\n"
        "    (layer In2.Cu (type signal) (property (index 2)))\n"
        "    (layer B.Cu (type signal) (property (index 3)))\n"
        "    (plane GND (polygon F.Cu 0  0 0 10 0 10 10))\n"
        "    (plane GND (polygon In1.Cu 0  0 0 10 0 10 10))\n"
        "  )\n)\n"
    )
    assert mark_plane_layers_power(dsn) == ["In1.Cu"]
    text = dsn.read_text()
    assert "(layer In1.Cu (type power)" in text
    assert "(layer F.Cu (type signal)" in text  # outer pour: traces still run there
    assert "(layer In2.Cu (type signal)" in text  # no plane: stays a routing layer
    assert mark_plane_layers_power(dsn) == []  # idempotent


def test_freerouting_config_has_profile_and_no_telemetry(tmp_path):
    """FreeRouting 2.2 crashed headless without profile.id; analytics must stay off."""
    import json

    from openhac.compiler.autoroute_cli import _freerouting_child_env, _prepare_freerouting_user_dir

    d = _prepare_freerouting_user_dir(tmp_path / "b.dsn")
    cfg = json.loads((d / "freerouting.json").read_text())
    assert cfg["profile"]["id"] and cfg["profile"]["allow_telemetry"] is False
    assert cfg["usage_and_diagnostic_data"]["disable_analytics"] is True
    env = _freerouting_child_env(d)
    assert env["FREEROUTING__USAGE_AND_DIAGNOSTIC_DATA__DISABLE_ANALYTICS"] == "true"
    assert env["FREEROUTING__PROFILE__ALLOW_TELEMETRY"] == "false"


def test_freerouting_jar_list_is_split(monkeypatch):
    """Attempts cycle through several jars (ADR 0001: 2.1.0 and 2.2.4 each win some boards)."""
    import os

    from openhac.compiler.autoroute_cli import _resolve_freerouting_backend, freerouting_jars

    monkeypatch.delenv("OPENHAC_FREEROUTING_CMD", raising=False)
    monkeypatch.delenv("OPENHAC_FREEROUTING_API_KEY", raising=False)
    monkeypatch.setattr("shutil.which", lambda _exe: None)
    monkeypatch.setenv("FREEROUTING_JAR", os.pathsep.join(["/a/fr-2.2.4.jar", " /b/fr-2.1.0.jar ", ""]))
    assert freerouting_jars() == ["/a/fr-2.2.4.jar", "/b/fr-2.1.0.jar"]
    assert _resolve_freerouting_backend(None) == ("jar", "/a/fr-2.2.4.jar")
    assert _resolve_freerouting_backend("/b/fr-2.1.0.jar") == ("jar", "/b/fr-2.1.0.jar")
