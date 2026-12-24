"""pcbroute as the autorouter: selection, command line, summary, run record, live event reads."""

import json
import os
import stat
from pathlib import Path

import pytest

from openhac.compiler import autoroute_cli as ar
from openhac.compiler.route_live import read_event_chunk
from openhac.core.base import AutorouterFailedError, FreeRoutingNotFoundError


def _fake_pcbroute(tmp_path: Path, *, rc: int = 0, summary: str | None = None, write_ses: bool = True) -> Path:
    """A stand-in binary: writes a session and pcbroute's summary line, records its argv."""
    exe = tmp_path / "bin" / "pcbroute"
    exe.parent.mkdir(parents=True, exist_ok=True)
    summary = summary or "pcbroute: 5 nets, 9 connections, 1 unrouted, 4 rounds, 0 violations, total 0.1 s"
    exe.write_text(
        "#!/usr/bin/env python3\n"
        "import sys, json, pathlib\n"
        f"pathlib.Path({str(tmp_path / 'argv.json')!r}).write_text(json.dumps(sys.argv[1:]))\n"
        "a = sys.argv\n"
        + ("pathlib.Path(a[a.index('-do') + 1]).write_text('(session x (routes (network_out (net A))))')\n"
           if write_ses else "")
        + f"print({summary!r}, file=sys.stderr)\n"
        f"sys.exit({rc})\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return exe


def test_auto_prefers_pcbroute_when_installed(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_ROUTER", "auto")
    monkeypatch.setenv("OPENHAC_PCBROUTE_BIN", str(_fake_pcbroute(tmp_path)))
    assert ar.resolve_router() == "pcbroute"


def test_auto_falls_back_to_freerouting_without_pcbroute(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_ROUTER", "auto")
    monkeypatch.setenv("OPENHAC_PCBROUTE_BIN", str(tmp_path / "missing"))
    assert ar.resolve_router() == "freerouting"


def test_explicit_jar_still_means_freerouting(tmp_path, monkeypatch):
    """Counter-case: auto must not hijack callers that name a FreeRouting jar."""
    monkeypatch.setenv("OPENHAC_ROUTER", "auto")
    monkeypatch.setenv("OPENHAC_PCBROUTE_BIN", str(_fake_pcbroute(tmp_path)))
    assert ar.resolve_router(None, "/x/freerouting-2.2.4.jar") == "freerouting"


def test_forced_pcbroute_without_binary_is_a_missing_router(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_PCBROUTE_BIN", str(tmp_path / "missing"))
    with pytest.raises(FreeRoutingNotFoundError):
        ar.resolve_router("pcbroute")


def test_unknown_router_name_is_refused():
    with pytest.raises(AutorouterFailedError):
        ar.resolve_router("topor")


def test_argv_defaults_to_plane_refill_and_time_limit(tmp_path, monkeypatch):
    argv = ar.pcbroute_argv("pcbroute", tmp_path / "b.dsn", tmp_path / "b.ses", time_limit_s=120)
    assert argv[argv.index("--plane-mode") + 1] == "refill"
    assert argv[argv.index("--time-limit") + 1] == "120"
    monkeypatch.setenv("OPENHAC_PCBROUTE_PLANE_MODE", "reserve")
    monkeypatch.setenv("OPENHAC_PCBROUTE_ARGS", "-mt 4 --shove 3")
    argv = ar.pcbroute_argv("pcbroute", tmp_path / "b.dsn", tmp_path / "b.ses")
    assert argv[argv.index("--plane-mode") + 1] == "reserve"
    assert "--time-limit" not in argv and argv[-4:] == ["-mt", "4", "--shove", "3"]


def test_time_limit_sits_inside_the_hard_timeout(monkeypatch):
    monkeypatch.setenv("OPENHAC_FREEROUTING_TIMEOUT_S", "600")
    assert ar.router_time_limit_s() == 510
    monkeypatch.setenv("OPENHAC_FREEROUTING_TIMEOUT_S", "unlimited")
    assert ar.router_time_limit_s() is None


def test_freerouting_gui_does_not_lift_pcbroute_time_limit(monkeypatch):
    """Counter-case: the GUI exemption is FreeRouting's; pcbroute ran unbounded on Thor with it."""
    monkeypatch.setenv("OPENHAC_FREEROUTING_GUI", "1")
    monkeypatch.delenv("OPENHAC_FREEROUTING_TIMEOUT_S", raising=False)
    assert ar._freerouting_subprocess_timeout() is None  # FreeRouting's window still not killed
    assert ar.router_time_limit_s() == 1530


def test_summary_parse_takes_the_last_summary_line():
    log = ("pcbroute: time limit reached (negotiation stopped after 2 rounds)\n"
           "pcbroute: 853 nets, 3279 connections, 436 unrouted, 2 rounds, 0 violations, total 907.03 s\n")
    assert ar.parse_pcbroute_summary(log) == {"nets": 853, "connections": 3279, "unrouted": 436,
                                              "rounds": 2, "violations": 0}
    assert ar.parse_pcbroute_summary("nothing here") is None


def test_run_record_reproducible_unless_time_limit_cut(tmp_path):
    ses = tmp_path / "b.ses"
    ses.write_text("(session b (routes (network_out (net A (wire x)))))")
    rec = ar.pcbroute_run_record("/opt/pcbroute", ["/opt/pcbroute", "-de", "b.dsn"], "done", 3.0, ses)
    assert rec["backend"] == "pcbroute" and rec["reproducible"] and rec["wiring_sha1"]
    rec = ar.pcbroute_run_record("/opt/pcbroute", ["/opt/pcbroute"], "pcbroute: time limit reached", 3.0, ses)
    assert not rec["reproducible"] and "time limit" in rec["not_reproducible_because"][0]


def test_run_pcbroute_runs_binary_and_reads_summary(tmp_path, monkeypatch):
    exe = _fake_pcbroute(tmp_path)
    dsn, ses = tmp_path / "b.dsn", tmp_path / "b.ses"
    dsn.write_text("(pcb b)")
    rec = ar.run_pcbroute(dsn, ses, binary=str(exe), time_limit_s=30, live=False)
    assert ses.is_file() and rec["summary"]["unrouted"] == 1 and rec["exit_code"] == 0
    argv = json.loads((tmp_path / "argv.json").read_text())
    assert argv[:4] == ["-de", str(dsn), "-do", str(ses)] and "--events" not in argv


def test_run_pcbroute_exit_2_still_imports(tmp_path):
    """pcbroute's own clearance check (exit 2) is not fatal: KiCad's DRC judges the board."""
    exe = _fake_pcbroute(tmp_path, rc=2,
                         summary="pcbroute: 5 nets, 9 connections, 0 unrouted, 3 rounds, 2 violations")
    rec = ar.run_pcbroute(tmp_path / "b.dsn", tmp_path / "b.ses", binary=str(exe), time_limit_s=30, live=False)
    assert rec["exit_code"] == 2 and rec["summary"]["violations"] == 2


def test_run_pcbroute_failure_without_session_raises(tmp_path):
    exe = _fake_pcbroute(tmp_path, rc=1, write_ses=False, summary="pcbroute: cannot read DSN")
    with pytest.raises(AutorouterFailedError, match="code 1"):
        ar.run_pcbroute(tmp_path / "b.dsn", tmp_path / "b.ses", binary=str(exe), time_limit_s=30, live=False)


def test_run_freerouting_routes_with_pcbroute_and_labels_it(tmp_path, monkeypatch):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    exe = _fake_pcbroute(tmp_path)
    monkeypatch.setenv("OPENHAC_PCBROUTE_BIN", str(exe))
    monkeypatch.setattr(ar, "export_dsn_with_ipc_widths", lambda p, **k: Path(p).with_suffix(".dsn").write_text("(pcb)"))
    imported = []
    monkeypatch.setattr(ar, "_import_specctra_ses", lambda p, s: imported.append((p, s)))
    assert ar.run_freerouting(str(pcb), router="pcbroute") == "pcbroute"
    assert imported == [(pcb, pcb.with_suffix(".ses"))]
    rec = json.loads((tmp_path / "b.openhac-routing-run.json").read_text())
    assert rec["backend"] == "pcbroute"


def test_event_chunk_holds_back_a_partial_line(tmp_path):
    f = tmp_path / "e.jsonl"
    f.write_bytes(b'{"e":"begin"}\n{"e":"net","net":"A"}\n{"e":"pro')
    data, nxt = read_event_chunk(f, 0)
    assert data.count(b"\n") == 2 and nxt == len(b'{"e":"begin"}\n{"e":"net","net":"A"}\n')
    assert read_event_chunk(f, nxt) == (b"", nxt)
    with open(f, "ab") as h:
        h.write(b'gress"}\n')
    data, nxt2 = read_event_chunk(f, nxt)
    assert json.loads(data) == {"e": "progress"} and nxt2 == os.path.getsize(f)
