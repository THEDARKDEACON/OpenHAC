"""L4-RTE-008: each FreeRouting run says whether it can be reproduced, and why not."""

from __future__ import annotations

from pathlib import Path

from openhac.compiler.autoroute_cli import routing_run_record

SES = '(session "b"\n  (routes\n    (network_out\n      (net "A" (wire (path F.Cu 2500 0 0 100 0)))\n    )\n  )\n)\n'


def _ses(tmp_path: Path) -> Path:
    p = tmp_path / "b.ses"
    p.write_text(SES)
    return p


def test_a_clean_2_2_run_is_reproducible_and_hashes_its_wiring(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENHAC_FREEROUTING_DISABLE_OPTIMIZER", raising=False)
    r = routing_run_record("jar", "/x/freerouting-2.2.4.jar", "routing done", 12.0, {}, _ses(tmp_path))
    assert r["reproducible"] and r["freerouting_version"] == "2.2.4" and r["wiring_sha1"]
    again = routing_run_record("jar", "/x/freerouting-2.2.4.jar", "", 30.0, {}, _ses(tmp_path))
    assert again["wiring_sha1"] == r["wiring_sha1"]


def test_timeout_plateau_optimizer_and_old_builds_are_named(tmp_path, monkeypatch):
    ses = _ses(tmp_path)
    assert "job timeout" in routing_run_record("jar", "freerouting-2.2.4.jar", "job completed with timeout: x", 1, {},
                                               ses)["not_reproducible_because"][0]
    assert "plateau" in routing_run_record("jar", "freerouting-2.2.4.jar", "", 1, {"plateau": True},
                                           ses)["not_reproducible_because"][0]
    assert "2.1.0" in routing_run_record("jar", "freerouting-2.1.0.jar", "", 1, {}, ses)["not_reproducible_because"][0]
    monkeypatch.setenv("OPENHAC_FREEROUTING_DISABLE_OPTIMIZER", "0")
    assert "optimizer" in routing_run_record("jar", "freerouting-2.2.4.jar", "", 1, {}, ses)["not_reproducible_because"][0]
