"""PRO-020 / PRO-021: artwork_role + pose-delta report."""

from __future__ import annotations

import json
from pathlib import Path

from openhac.compiler.kicad_artwork import KicadArtworkOverlay, SchSymbolPose, apply_symbol_overlay
from openhac.compiler.placement_intent import (
    clear_pose_deltas,
    flush_pose_delta_report,
    record_pose_delta,
)
from openhac.core.board import Board
from openhac.core.module import Module
from openhac.schematic.util import artwork_role_field


class _Part:
    def __init__(self, ref: str, role: str | None = None):
        self.ref = ref
        self.fields: dict = {}
        if role:
            self.fields["OpenHaC_ArtworkRole"] = role


def test_module_set_artwork_role():
    m = Module("AnalogFront")
    p = _Part("U1")

    class _Wrap:
        part = p

    m.components.append(_Wrap())
    m.set_artwork_role("hand")
    assert m.artwork_role == "hand"
    assert p.fields.get("OpenHaC_ArtworkRole") == "hand"
    m.set_artwork_role("auto")
    assert p.fields.get("OpenHaC_ArtworkRole") == "auto"


def test_apply_symbol_overlay_skips_auto_keeps_hand():
    hand = _Part("U1", "hand")
    auto = _Part("U2", "auto")
    overlay = KicadArtworkOverlay(
        symbols={
            "U1": SchSymbolPose(ref="U1", x=10.0, y=20.0, rot=90.0),
            "U2": SchSymbolPose(ref="U2", x=30.0, y=40.0, rot=0.0),
        }
    )
    positions: dict = {hand: (0.0, 0.0), auto: (1.0, 1.0)}
    rotations: dict = {hand: 0.0, auto: 0.0}
    applied = apply_symbol_overlay(positions, rotations, [hand, auto], overlay)
    assert "U1" in applied
    assert "U2" not in applied
    assert positions[hand] == (10.0, 20.0)
    assert positions[auto] == (1.0, 1.0)


def test_pose_delta_report_lists_disagreeing_ref(tmp_path: Path):
    clear_pose_deltas()
    record_pose_delta(
        "R1",
        fresh_x=5.0,
        fresh_y=5.0,
        fresh_rot=0.0,
        overlay_x=12.0,
        overlay_y=8.0,
        overlay_rot=90.0,
        artwork_role="hand",
    )
    out = flush_pose_delta_report(tmp_path, "pose_demo")
    assert out is not None and out.is_file()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["schema"] == "openhac.pose_delta.v1"
    assert data["count"] == 1
    assert data["deltas"][0]["ref"] == "R1"
    assert abs(data["deltas"][0]["dx_mm"] - 7.0) < 1e-6


def test_board_set_artwork_role():
    b = Board(size_mm=(40, 40))
    m = Module("M0")
    b.add_module(m)
    b.set_artwork_role("hand", m)
    assert m.artwork_role == "hand"
    assert artwork_role_field(_Part("x")) == ""
