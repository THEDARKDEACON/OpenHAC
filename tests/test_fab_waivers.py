"""FAB-060 / FAB-062 fabrication waiver and CLI conflict tests."""

from __future__ import annotations

import argparse
from argparse import Namespace
from pathlib import Path

import pytest

from openhac.compiler.compile_pipeline import CompileState, phase_routing_metrics
from openhac.core.base import OpenHaCError
from openhac.core.board import Board


def test_board_waive_api() -> None:
    b = Board((10, 10), compile_goal="handoff", strict=False)
    assert b.has_waiver("FAB-021") is False
    b.waive("FAB-021", reason="intentional NC net", nets=["NC1"])
    assert b.has_waiver("FAB-021") is True
    assert b._waivers[0]["reason"] == "intentional NC net"
    assert b._waivers[0]["nets"] == ["NC1"]
    with pytest.raises(ValueError, match="reason"):
        b.waive("FAB-061", reason="")
    with pytest.raises(ValueError, match="rule_id"):
        b.waive("", reason="x")


def test_allow_unrouted_without_waiver_fails(monkeypatch, tmp_path: Path) -> None:
    b = Board(
        (10, 10),
        compile_goal="fabrication",
        strict=False,
        quality_gates={"allow_unrouted_nets": True, "min_track_count": 0, "max_via_count": 999},
    )
    state = CompileState(
        board=b,
        project_name="t",
        generate_bom=False,
        auto_route=True,
        export_schematic=False,
        allow_risky_part_lookups=False,
        kicad_sch_erc=False,
        kicad_sch_erc_format="report",
        source_script_path=None,
        output_dir=str(tmp_path),
        release_zip_path=None,
    )
    Path(state.pcb_path).write_text("dummy", encoding="utf-8")

    import openhac.compiler.pcb_metrics as pm

    monkeypatch.setattr(
        pm,
        "compute_pcb_metrics",
        lambda *_a, **_k: {
            "track_count": 10,
            "via_count": 0,
            "unrouted_net_count": 2,
        },
    )
    with pytest.raises(OpenHaCError, match="FAB-021"):
        phase_routing_metrics(state)


def test_allow_unrouted_with_board_waiver_passes(monkeypatch, tmp_path: Path) -> None:
    b = Board(
        (10, 10),
        compile_goal="fabrication",
        strict=False,
        quality_gates={"allow_unrouted_nets": True, "min_track_count": 0, "max_via_count": 999},
    )
    b.waive("FAB-021", reason="fixture open net")
    state = CompileState(
        board=b,
        project_name="t",
        generate_bom=False,
        auto_route=True,
        export_schematic=False,
        allow_risky_part_lookups=False,
        kicad_sch_erc=False,
        kicad_sch_erc_format="report",
        source_script_path=None,
        output_dir=str(tmp_path),
        release_zip_path=None,
    )
    Path(state.pcb_path).write_text("dummy", encoding="utf-8")

    import openhac.compiler.pcb_metrics as pm

    monkeypatch.setattr(
        pm,
        "compute_pcb_metrics",
        lambda *_a, **_k: {
            "track_count": 10,
            "via_count": 0,
            "unrouted_net_count": 1,
        },
    )
    phase_routing_metrics(state)
    assert any(w.get("rule_id") == "FAB-021" for w in state.used_waivers)


def test_production_plus_handoff_raises(tmp_path: Path, monkeypatch) -> None:
    from openhac import cli

    design_py = tmp_path / "design.py"
    design_py.write_text(
        "from openhac.core.board import Board\n"
        "board = Board(size_mm=(10.0, 10.0))\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(Board, "compile", lambda self, **kwargs: None, raising=True)
    monkeypatch.delenv("OPENHAC_ALLOW_NETWORK", raising=False)

    args = Namespace(
        script=str(design_py),
        name="t",
        no_route=True,
        skip_layout=True,
        no_schematic=True,
        allow_risky_parts=False,
        allow_network=False,
        kicad_erc=False,
        strict_kicad=False,
        strict_jit=False,
        production=True,
        compile_goal="handoff",
        require_verified_parts=False,
        release_tag=None,
        build_profile=None,
        bom_profile=None,
        kicad_erc_json=False,
        zip_release=False,
        zip_release_path=None,
        output_dir=None,
        manifest_sha256_sidecar=False,
        deterministic=False,
        db_path=None,
        kicad_symbol_dirs=None,
        kicad_symbol_dir=None,
        kicad_footprint_dir=None,
        freerouting_gui=False,
        no_freerouting_gui=False,
        schematic_signoff=False,
        spice_signoff=False,
        hierarchical_schematic=False,
        target_kicad=None,
        bbox_padding_mm=0.5,
        module_gap_mm=None,
        pre_enrich_json=None,
        auto_enrich_board=False,
        keep_kicad_artwork=False,
        regenerate_artwork=False,
        placement_intent=False,
        require_lock=False,
        lock_file=None,
        require_testpoints=False,
        variant=None,
        strict_footprint_pads=False,
        catalog_overlay=None,
        sync_jlc_before=False,
        webview=False,
        schematic_strict=False,
    )
    with pytest.raises(OpenHaCError, match="FAB-060"):
        cli.cmd_compile(args)


def test_cli_parse_production_and_handoff_namespace() -> None:
    """Argparse accepts --production with --compile-goal handoff; FAB-060 is cmd_compile's job."""
    parser = argparse.ArgumentParser(prog="openhac")
    sub = parser.add_subparsers(dest="command", required=True)
    p_compile = sub.add_parser("compile")
    p_compile.add_argument("script")
    p_compile.add_argument(
        "--compile-goal",
        default=None,
        choices=("handoff", "fabrication"),
    )
    p_compile.add_argument(
        "--production",
        "--strict",
        action="store_true",
        dest="production",
    )
    ns = parser.parse_args(["compile", "board.py", "--production", "--compile-goal", "handoff"])
    assert ns.production is True
    assert ns.compile_goal == "handoff"
