"""Length matching meanders (FreeRouting does not length-match; RP2040 USB pair was 4+ mm apart)."""

from __future__ import annotations

import math

from openhac.compiler.length_tune import Obstacle, Seg, matched_groups, meander, plan_tuning


def _len(path):
    return sum(math.dist(a, b) for a, b in path)


def test_meander_adds_exactly_the_missing_length_and_keeps_the_ends():
    seg = Seg("USB_DP", 0, (0.0, 0.0), (20.0, 0.0), 0.2)
    path = meander(seg, 4.3, height=1.0, pitch=0.6, side=1)
    assert path[0][0] == (0.0, 0.0) and path[-1][1] == (20.0, 0.0)
    assert _len(path) == __import__("pytest").approx(20.0 + 4.3)


def test_meander_avoids_other_nets_and_uses_the_free_side():
    seg = Seg("USB_DP", 0, (0.0, 0.0), (20.0, 0.0), 0.2)
    above = Obstacle("GPIO1", 0, (0, 0, 0, 0), Seg("GPIO1", 0, (0.0, 0.8), (20.0, 0.8), 0.2))
    seg_, path = plan_tuning([seg], 2.0, [above], clearance=0.2)
    assert all(p[1] <= 0.0 + 1e-9 for a, b in path for p in (a, b))  # bumps went below, away from GPIO1


def test_no_room_means_no_meander():
    seg = Seg("USB_DP", 0, (0.0, 0.0), (0.6, 0.0), 0.2)  # too short for any bump
    assert plan_tuning([seg], 2.0, [], clearance=0.2) is None


def test_matched_groups_from_diff_pairs_and_intents():
    class B:
        _length_match_intents = [{"name": "qspi", "nets": ["SCK", "SD0"], "tolerance_mm": 1.0}]
        _diff_pairs = [{"name": "USB", "pos": "USB_DP", "neg": "USB_DM", "length_match_mm": 0.5}]

    assert matched_groups(B()) == [("qspi", ["SCK", "SD0"], 1.0), ("USB", ["USB_DP", "USB_DM"], 0.5)]


def test_diff_pair_length_match_becomes_a_drc_skew_rule(tmp_path):
    """declare_diff_pair(..., length_match_mm=) produced no rule: DRC could not check it."""
    from openhac.compiler.project_gen import write_kicad_custom_rules

    class B:
        _length_match_intents = []
        _diff_pairs = [{"name": "USB", "pos": "USB_DP", "neg": "USB_DM", "length_match_mm": 1.0}]

    path = write_kicad_custom_rules(tmp_path / "b.kicad_dru", net_classes={}, board=B())
    text = path.read_text()
    assert '(rule "OpenHaC_skew_USB"' in text and "(constraint skew (max 1.0mm) )" in text
    assert "A.NetName == 'USB_DP' || A.NetName == 'USB_DM'" in text
