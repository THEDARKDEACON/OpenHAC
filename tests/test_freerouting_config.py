"""FreeRouting child config: pass limit, optimizer, GUI window (moved from test_astar_router)."""

from __future__ import annotations


def test_freerouting_child_env_sets_stop_pass_no(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_FREEROUTING_MAX_PASSES", "12")
    monkeypatch.delenv("OPENHAC_FREEROUTING_GUI", raising=False)
    from openhac.compiler.autoroute_cli import (
        _freerouting_argv,
        _freerouting_child_env,
        _prepare_freerouting_user_dir,
    )

    dsn = tmp_path / "board.dsn"
    dsn.write_text("dsn\n", encoding="utf-8")
    user = _prepare_freerouting_user_dir(dsn)
    env = _freerouting_child_env(user)
    assert env["FREEROUTING__ROUTER__STOP_PASS_NO"] == "12"
    assert env["FREEROUTING__ROUTER__MAX_PASSES"] == "12"
    assert env["FREEROUTING__ROUTER__OPTIMIZER__ENABLED"] == "false"
    cfg = (user / "freerouting.json").read_text(encoding="utf-8")
    assert '"max_passes": 12' in cfg
    argv = _freerouting_argv("jar", "/opt/fr.jar", dsn, tmp_path / "board.ses")
    assert any(str(a).startswith("--user_data_path=") for a in argv)
    assert "--gui.enabled=false" in argv
    assert env["FREEROUTING__GUI__ENABLED"] == "false"


def test_freerouting_gui_env_enables_window(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENHAC_FREEROUTING_GUI", "1")
    monkeypatch.delenv("OPENHAC_FREEROUTING_TIMEOUT_S", raising=False)
    from openhac.compiler.autoroute_cli import (
        _freerouting_argv,
        _freerouting_child_env,
        _freerouting_subprocess_timeout,
        _prepare_freerouting_user_dir,
    )

    dsn = tmp_path / "board.dsn"
    dsn.write_text("dsn\n", encoding="utf-8")
    user = _prepare_freerouting_user_dir(dsn)
    env = _freerouting_child_env(user)
    argv = _freerouting_argv("jar", "/opt/fr.jar", dsn, tmp_path / "board.ses")
    assert "--gui.enabled=true" in argv
    assert env["FREEROUTING__GUI__ENABLED"] == "true"
    cfg = (user / "freerouting.json").read_text(encoding="utf-8")
    import json as _json

    assert _json.loads(cfg)["gui"]["enabled"] is True
    assert _freerouting_subprocess_timeout() is None
