"""Importing SKiDL opens ``<script>.erc`` / ``<script>.log`` in the working directory; native
designs must not pull it in just to ask whether a net is SKiDL's no-connect."""

from __future__ import annotations

import subprocess
import sys
import textwrap


def test_no_connect_checks_do_not_import_skidl(tmp_path):
    code = textwrap.dedent("""
        import sys, types
        from openhac.compiler.rule_check import _net_is_no_connect_rail, _pin_is_no_connect
        net = types.SimpleNamespace(name="SIG")
        assert _net_is_no_connect_rail(net, None) is False
        assert _net_is_no_connect_rail(types.SimpleNamespace(name="__NOCONNECT"), None) is True
        assert _pin_is_no_connect(types.SimpleNamespace(net=net)) is False
        assert "skidl" not in sys.modules
    """)
    r = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr[-2000:]
    assert not list(tmp_path.glob("*.erc")) and not list(tmp_path.glob("*.log"))
