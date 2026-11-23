"""The rules a board is routed, scored and delivered with are one set."""

from __future__ import annotations

import json

from openhac.compiler.compile_pipeline import _project_rules_snapshot, _restore_project_rules
from openhac.compiler.kicad_rules import merge_kicad_dru
from openhac.compiler.pcb_physics import _via_geometry_mm_for_current, fab_via_floor
from openhac.compiler.project_gen import _ipc_class_tables
from openhac.core.board import Board

_WIDTH_RULE = '(rule "OpenHaC_width_Signal"\n\t(constraint track_width (min 0.25mm) )\n)\n'


def test_constraint_rules_are_merged_not_written_over(tmp_path):
    dru = tmp_path / "b.kicad_dru"
    dru.write_text("(version 1)\n\n" + _WIDTH_RULE)
    merge_kicad_dru(dru, "(version 1)\n# Generated automatically by x\n(rule \"keepout\")\n")
    merge_kicad_dru(dru, "(version 1)\n(rule \"keepout2\")\n")  # a re-run replaces its block
    text = dru.read_text()
    assert "OpenHaC_width_Signal" in text
    assert "keepout2" in text and '"keepout"' not in text
    assert text.count("(version 1)") == 1


def test_scoring_uses_compile_time_rules_not_pcbnew_defaults(tmp_path):
    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("")
    pro = tmp_path / "b.kicad_pro"
    pro.write_text(json.dumps({"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.25}}}}))
    (tmp_path / "b.kicad_dru").write_text("(version 1)\n" + _WIDTH_RULE)
    snap = _project_rules_snapshot(pcb)
    # What pcbnew's save after the SES import leaves behind:
    pro.write_text(json.dumps({"board": {"design_settings": {"rules": {"min_copper_edge_clearance": 0.5}}},
                               "net_settings": {"classes": []}}))
    (tmp_path / "b.kicad_dru").write_text("(version 1)\n")
    _restore_project_rules(pcb, snap)
    data = json.loads(pro.read_text())
    assert data["board"]["design_settings"]["rules"]["min_copper_edge_clearance"] == 0.25
    assert "net_settings" in data  # other sections pcbnew wrote are kept
    assert "OpenHaC_width_Signal" in (tmp_path / "b.kicad_dru").read_text()


def test_project_net_class_vias_match_the_pcb_sizing():
    board = Board(size_mm=(50.0, 40.0), strict=False)
    classes, _ = _ipc_class_tables(board)
    want = _via_geometry_mm_for_current(0.0, fab_via_floor(board))
    assert (classes["Default"]["via_diameter"], classes["Default"]["via_drill"]) == want


def test_simulate_numbers_parts_like_compile(monkeypatch):
    """`openhac simulate` used to skip grooming: U1 in the deck was a different part on the board."""
    import openhac.compiler.compile_pipeline as cp

    calls = []

    class _Stop(Exception):
        pass

    def fake_groom(board):
        calls.append(board)
        raise _Stop

    monkeypatch.setattr(cp, "groom_board_metadata", fake_groom)
    board = Board(size_mm=(50.0, 40.0), strict=False)
    try:
        board.simulate()
    except _Stop:
        pass
    assert calls == [board]
