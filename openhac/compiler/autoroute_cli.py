"""
Autorouter integration for OpenHaC.

Workflow:
  1. Export DSN: ``kicad-cli pcb export-dsn`` (KiCad 8) or ``pcbnew.ExportSpecctraDSN`` (KiCad 9+)
     (also used by ``--no-route`` so Specctra DSN exists without FreeRouting)
  2. Choose the router (``resolve_router``): pcbroute when installed, else FreeRouting
     (jar path: parameter → FREEROUTING_JAR env var → error)
  3. Invoke it, streaming stdout/stderr in real time (FreeRouting also gets heartbeats)
  4. Import SES: ``kicad-cli pcb import-ses`` or ``pcbnew.ImportSpecctraSES`` + save
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

logger = logging.getLogger("openhac.autoroute")

from openhac.core.base import FreeRoutingNotFoundError, AutorouterFailedError

def _export_specctra_dsn(pcb: Path, dsn_path: Path) -> None:
    """Export Specctra DSN via ``kicad-cli`` (KiCad 8) or ``pcbnew`` (KiCad 9+ dropped CLI Specctra)."""
    r: subprocess.CompletedProcess[str] | None
    try:
        r = subprocess.run(
            ["kicad-cli", "pcb", "export-dsn", str(pcb), "--output", str(dsn_path)],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as e:
        logger.debug("kicad-cli missing for export-dsn, trying pcbnew: %s", e)
        r = None
    if r is not None and r.returncode == 0:
        return
    cli_err = ""
    if r is not None:
        cli_err = "\n".join(
            x
            for x in ((r.stderr or "").strip(), (r.stdout or "").strip())
            if x
        )
    try:
        import pcbnew  # type: ignore
    except Exception as e:
        raise AutorouterFailedError(
            "kicad-cli pcb export-dsn is not available on this KiCad build, and pcbnew could not be "
            f"imported for Specctra export: {e}\n"
            f"CLI output:\n{cli_err}"
        ) from e
    board = pcbnew.LoadBoard(str(pcb))
    ok = pcbnew.ExportSpecctraDSN(board, str(dsn_path.resolve()))
    if not ok:
        raise AutorouterFailedError(
            f"pcbnew.ExportSpecctraDSN failed for {pcb} (after kicad-cli failed). CLI output:\n{cli_err}"
        )
    logger.info("Exported Specctra DSN via pcbnew (KiCad 9+ style).")


def _import_specctra_ses(pcb: Path, ses_path: Path) -> None:
    """Import Specctra SES via ``kicad-cli`` (KiCad 8) or ``pcbnew`` (KiCad 9+)."""
    r: subprocess.CompletedProcess[str] | None
    try:
        r = subprocess.run(
            ["kicad-cli", "pcb", "import-ses", str(pcb), "--input", str(ses_path)],
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as e:
        logger.debug("kicad-cli missing for import-ses, trying pcbnew: %s", e)
        r = None
    if r is not None and r.returncode == 0:
        return
    cli_err = ""
    if r is not None:
        cli_err = "\n".join(
            x
            for x in ((r.stderr or "").strip(), (r.stdout or "").strip())
            if x
        )
    try:
        import pcbnew  # type: ignore
    except Exception as e:
        raise AutorouterFailedError(
            "kicad-cli pcb import-ses is not available on this KiCad build, and pcbnew could not be "
            f"imported for Specctra import: {e}\n"
            f"CLI output:\n{cli_err}"
        ) from e
    board = pcbnew.LoadBoard(str(pcb))
    ok = pcbnew.ImportSpecctraSES(board, str(ses_path.resolve()))
    if not ok:
        raise AutorouterFailedError(
            f"pcbnew.ImportSpecctraSES failed for {pcb} (after kicad-cli failed). CLI output:\n{cli_err}"
        )
    pcbnew.SaveBoard(str(pcb.resolve()), board)
    logger.info("Imported Specctra SES via pcbnew (KiCad 9+ style).")


def freerouting_jars() -> list[str]:
    """Jars listed in ``FREEROUTING_JAR`` (several separated by ``os.pathsep``).

    Routing attempts cycle through them and the best result is kept: FreeRouting 2.2.4 routes
    dense boards further than 2.1.0 but leaves single connections on small boards that 2.1.0
    completes (ADR 0001), so trying both beats either alone.
    """
    raw = (os.environ.get("FREEROUTING_JAR") or "").strip()
    return [j.strip() for j in raw.split(os.pathsep) if j.strip()]


def _resolve_freerouting_backend(freerouting_jar_path: str | None) -> tuple[str, str | list[str]]:
    """Resolve a FreeRouting backend.

    Order:
    - If OPENHAC_FREEROUTING_CMD is set: argv template (JSON list or shlex tokens)
      with placeholders {dsn} and {ses}. Never executed via a shell.
    - If a known CLI wrapper exists on PATH (freeroute-cli / freeroute / freerouting): use it.
    - Else fall back to jar path (arg or FREEROUTING_JAR).
    """
    cmd_tpl = (os.environ.get("OPENHAC_FREEROUTING_CMD") or "").strip()
    if cmd_tpl:
        return ("cmd_tpl", cmd_tpl)

    for exe in ("freeroute-cli", "freeroute", "freerouting"):
        p = shutil.which(exe)
        if p:
            return ("cli", [p])

    jar = (freerouting_jar_path or "").strip() or next(iter(freerouting_jars()), "")
    if jar:
        return ("jar", jar)

    raise FreeRoutingNotFoundError(
        "FreeRouting backend not found. Set FREEROUTING_JAR to a freerouting.jar, "
        "or install a CLI wrapper on PATH (freeroute-cli/freeroute), "
        "or set OPENHAC_FREEROUTING_CMD to an argv template with {dsn} and {ses} "
        "(JSON list or space-separated; no shell)."
    )


def _env_timeout_seconds(name: str, default_s: float) -> float:
    v = os.environ.get(name, "").strip()
    if not v:
        return float(default_s)
    try:
        return float(v)
    except ValueError:
        return float(default_s)


def _freerouting_gui_enabled() -> bool:
    """Whether to show the FreeRouting Java window.

    Default is headless (``--gui.enabled=false``). Enable with
    ``OPENHAC_FREEROUTING_GUI=1`` or ``openhac compile --freerouting-gui``.
    """
    v = (os.environ.get("OPENHAC_FREEROUTING_GUI") or "").strip().lower()
    return v in ("1", "true", "yes", "on")


def _freerouting_gui_flag() -> str:
    return "--gui.enabled=true" if _freerouting_gui_enabled() else "--gui.enabled=false"


def _freerouting_subprocess_timeout() -> float | None:
    """Return ``subprocess`` timeout seconds, or ``None`` for no limit.

    Env ``OPENHAC_FREEROUTING_TIMEOUT_S``:
    - unset / empty → default **1800** seconds (30 min) so CI/fab cannot hang forever;
      if the FreeRouting GUI is enabled, default is **no timeout** so the window is not killed
    - ``0`` / ``none`` / ``unlimited`` / ``off`` → no timeout
    - positive float → cap in seconds
    """
    v = (os.environ.get("OPENHAC_FREEROUTING_TIMEOUT_S") or "").strip().lower()
    if v in ("0", "none", "off", "unlimited", "infinity", "inf"):
        return None
    if not v:
        return None if _freerouting_gui_enabled() else 1800.0
    try:
        x = float(v)
    except ValueError:
        return 1800.0
    if x <= 0:
        return None
    return x


def _sleep_slice(deadline: float, now: float, step: float = 0.5) -> float:
    """Seconds to sleep before re-checking the router: at most *step*, never negative.

    The deadline is checked, then the process is polled and a lock taken before the
    sleep; the deadline can pass in between, and ``time.sleep`` raises on a negative
    value, which killed FreeRouting and aborted the whole compile (L4-RTE-000).
    """
    return max(0.0, min(step, deadline - now))


def freerouting_job_timeout_arg() -> list[str]:
    """``--router.job_timeout`` a little inside our own kill timeout.

    FreeRouting 2.x stops a job at ``job_timeout`` and still writes the best board it has to
    the session file; killing the process at our subprocess timeout instead loses every route
    and used to abort the whole compile. The hard kill stays as the backstop for a hang.
    """
    total = _freerouting_subprocess_timeout()
    if total is None:
        return []
    secs = int(max(10.0, min(total * 0.85, total - 20.0)))
    return [f"--router.job_timeout={secs // 3600:02d}:{secs % 3600 // 60:02d}:{secs % 60:02d}"]


def _freerouting_argv(
    backend_kind: str,
    backend_val: str | list[str],
    dsn_path: Path,
    ses_path: Path,
) -> list[str]:
    """Build a FreeRouting argv list. Never wraps ``bash -c`` / ``bash -lc``."""
    dsn = str(dsn_path)
    ses = str(ses_path)
    user_dir = _prepare_freerouting_user_dir(dsn_path)
    user_data = f"--user_data_path={user_dir}"
    if backend_kind == "jar":
        argv = ["java"]
        if not _freerouting_gui_enabled():
            # Never touch the display: AWT stays headless even if FreeRouting probes it.
            argv.append("-Djava.awt.headless=true")
        xmx = _freerouting_xmx()
        if xmx:
            argv.append(f"-Xmx{xmx}")
        argv.extend(
            [
                "-jar",
                str(backend_val),
                user_data,
                _freerouting_gui_flag(),
                "-de",
                dsn,
                "-do",
                ses,
                f"--router.max_passes={_freerouting_max_passes()}",
                f"--router.max_threads={_freerouting_max_threads()}",
                "-mp",
                str(_freerouting_max_passes()),
                "-mt",
                str(_freerouting_max_threads()),
                *freerouting_job_timeout_arg(),
            ]
        )
        return argv
    if backend_kind == "cli":
        base = list(backend_val) if isinstance(backend_val, (list, tuple)) else [str(backend_val)]
        return [
            *base,
            user_data,
            _freerouting_gui_flag(),
            "-de",
            dsn,
            "-do",
            ses,
            f"--router.max_passes={_freerouting_max_passes()}",
            "-mp",
            str(_freerouting_max_passes()),
            *freerouting_job_timeout_arg(),
        ]
    tpl = str(backend_val).strip()
    if not tpl:
        raise AutorouterFailedError("OPENHAC_FREEROUTING_CMD is empty")
    if tpl.startswith("["):
        import json

        try:
            parts = json.loads(tpl)
        except json.JSONDecodeError as e:
            raise AutorouterFailedError(f"OPENHAC_FREEROUTING_CMD is not valid JSON: {e}") from e
        if not isinstance(parts, list) or not parts:
            raise AutorouterFailedError("OPENHAC_FREEROUTING_CMD JSON must be a non-empty argv list")
        return [str(p).format(dsn=dsn, ses=ses) for p in parts]
    rendered = tpl.format(dsn=dsn, ses=ses)
    argv = shlex.split(rendered)
    if not argv:
        raise AutorouterFailedError("OPENHAC_FREEROUTING_CMD produced an empty argv")
    if argv[0] in ("bash", "sh") and len(argv) >= 2 and argv[1] in ("-c", "-lc", "-l"):
        raise AutorouterFailedError(
            "OPENHAC_FREEROUTING_CMD must be an argv list (JSON or tokens), not a bash -c wrapper"
        )
    return argv


def _env_int(name: str, default: int, *, lo: int, hi: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return int(default)
    try:
        n = int(float(raw))
    except ValueError:
        return int(default)
    return max(lo, min(hi, n))


def _freerouting_max_passes() -> int:
    # Bounded by time, not passes: FreeRouting stops at --router.job_timeout and keeps its best
    # route, and stops by itself once everything is routed. 12 left dense boards half routed.
    return _env_int("OPENHAC_FREEROUTING_MAX_PASSES", 100, lo=1, hi=200)


def _freerouting_max_threads() -> int:
    return _env_int("OPENHAC_FREEROUTING_MAX_THREADS", 4, lo=1, hi=64)


def _freerouting_disable_optimizer() -> bool:
    raw = (os.environ.get("OPENHAC_FREEROUTING_DISABLE_OPTIMIZER") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _prepare_freerouting_user_dir(dsn_path: Path) -> Path:
    """Per-job config dir so ``/tmp/freerouting/freerouting.json`` cannot force 9999 passes."""
    d = Path(dsn_path).resolve().parent / ".openhac-freerouting"
    d.mkdir(parents=True, exist_ok=True)
    cfg = {
        "gui": {"enabled": _freerouting_gui_enabled()},
        "router": {
            "max_passes": _freerouting_max_passes(),
            "max_threads": _freerouting_max_threads(),
            "fanout": {"enabled": False},
            "optimizer": {
                "enabled": not _freerouting_disable_optimizer(),
                "max_passes": 1,
                "max_threads": 1,
            },
        },
        "feature_flags": {"multi_threading": True, "snapshots": False},
        # FreeRouting 2.2 reads profile.id unconditionally: a config without it crashed every
        # headless run (NullPointerException on userId, then HeadlessException). The id is a
        # fixed anonymous value, and telemetry / analytics stay off: a compile must not send
        # anything about the design or the user to a third party.
        "profile": {"id": "00000000-0000-0000-0000-000000000000", "email": "", "allow_telemetry": False, "allow_contact": False},
        "usage_and_diagnostic_data": {"disable_analytics": True},
    }
    (d / "freerouting.json").write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return d


def _freerouting_child_env(user_dir: Path) -> dict[str, str]:
    """Env for the Java child.

    FreeRouting 2.1 headless ``BatchAutorouter`` loops while
    ``start_pass_no <= stop_pass_no``. Constructor default is stop=999.
    ``-mp`` only writes ``maxPasses``; GUI ``WindowWelcome`` copies that into
    ``stop_pass_no``, CLI ``InitializeCLI`` does not. Gson ``max_passes`` is
    also unused by the loop. ``FREEROUTING__ROUTER__STOP_PASS_NO`` is the
    field the maze router actually checks (cloned onto the RoutingJob).
    """
    env = {str(k): str(v) for k, v in os.environ.items()}
    passes = _freerouting_max_passes()
    env["FREEROUTING__USER_DATA_PATH"] = str(user_dir)
    env["FREEROUTING__GUI__ENABLED"] = "true" if _freerouting_gui_enabled() else "false"
    env["FREEROUTING__ROUTER__MAX_PASSES"] = str(passes)
    env["FREEROUTING__ROUTER__STOP_PASS_NO"] = str(passes)
    env["FREEROUTING__ROUTER__MAX_THREADS"] = str(_freerouting_max_threads())
    env["FREEROUTING__ROUTER__OPTIMIZER__ENABLED"] = (
        "false" if _freerouting_disable_optimizer() else "true"
    )
    env["FREEROUTING__USAGE_AND_DIAGNOSTIC_DATA__DISABLE_ANALYTICS"] = "true"
    env["FREEROUTING__PROFILE__ALLOW_TELEMETRY"] = "false"
    return env


def _freerouting_xmx() -> str | None:
    v = (os.environ.get("OPENHAC_FREEROUTING_XMX") or "8g").strip()
    if not v or v.lower() in ("0", "off", "none", "unlimited"):
        return None
    return v


def _tail(s: str, n: int = 4000) -> str:
    ss = s or ""
    if len(ss) <= n:
        return ss
    return ss[-n:]


def _freerouting_heartbeat_s() -> float:
    """Seconds between 'still running' INFO heartbeats (default 15). ``0`` disables."""
    v = (os.environ.get("OPENHAC_FREEROUTING_HEARTBEAT_S") or "").strip().lower()
    if not v:
        return 15.0
    if v in ("0", "off", "none", "false", "no"):
        return 0.0
    try:
        return max(0.0, float(v))
    except ValueError:
        return 15.0


def _freerouting_stream_log_level() -> int:
    """Level for FreeRouting child stdout/stderr lines.

    ``OPENHAC_FREEROUTING_STREAM_LOG``: ``info`` (default) | ``debug`` | ``warning``.
    """
    v = (os.environ.get("OPENHAC_FREEROUTING_STREAM_LOG") or "info").strip().lower()
    if v in ("debug", "dbg"):
        return logging.DEBUG
    if v in ("warning", "warn"):
        return logging.WARNING
    return logging.INFO


def _run_freerouting_subprocess(
    cmd: list[str],
    *,
    timeout_s: float | None,
    ses_path: Path,
    dsn_path: Path,
) -> tuple[int, str, str, float]:
    """Run FreeRouting with live stdout/stderr logging and periodic heartbeats.

    ``communicate()`` was used historically (avoids pipe deadlocks) but hid all
    progress until exit — dense boards look stalled. This streams both pipes on
    reader threads and emits elapsed-time heartbeats while the child is quiet.

    Returns ``(returncode, stdout_text, stderr_text, elapsed_s, meta)``; ``meta`` is kept for
    the routing run record (empty since the plateau stop was removed: FreeRouting's own
    ``--router.job_timeout`` ends a run and keeps its best board).
    """
    stream_level = _freerouting_stream_log_level()
    heartbeat_s = _freerouting_heartbeat_s()
    t0 = time.monotonic()
    out_chunks: list[str] = []
    err_chunks: list[str] = []
    lock = threading.Lock()
    last_activity = [t0]  # mutable box for reader threads

    def _pump(stream, *, label: str, sink: list[str]) -> None:
        try:
            for raw in iter(stream.readline, ""):
                if not raw:
                    break
                line = raw.rstrip("\n\r")
                with lock:
                    sink.append(raw)
                    last_activity[0] = time.monotonic()
                if line.strip():
                    logger.log(stream_level, "FreeRouting %s: %s", label, line)
        finally:
            try:
                stream.close()
            except Exception:
                pass

    user_dir = _prepare_freerouting_user_dir(dsn_path)
    child_env = _freerouting_child_env(user_dir)
    logger.info(
        "FreeRouting running (dsn=%s → ses=%s; stop_pass=%s; heartbeat every %ss; timeout=%s)",
        dsn_path.name,
        ses_path.name,
        child_env.get("FREEROUTING__ROUTER__STOP_PASS_NO"),
        int(heartbeat_s) if heartbeat_s >= 1 else (f"{heartbeat_s:g}" if heartbeat_s else "off"),
        f"{timeout_s:g}s" if timeout_s else "none",
    )

    with subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
        env=child_env,
    ) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        t_out = threading.Thread(
            target=_pump, args=(proc.stdout,), kwargs={"label": "stdout", "sink": out_chunks}, daemon=True
        )
        t_err = threading.Thread(
            target=_pump, args=(proc.stderr,), kwargs={"label": "stderr", "sink": err_chunks}, daemon=True
        )
        t_out.start()
        t_err.start()

        try:
            while True:
                rc = proc.poll()
                if rc is not None:
                    break
                now = time.monotonic()
                elapsed = now - t0
                if timeout_s is not None and elapsed >= timeout_s:
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    t_out.join(timeout=5)
                    t_err.join(timeout=5)
                    out = "".join(out_chunks)
                    err = "".join(err_chunks)
                    raise AutorouterFailedError(
                        "FreeRouting timed out after "
                        f"{timeout_s}s. stdout_tail={_tail(out)} stderr_tail={_tail(err)}"
                    )
                if heartbeat_s > 0:
                    quiet = now - last_activity[0]
                    ses_note = ""
                    try:
                        if ses_path.exists():
                            ses_note = f"; SES growing ({ses_path.stat().st_size} bytes)"
                        else:
                            ses_note = "; SES not written yet"
                    except OSError:
                        ses_note = ""
                    logger.info(
                        "FreeRouting still running… elapsed=%.0fs quiet=%.0fs "
                        "stdout_lines=%d stderr_lines=%d%s",
                        elapsed,
                        quiet,
                        len(out_chunks),
                        len(err_chunks),
                        ses_note,
                    )
                    # Sleep in short slices so timeout/exit react quickly.
                    deadline = now + heartbeat_s
                    while time.monotonic() < deadline:
                        if proc.poll() is not None:
                            break
                        if timeout_s is not None and (time.monotonic() - t0) >= timeout_s:
                            break
                        time.sleep(_sleep_slice(deadline, time.monotonic()))
                else:
                    time.sleep(0.5)
        except AutorouterFailedError:
            raise
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            raise

        t_out.join(timeout=30)
        t_err.join(timeout=30)
        rc = int(proc.returncode if proc.returncode is not None else -1)
        elapsed = time.monotonic() - t0
        meta: dict = {}
        return rc, "".join(out_chunks), "".join(err_chunks), elapsed, meta


def strip_pcb_copper_on_nets(pcb_path: str | Path, net_names: list[str] | None) -> int:
    """PRO-002: remove tracks/vias on *net_names* after SES import (locked-net safety net)."""
    blocked = {str(x).strip() for x in (net_names or []) if str(x).strip()}
    if not blocked:
        return 0
    try:
        import pcbnew  # type: ignore
    except Exception as e:  # pragma: no cover
        raise AutorouterFailedError(f"pcbnew import failed for no-autoroute strip: {e}") from e

    pcb = Path(pcb_path)
    board = pcbnew.LoadBoard(str(pcb))
    netinfo = board.GetNetsByName()
    codes: set[int] = set()
    for name in blocked:
        try:
            if name in netinfo:
                codes.add(int(netinfo[name].GetNetCode()))
        except Exception:
            continue
    if not codes:
        return 0
    removed = 0
    for track in list(board.GetTracks()):
        try:
            if int(track.GetNetCode()) in codes:
                board.Remove(track)
                removed += 1
        except Exception:
            continue
    if removed:
        pcbnew.SaveBoard(str(pcb), board)
        logger.info(
            "PRO-002: stripped %s track/via item(s) on locked net(s) %s",
            removed,
            sorted(blocked),
        )
    return removed


_DSN_UNIT_MM = {"um": 1e-3, "mm": 1.0, "mil": 0.0254, "inch": 25.4, "cm": 10.0}


def router_clearance_margin_mm() -> float:
    """Extra clearance FreeRouting is asked to keep beyond the board's DRC rule.

    FreeRouting rounds to its own grid and occasionally lands a track a micron or two inside
    the clearance (seen as 0.198 mm vs 0.200 mm in KiCad DRC), which fails fab sign-off on an
    otherwise clean board. A small margin keeps routed copper DRC-clean.
    """
    raw = (os.environ.get("OPENHAC_ROUTER_CLEARANCE_MARGIN_MM") or "").strip()
    try:
        return max(0.0, float(raw)) if raw else 0.01
    except ValueError:
        return 0.01


_DSN_PLANE = re.compile(r"\(plane\s+\S+\s+\(polygon\s+([^\s()]+)")
_DSN_LAYER_TYPE = re.compile(r"(\(layer\s+([^\s()]+)\s+\(type\s+)signal(\))")


def mark_plane_layers_power(dsn_path: str | Path) -> list[str]:
    """Declare inner layers that carry a copper plane as power layers in the DSN.

    KiCad's Specctra export marks every copper layer ``(type signal)``, even an inner layer
    filled by a GND or supply plane, so FreeRouting treated planes as routing space (seen on
    the 4-layer RP2040 trial, ADR 0001). A ``(type power)`` layer is a plane: reached by
    vias, never routed on. Outer layers keep ``signal`` even with a pour, since traces run
    there too. Returns the layers changed.
    """
    path = Path(dsn_path)
    text = path.read_text(encoding="utf-8", errors="replace")
    planes = {m.group(1).strip('"') for m in _DSN_PLANE.finditer(text)}
    inner = {name for name in planes if name not in ("F.Cu", "B.Cu")}
    changed: list[str] = []

    def repl(m: re.Match) -> str:
        name = m.group(2).strip('"')
        if name in inner:
            changed.append(name)
            return m.group(1) + "power" + m.group(3)
        return m.group(0)

    new = _DSN_LAYER_TYPE.sub(repl, text)
    if changed:
        path.write_text(new, encoding="utf-8")
        logger.info("DSN: inner plane layer(s) %s declared as power layers.", ", ".join(sorted(changed)))
    return sorted(changed)


_DSN_FIXED_VIA = re.compile(r'\(via\s+"([^"]+)"\s+(-?[\d.]+)\s+(-?[\d.]+)\s+\(net\s+[^)]+\)\s*\(type\s+(?:fix|protect)\)')
_DSN_FIXED_WIRE = re.compile(r'\(wire\s+\(path\s+(\S+)\s+([\d.]+)\s+([-\d.\s]+)\)\s*\(net\s+[^)]+\)\s*\(type\s+(?:fix|protect)\)')
_DSN_VIA_DIA = re.compile(r'\(padstack\s+"([^"]+)"\s+\(shape\s+\(circle\s+\S+\s+([\d.]+)')
_DSN_RULE_CLEARANCE = re.compile(r'\(structure.*?\(rule\s+\(width\s+[\d.]+\)\s+\(clearance\s+([\d.]+)\)', re.S)


def keep_fixed_copper_clear(dsn_path: str | Path) -> int:
    """Keep FreeRouting off fixed copper of other nets with keepout areas.

    FreeRouting (2.1 and 2.2) loads ``(type fix)`` / ``(type protect)`` wiring but routes other
    nets straight through it: on the 4-layer RP2040 its wires crossed 9-34 of 45 locked fanout
    vias, every one a short after import (ADR 0001). A keepout circle per fixed via and a
    keepout path per fixed wire, on every signal layer the item occupies, sized by the board
    clearance, holds other nets off. Keepouts are net-blind, so the fixed net's own new wires
    cannot reach them either; fixed copper is complete by construction (plane fanout, locked
    nets), so nothing needs to. Returns the number of keepouts added.
    """
    path = Path(dsn_path)
    text = path.read_text(encoding="utf-8", errors="replace")
    st = text.find("(structure")
    if st < 0:
        return 0
    signal = re.findall(r"\(layer\s+(\S+)\s+\(type\s+signal\)", text[st:])
    m = _DSN_RULE_CLEARANCE.search(text)
    clear = float(m.group(1)) if m else 200.0
    dia = {name: float(d) for name, d in _DSN_VIA_DIA.findall(text)}
    shapes: list[str] = []
    for name, x, y in ((v[0], v[1], v[2]) for v in _DSN_FIXED_VIA.findall(text)):
        d = dia.get(name, 700.0) + 2 * clear
        shapes += [f'(keepout "" (circle {layer} {d:g} {x} {y}))' for layer in signal]
    for layer, width, coords in _DSN_FIXED_WIRE.findall(text):
        if layer in signal:
            shapes.append(f'(keepout "" (path {layer} {float(width) + 2 * clear:g} {" ".join(coords.split())}))')
    if not shapes:
        return 0
    new = _insert_keepouts(text, shapes)
    if new is None:
        return 0
    path.write_text(new, encoding="utf-8")
    logger.info("DSN: %d keepout(s) hold other nets off fixed copper.", len(shapes))
    return len(shapes)


def _insert_keepouts(text: str, shapes: list[str]) -> str | None:
    """DSN *text* with *shapes* after its layer definitions, before the via list; None if it has neither."""
    st = text.find("(structure")
    at = text.find('(via "', st) if st >= 0 else -1
    if at < 0:
        return None
    return text[:at] + "\n    ".join(shapes) + "\n    " + text[at:]


def keep_graphic_copper_clear(dsn_path: str | Path, pcb_path: str | Path) -> int:
    """Keep FreeRouting off copper drawn as graphics (net-tie bars, printed antennas, copper text).

    KiCad's Specctra export leaves it out, so FreeRouting routed other nets through it, every
    crossing a short (``graphic_copper``). Each shape becomes a keepout on its layer. FreeRouting
    keeps the class clearance to a keepout, so the shape is not grown. Returns the number added.
    """
    import pcbnew  # type: ignore

    from openhac.compiler.graphic_copper import graphic_copper

    board = pcbnew.LoadBoard(str(pcb_path))
    default = board.GetDesignSettings().m_NetSettings.GetDefaultNetclass()
    clearance = max(0.1, pcbnew.ToMM(default.GetClearance())) + router_clearance_margin_mm()
    shapes_mm = graphic_copper(board, clearance_mm=clearance)
    if not shapes_mm:
        return 0
    path = Path(dsn_path)
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"\(unit\s+(\w+)\)", text)
    per_mm = 1.0 / _DSN_UNIT_MM.get((m.group(1) if m else "um").lower(), 1e-3)

    def polygon(layer: str, pts) -> str:
        ring = [*pts, pts[0]]  # the DSN's y axis points up
        return f"(polygon {layer} 0 " + " ".join(f"{x * per_mm:.1f} {-y * per_mm:.1f}" for x, y in ring) + ")"

    shapes = []
    for g in shapes_mm:
        windows = "".join(f" (window {polygon(g.layer, h)})" for h in g.holes)
        shapes.append(f'(keepout "" {polygon(g.layer, g.outline)}{windows})')
    new = _insert_keepouts(text, shapes)
    if new is None:
        raise AutorouterFailedError(f"{path.name}: no structure section to add copper-graphic keepouts to")
    path.write_text(new, encoding="utf-8")
    logger.info("DSN: %d keepout(s) hold nets off copper graphics (%s).", len(shapes),
                ", ".join(sorted({g.ref or "board" for g in shapes_mm})))
    return len(shapes)


def pad_dsn_clearances(dsn_path: str | Path, margin_mm: float) -> int:
    """Add *margin_mm* to every untyped ``(clearance N)`` rule in a Specctra DSN; returns count."""
    if margin_mm <= 0:
        return 0
    path = Path(dsn_path)
    text = path.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"\(unit\s+(\w+)\)", text)
    unit_mm = _DSN_UNIT_MM.get((m.group(1) if m else "um").lower(), 1e-3)
    margin = margin_mm / unit_mm
    count = 0

    def bump(mm: re.Match) -> str:
        nonlocal count
        count += 1
        return f"(clearance {float(mm.group(1)) + margin:g})"

    text = re.sub(r"\(clearance\s+([0-9.]+)\)", bump, text)
    if count:
        path.write_text(text, encoding="utf-8")
    return count


def export_dsn_with_ipc_widths(
    pcb_path: str | Path,
    *,
    required_netclass_widths_mm: dict[str, float] | None = None,
    require_dsn_widths: bool | None = None,
    dsn_path: str | Path | None = None,
    no_autoroute_nets: list[str] | None = None,
) -> Path:
    """Write a Specctra DSN with IPC-2221 class/net widths patched in.

    Independent of FreeRouting. Callers can re-export after KiCad placement edits
    without running ``openhac compile`` (which would replace footprints).

    If *required_netclass_widths_mm* has no per-net map, widths are read from the
    saved ``.kicad_pcb`` / sibling ``.kicad_pro`` netclasses.

    *no_autoroute_nets* (PRO-002): marked ``(type fix)`` in the DSN so FreeRouting
    leaves those nets alone while still routing others.
    """
    pcb = Path(pcb_path)
    out = Path(dsn_path) if dsn_path else pcb.with_suffix(".dsn")
    try:
        from openhac.compiler.project_gen import restore_kicad_pro_net_settings

        restore_kicad_pro_net_settings(pcb)
    except Exception as e:
        logger.debug("KiCad net_settings restore before DSN skipped: %s", e)
    logger.info("Exporting DSN from %s ...", pcb)
    try:
        _export_specctra_dsn(pcb, out)
    except AutorouterFailedError:
        raise
    except Exception as e:
        raise AutorouterFailedError(f"Specctra DSN export failed: {e}") from e

    try:
        from openhac.compiler.pcb_physics import (
            assert_dsn_netclass_widths,
            collect_net_widths_mm_from_pcb,
            patch_dsn_ipc_widths,
        )

        net_map = None
        class_map: dict[str, float] = {}
        if required_netclass_widths_mm:
            raw = required_netclass_widths_mm.get("__net_widths_mm__")
            if isinstance(raw, dict):
                net_map = {str(k): float(v) for k, v in raw.items()}
            class_map = {
                str(k): float(v)
                for k, v in required_netclass_widths_mm.items()
                if k != "__net_widths_mm__" and isinstance(v, (int, float))
            }
        if not net_map:
            collected = collect_net_widths_mm_from_pcb(pcb)
            if collected:
                net_map = collected
                logger.info(
                    "IPC/DSN: using %d net width(s) from saved PCB/project netclasses.",
                    len(collected),
                )
            else:
                logger.warning(
                    "IPC/DSN: no netclass widths found on %s, %s, or %s; "
                    "KiCad Specctra export may flatten everything to 0.2 mm.",
                    pcb.name,
                    pcb.with_suffix(".kicad_pro").name,
                    pcb.with_name(pcb.stem + ".openhac-netclasses.json").name,
                )
        if net_map:
            n = patch_dsn_ipc_widths(out, net_map)
            if n:
                logger.info("IPC/DSN: patched FreeRouting widths for %d net(s).", n)
        from openhac.compiler.pcb_physics import own_net_rules_from_kicad_pro, patch_dsn_net_rules

        patch_dsn_net_rules(out, own_net_rules_from_kicad_pro(pcb.with_suffix(".kicad_pro")))
        mark_plane_layers_power(out)
        keep_fixed_copper_clear(out)

        if require_dsn_widths is None:
            strict_dsn = (os.environ.get("OPENHAC_REQUIRE_DSN_WIDTHS") or "").strip().lower() in (
                "1",
                "true",
                "yes",
                "on",
                "force",
            )
        else:
            strict_dsn = bool(require_dsn_widths)
        if strict_dsn and not net_map and not class_map:
            raise AutorouterFailedError(
                "IPC/DSN: --strict requested but no compile-time netclass widths were found "
                f"(need {pcb.with_suffix('.kicad_pro').name} net_settings or "
                f"{pcb.with_name(pcb.stem + '.openhac-netclasses.json').name})."
            )
        assert_dsn_netclass_widths(
            out,
            required_widths_mm=class_map or None,
            net_widths_mm=net_map,
            strict=strict_dsn,
        )
    except AutorouterFailedError:
        raise
    except Exception as e:
        logger.debug("DSN width assert/patch skipped: %s", e)
    try:
        keep_graphic_copper_clear(out, pcb)
    except Exception as e:  # noqa: BLE001 - the DRC summary at the end still reports any short
        logger.warning("DSN: copper graphics (net ties, antennas) not protected from routing: %s", e)
    try:
        n = pad_dsn_clearances(out, router_clearance_margin_mm())
        if n:
            logger.info("DSN: added router clearance margin to %d rule(s).", n)
    except Exception as e:
        logger.warning("DSN clearance margin not applied: %s", e)
    if no_autoroute_nets:
        try:
            from openhac.compiler.pcb_physics import mark_dsn_nets_no_autoroute

            mark_dsn_nets_no_autoroute(out, list(no_autoroute_nets))
        except Exception as e:
            logger.warning("PRO-002 DSN no-autoroute mark failed: %s", e)
    return out


def routing_run_record(backend_kind: str, backend_val, log_text: str, elapsed_s: float, meta: dict,
                       ses_path: Path) -> dict:
    """Whether a FreeRouting run is reproducible (L4-RTE-008).

    FreeRouting 2.2.x seeds its own random sources (batch net order ``Random(0)``, maze search
    from the rip-up cost, triangulation); the remaining variation is the multi-threaded optimizer
    (off by default here) and the wall-clock job timeout, which cuts at a point
    that depends on machine speed. A run is reproducible when none of those applied."""
    import hashlib
    import re as _re

    jar = str(backend_val) if backend_kind == "jar" else ""
    m = _re.search(r"freerouting[-_]?(\d+\.\d+(?:\.\d+)?)", jar)
    version = m.group(1) if m else None
    timeout_hit = "completed with timeout" in (log_text or "")
    optimizer = not _freerouting_disable_optimizer()
    seeded = bool(version) and tuple(int(x) for x in version.split(".")[:2]) >= (2, 2)
    reasons = []
    if not seeded:
        reasons.append(f"FreeRouting {version or 'build unknown'}: reproducibility measured on 2.2.x only")
    if optimizer:
        reasons.append("optimizer enabled (multi-threaded, unseeded shuffle)")
    if timeout_hit:
        reasons.append("job timeout reached (depends on machine speed)")
    wiring = ""
    if ses_path.is_file():
        t = ses_path.read_text(encoding="utf-8", errors="replace")
        wiring = t[t.find("(network_out"):] if "(network_out" in t else ""
    return {"schema": "openhac.routing_run.v1", "backend": backend_kind, "freerouting_version": version,
            "max_threads": _freerouting_max_threads(), "optimizer_enabled": optimizer,
            "job_timeout_hit": timeout_hit, "elapsed_s": round(float(elapsed_s), 1),
            "reproducible": not reasons, "not_reproducible_because": reasons,
            "wiring_sha1": hashlib.sha1(wiring.encode()).hexdigest() if wiring else None}


def _write_routing_run_record(pcb: Path, backend_kind, backend_val, log_text, elapsed_s, meta, ses_path) -> None:
    import json

    try:
        rec = routing_run_record(backend_kind, backend_val, log_text, elapsed_s, meta, Path(ses_path))
        (pcb.parent / f"{pcb.stem}.openhac-routing-run.json").write_text(json.dumps(rec, indent=2) + "\n",
                                                                       encoding="utf-8")
        if not rec["reproducible"]:
            logger.warning("Routing not reproducible: %s", "; ".join(rec["not_reproducible_because"]))
    except Exception as e:  # noqa: BLE001 - a record, never a reason to fail routing
        logger.debug("routing run record skipped: %s", e)


# --- pcbroute --------------------------------------------------------------------------------
# A grid router (negotiated congestion) that reads the same DSN and writes the same SES as
# FreeRouting. Benchmark 2026-12-24 (KiCad demo boards, 15 min each): CM5 6-layer 90.9 % routed in
# 13 s with no new DRC errors (FreeRouting 94.1 % in 15 min, 78 errors); Jetson Thor 10-layer
# 86.5 % (FreeRouting 7.2 %). Install: scripts/install_pcbroute.sh.

def pcbroute_binary() -> str | None:
    """``OPENHAC_PCBROUTE_BIN``, else ``pcbroute`` on PATH, else the install script's cache copy."""
    env = (os.environ.get("OPENHAC_PCBROUTE_BIN") or "").strip()
    if env:
        return env if Path(env).is_file() else None
    found = shutil.which("pcbroute")
    if found:
        return found
    cache = Path(os.environ.get("OPENHAC_CACHE_DIR") or Path.home() / ".cache/openhac") / "pcbroute/pcbroute"
    return str(cache) if cache.is_file() else None


def resolve_router(router: str | None = None, freerouting_jar_path: str | None = None) -> str:
    """``pcbroute`` or ``freerouting``.

    *router* (or ``OPENHAC_ROUTER``): ``pcbroute``, ``freerouting`` or ``auto`` (default). ``auto``
    is pcbroute when it is installed, else FreeRouting; an explicit FreeRouting jar argument means
    FreeRouting. ``pcbroute`` without a binary raises :class:`FreeRoutingNotFoundError` (the same
    "no router" error the fabrication gate already handles).
    """
    choice = (router or os.environ.get("OPENHAC_ROUTER") or "auto").strip().lower()
    if choice in ("freerouting", "fr"):
        return "freerouting"
    if choice == "pcbroute":
        if not pcbroute_binary():
            raise FreeRoutingNotFoundError(
                "OPENHAC_ROUTER=pcbroute but pcbroute was not found: run scripts/install_pcbroute.sh "
                "or set OPENHAC_PCBROUTE_BIN.")
        return "pcbroute"
    if choice != "auto":
        raise AutorouterFailedError(f"OPENHAC_ROUTER={choice!r}: expected pcbroute, freerouting or auto")
    if (freerouting_jar_path or "").strip():
        return "freerouting"
    return "pcbroute" if pcbroute_binary() else "freerouting"


def router_time_limit_s() -> int | None:
    """pcbroute's own ``--time-limit``: inside the hard kill, as FreeRouting's job timeout is.

    The same ``OPENHAC_FREEROUTING_TIMEOUT_S`` budget applies to both routers (default 1800 s).
    At its limit pcbroute stops negotiating and writes a legal, possibly incomplete, session.
    FreeRouting's GUI exemption (no timeout while its window is open) does not apply: pcbroute
    has no window, and with ``OPENHAC_FREEROUTING_GUI=1`` in a .env it used to run unbounded.
    """
    raw = (os.environ.get("OPENHAC_FREEROUTING_TIMEOUT_S") or "").strip().lower()
    total = 1800.0 if not raw else _freerouting_subprocess_timeout()
    if total is None:
        return None
    return int(max(10.0, min(total * 0.85, total - 20.0)))


def pcbroute_argv(binary: str, dsn_path: Path, ses_path: Path, *, time_limit_s: int | None = None,
                  events_path: Path | None = None) -> list[str]:
    """pcbroute command line. Plane mode ``refill`` (inner pours behave as KiCad refills them) is
    the default: with ``reserve`` each pour owns its layer area and the CM5 benchmark board routed
    18.6 % instead of 90.9 %. ``OPENHAC_PCBROUTE_PLANE_MODE`` and ``OPENHAC_PCBROUTE_ARGS`` override."""
    plane = (os.environ.get("OPENHAC_PCBROUTE_PLANE_MODE") or "refill").strip()
    argv = [binary, "-de", str(dsn_path), "-do", str(ses_path), "--plane-mode", plane]
    if time_limit_s:
        argv += ["--time-limit", str(int(time_limit_s))]
    if events_path is not None:
        argv += ["--events", str(events_path)]
    argv += shlex.split(os.environ.get("OPENHAC_PCBROUTE_ARGS") or "")
    return argv


_PCBROUTE_SUMMARY_RE = re.compile(
    r"pcbroute: (\d+) nets, (\d+) connections, (\d+) unrouted, (\d+) rounds, (\d+) violations")


def parse_pcbroute_summary(text: str) -> dict | None:
    """The one summary line pcbroute writes to stderr at the end, or None."""
    m = None
    for m in _PCBROUTE_SUMMARY_RE.finditer(text or ""):
        pass
    if m is None:
        return None
    nets, conns, unrouted, rounds, violations = map(int, m.groups())
    return {"nets": nets, "connections": conns, "unrouted": unrouted, "rounds": rounds,
            "violations": violations}


def pcbroute_run_record(binary: str, argv: list[str], log_text: str, elapsed_s: float, ses_path: Path) -> dict:
    """Whether a pcbroute run is reproducible (L4-RTE-008), in the FreeRouting record's schema.

    pcbroute commits nets in a fixed order, so any thread count gives the same session. What still
    varies: its ``--time-limit`` (where the cut falls depends on machine speed) and ``--gpu-nowait``.
    """
    import hashlib

    commit_file = Path(binary).resolve().parent.parent / "pcbroute.commit"
    commit = commit_file.read_text().strip() if commit_file.is_file() else None
    reasons = []
    if "time limit reached" in (log_text or ""):
        reasons.append("time limit reached (depends on machine speed)")
    if "--gpu-nowait" in argv:
        reasons.append("--gpu-nowait (GPU timing decides which search wins)")
    wiring = ""
    if ses_path.is_file():
        t = ses_path.read_text(encoding="utf-8", errors="replace")
        wiring = t[t.find("(network_out"):] if "(network_out" in t else ""
    return {"schema": "openhac.routing_run.v1", "backend": "pcbroute", "pcbroute_commit": commit,
            "argv": [Path(argv[0]).name, *argv[1:]], "summary": parse_pcbroute_summary(log_text),
            "elapsed_s": round(float(elapsed_s), 1), "reproducible": not reasons,
            "not_reproducible_because": reasons,
            "wiring_sha1": hashlib.sha1(wiring.encode()).hexdigest() if wiring else None}


def route_live_enabled() -> bool:
    """``OPENHAC_ROUTE_LIVE=1`` (or ``--route-live``): watch pcbroute route in a browser page."""
    return (os.environ.get("OPENHAC_ROUTE_LIVE") or "").strip().lower() in ("1", "true", "yes", "on")


def run_pcbroute(dsn_path: Path, ses_path: Path, *, binary: str | None = None,
                 time_limit_s: int | None = None, live: bool | None = None) -> dict:
    """Route *dsn_path* into *ses_path* with pcbroute. Returns the run record.

    Raises :class:`AutorouterFailedError` when pcbroute fails or writes no session. Exit code 2
    (its own exact clearance check found a violation) still imports: KiCad's DRC reports it.
    """
    binary = binary or pcbroute_binary()
    if not binary:
        raise FreeRoutingNotFoundError("pcbroute not found: run scripts/install_pcbroute.sh")
    if time_limit_s is None:
        time_limit_s = router_time_limit_s()
    live = route_live_enabled() if live is None else live
    ses_path.unlink(missing_ok=True)
    viewer = None
    events = None
    if live:
        from openhac.compiler.route_live import start_route_live

        events = dsn_path.with_suffix(".openhac-route-events.jsonl")
        viewer = start_route_live(binary, dsn_path, events)
    argv = pcbroute_argv(binary, dsn_path, ses_path, time_limit_s=time_limit_s, events_path=events)
    hard_kill = (time_limit_s + 300) if time_limit_s else None  # it stops itself at the limit
    logger.info("Starting pcbroute: %s", " ".join(argv))
    lines: list[str] = []
    t0 = time.monotonic()
    with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1) as proc:
        assert proc.stdout is not None

        def _pump() -> None:
            for raw in iter(proc.stdout.readline, ""):
                lines.append(raw)
                line = raw.rstrip()
                # per-connection "unrouted:" lines go to debug; summaries and phases to info
                if line:
                    logger.log(logging.DEBUG if line.lstrip().startswith("unrouted:") else logging.INFO,
                               "pcbroute: %s", line)

        reader = threading.Thread(target=_pump, daemon=True)
        reader.start()
        try:
            proc.wait(timeout=hard_kill)
        except subprocess.TimeoutExpired as e:
            proc.kill()
            proc.wait()
            reader.join(timeout=5)
            raise AutorouterFailedError(f"pcbroute ignored its time limit and was killed after {hard_kill}s") from e
        reader.join(timeout=30)
    elapsed = time.monotonic() - t0
    log_text = "".join(lines)
    rec = pcbroute_run_record(binary, argv, log_text, elapsed, ses_path)
    rec["exit_code"] = proc.returncode
    if viewer is not None:
        rec["live_url"] = viewer.url
    if proc.returncode not in (0, 2) or not ses_path.is_file():
        raise AutorouterFailedError(
            f"pcbroute exited with code {proc.returncode} after {elapsed:.1f}s:\n{_tail(log_text)}")
    s = rec.get("summary") or {}
    if proc.returncode == 2:
        logger.warning("pcbroute's own clearance check found violations; KiCad DRC will list them.")
    logger.info("pcbroute finished in %.1fs: %s of %s connections unrouted, %s violations.",
                elapsed, s.get("unrouted"), s.get("connections"), s.get("violations"))
    if not rec["reproducible"]:
        logger.warning("Routing not reproducible: %s", "; ".join(rec["not_reproducible_because"]))
    return rec


def run_freerouting(
    pcb_path: str,
    freerouting_jar_path: str | None = None,
    *,
    required_netclass_widths_mm: dict[str, float] | None = None,
    require_dsn_widths: bool | None = None,
    no_autoroute_nets: list[str] | None = None,
    router: str | None = None,
) -> str:
    """Run the autorouter (pcbroute or FreeRouting, see :func:`resolve_router`) on *pcb_path*.

    Args:
        pcb_path: Path to the .kicad_pcb file to route.
        freerouting_jar_path: Optional explicit path to the FreeRouting jar.
            Falls back to the FREEROUTING_JAR environment variable.
        required_netclass_widths_mm: Optional IPC class → min width (mm) to assert
            in the Specctra DSN before FreeRouting runs.
        require_dsn_widths: Override ``OPENHAC_REQUIRE_DSN_WIDTHS`` for hard-fail.
        no_autoroute_nets: PRO-002 locked nets — marked fixed in DSN and stripped
            from the PCB after SES import so FR still routes other nets.
        router: ``pcbroute``, ``freerouting`` or ``auto``; default ``OPENHAC_ROUTER``.

    Returns:
        ``\"freerouting\"`` or ``\"pcbroute\"`` on success (path label for PRO-003 manifest).

    Raises:
        FreeRoutingNotFoundError: Jar path cannot be resolved (DSN is still written first).
        AutorouterFailedError: DSN export, FreeRouting invocation, or SES import fails.
    """
    # --- 9.2: Export DSN (even if FreeRouting is missing), then resolve the router ---
    pcb = Path(pcb_path)
    dsn_path = pcb.with_suffix(".dsn")
    ses_path = pcb.with_suffix(".ses")
    blocked = [str(x).strip() for x in (no_autoroute_nets or []) if str(x).strip()]

    export_dsn_with_ipc_widths(
        pcb_path,
        required_netclass_widths_mm=required_netclass_widths_mm,
        require_dsn_widths=require_dsn_widths,
        no_autoroute_nets=blocked or None,
    )

    if resolve_router(router, freerouting_jar_path) == "pcbroute":
        rec = run_pcbroute(dsn_path, ses_path)
        try:
            (pcb.parent / f"{pcb.stem}.openhac-routing-run.json").write_text(
                json.dumps(rec, indent=2) + "\n", encoding="utf-8")
        except OSError as e:
            logger.debug("routing run record skipped: %s", e)
        _import_ses_and_strip(pcb, ses_path, blocked)
        return "pcbroute"

    backend_kind, backend_val = _resolve_freerouting_backend(freerouting_jar_path)

    # --- 9.3: Invoke FreeRouting with real-time stdout streaming ---
    if backend_kind == "jar":
        logger.info(
            "Starting FreeRouting%s: java -jar %s ...",
            " (GUI)" if _freerouting_gui_enabled() else " (headless)",
            backend_val,
        )
        cmd = _freerouting_argv("jar", backend_val, dsn_path, ses_path)
    elif backend_kind == "cli":
        cmd = _freerouting_argv("cli", backend_val, dsn_path, ses_path)
        logger.info("Starting FreeRouting via CLI: %s ...", " ".join(cmd or []))
    else:
        # User provided an argv template (JSON list or shlex tokens). No shell.
        cmd = _freerouting_argv("cmd_tpl", backend_val, dsn_path, ses_path)
        logger.info("Starting FreeRouting via OPENHAC_FREEROUTING_CMD: %s", " ".join(cmd or []))

    if cmd is not None:
        # Default timeout is 1800s (see ``_freerouting_subprocess_timeout``).
        # Set OPENHAC_FREEROUTING_TIMEOUT_S=unlimited for no wall-clock cap.
        timeout_s = _freerouting_subprocess_timeout()
        rc, out, err, dt, meta = _run_freerouting_subprocess(
            cmd,
            timeout_s=timeout_s,
            ses_path=ses_path,
            dsn_path=dsn_path,
        )
        if rc != 0:
            raise AutorouterFailedError(
                f"FreeRouting exited with code {rc} after {dt:.1f}s:\n{_tail(err or out)}"
            )
        logger.info("FreeRouting process finished in %.1fs (exit 0).", dt)
        _write_routing_run_record(pcb, backend_kind, backend_val, out + err, dt, meta or {}, ses_path)

    # --- 9.4: Verify SES and import ---
    if not ses_path.exists():
        logger.warning("No SES at %s; skipping import (the board stays unrouted).", ses_path)
        return "freerouting"

    _import_ses_and_strip(pcb, ses_path, blocked)
    return "freerouting"


def _import_ses_and_strip(pcb: Path, ses_path: Path, blocked: list[str]) -> None:
    """Import the session into the board, then take PRO-002 locked nets' copper back out."""
    logger.info(f"Importing SES {ses_path} into {pcb} ...")
    try:
        _import_specctra_ses(pcb, ses_path)
    except AutorouterFailedError:
        raise
    except Exception as e:
        raise AutorouterFailedError(f"Specctra SES import failed: {e}") from e

    if blocked:
        try:
            strip_pcb_copper_on_nets(str(pcb), blocked)
        except Exception as e:
            logger.warning("PRO-002 post-SES copper strip failed: %s", e)

    logger.info(f"Autorouting complete: {pcb}")
