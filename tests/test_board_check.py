"""The compile says what state the board is in: shorts and missing connections, not "complete"."""

from __future__ import annotations

from types import SimpleNamespace

from openhac.compiler.board_check import closing_message, detail_lines, summarise


def _v(kind, *items, severity="error", text=""):
    return {"type": kind, "severity": severity, "description": text,
            "items": [{"description": i, "pos": {"x": 1.0, "y": 2.0}} for i in items]}


BAR = "Polygon [<no net>] of U4 on F.Cu"


def test_errors_at_one_crossing_are_one_short():
    s = summarise({"violations": [_v("shorting_items", BAR, f"Track [DI0] on F.Cu, length {n} mm") for n in (1, 2, 3)]})
    assert [(x["between"], x["errors"]) for x in s["shorts"]] == [(["DI0", "copper of U4"], 3)]
    assert closing_message(s) == (False, "Files written, but the board is NOT ready to make: 1 short.")


def test_a_track_across_a_net_tie_reported_as_zero_clearance_is_a_short():
    touching = _v("clearance", "Track [SIG] on F.Cu", BAR, text="Clearance violation (clearance 0.2000 mm; actual 0.0000 mm)")
    close = _v("clearance", "Track [SIG] on F.Cu", BAR, text="Clearance violation (clearance 0.2000 mm; actual 0.0005 mm)")
    s = summarise({"violations": [touching, close]})
    assert len(s["shorts"]) == 1 and s["other_errors"] == {"clearance": 1}


def test_missing_connections_are_counted_per_net():
    pads = [{"description": "Pad 1 [VBUS] of J1"}, {"description": "Pad 2 [VBUS] of U1"}]
    s = summarise({"unconnected_items": [{"items": pads}, {"items": pads}, {"items": [{"description": "Pad 3 [SCL] of U2"}]}]})
    assert s["unconnected"] == {"VBUS": 2, "SCL": 1}
    assert closing_message(s)[1].endswith("NOT ready to make: 3 missing connections.")
    assert detail_lines(s) == ["missing connections: VBUS (2), SCL"]
    # With --no-route an unrouted board is what was asked for: said once, not listed net by net.
    assert closing_message(s, routed=False)[1].endswith("NOT ready to make: not routed.")
    assert detail_lines(s, routed=False) == []


def test_clean_unchecked_and_absent_boards_read_differently():
    warning = _v("silk_overlap", "Text", severity="warning")
    assert closing_message(summarise({"violations": [warning]}))[0] is True
    assert closing_message(None) == (True, "Compilation complete.")
    ok, text = closing_message({"checked": False, "why": "kicad-cli did not produce a DRC report"})
    assert not ok and "NOT checked" in text
    assert closing_message(summarise({}), missing_parts=2) == (
        False, "Files written, but the board is NOT ready to make: 2 parts not placed.")


def test_a_count_at_kicads_limit_is_reported_as_a_minimum():
    many = {"violations": [_v("clearance", "Track [A]", "Zone [B]", text="actual 0.1 mm")] * 499 + [_v("track_width", "Track [A]")]}
    s = summarise(many)
    assert "at least 500 other DRC errors" in closing_message(s)[1]
    assert detail_lines(s)[0] == "other DRC errors: clearance 499 or more, track_width 1"
    few = summarise({"violations": many["violations"][1:]})
    assert ": 499 other DRC errors" in closing_message(few)[1] and "or more" not in detail_lines(few)[0]


def test_a_clean_high_voltage_board_still_asks_for_its_spacing_to_be_checked():
    ok, text = closing_message({**summarise({}), "high_voltage_v": 325.0})
    assert ok and "325 V" in text and "qualified engineer" in text
    assert "qualified engineer" not in closing_message(summarise({}))[1]


def test_phase_reports_without_failing_the_compile(tmp_path, monkeypatch):
    import openhac.compiler.length_tune as lt
    from openhac.compiler import compile_manifest, compile_pipeline as cp
    from openhac.compiler.post_report import write_compile_post_report

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text("(kicad_pcb)")
    monkeypatch.setattr(compile_manifest, "merge_constraint_rules", lambda *a: None)
    monkeypatch.setattr(lt, "_drc_json", lambda _p: {"violations": [_v("shorting_items", "Track [A]", "Track [B]")]})
    state = SimpleNamespace(skip_layout=False, pcb_path=str(pcb), project_name="b", output_dir=str(tmp_path),
                            board=SimpleNamespace(_last_autoroute_path="freerouting"), board_check={},
                            suppressed_errors=[], pcb_parity={})
    cp.phase_board_check(state)
    assert state.board._last_board_check["shorts"][0]["between"] == ["A", "B"]
    assert (tmp_path / "b.openhac-drc.json").is_file()
    text = open(write_compile_post_report(state)).read()
    assert "NOT ready to make: 1 short" in text and "short: A and B near (1.0, 2.0) mm" in text

    def broken(_p):
        raise OSError("no kicad-cli")

    monkeypatch.setattr(lt, "_drc_json", broken)
    cp.phase_board_check(state)  # a check that failed is not a pass
    assert state.board_check["checked"] is False and state.suppressed_errors


def test_board_check_runs_before_the_manifest_and_after_the_project_files():
    from openhac.compiler.compile_pipeline import COMPILE_PIPELINE_PHASE_NAMES as names

    assert names.index("phase_schematic") < names.index("phase_board_check") < names.index("phase_manifest")
