"""Coupled pair pre-routing on synthetic boards; coupling judged by the SI check, not the planner."""

from __future__ import annotations

import math

import pytest

from openhac.compiler.pair_route import Obstacle, PadRef, PairPlan, offset_polyline, pick_ends, plan_pair, \
    seg_rect_distance
from openhac.compiler.power_mesh import Copper, Fill, Track
from openhac.compiler.si_check import SiInputs, analyze_si
from openhac.compiler.stackup import default_stackup

W, G, C = 0.3, 0.15, 0.2
BOUNDS = (0.0, 0.0, 60.0, 40.0)


def pad(ref, num, net, x, y, part, size=0.3):
    return PadRef(ref, num, net, (x, y), (x - size / 2, y - size / 2, x + size / 2, y + size / 2), part)


def ends(p_far=(50, 20.0), n_far=(50, 20.5)):
    a = (pad("U1", "1", "DP", 10, 20.0, (5, 20.25)), pad("U1", "2", "DN", 10, 20.5, (5, 20.25)))
    b = (pad("J1", "1", "DP", *p_far, (55, 20.25)), pad("J1", "2", "DN", *n_far, (55, 20.25)))
    return a, b


def obstacles_of(e, extra=()):
    return [Obstacle("F.Cu", q.rect, q.net, q.ref) for pair in e for q in pair] + list(extra)


def coupled(plan: PairPlan) -> dict:
    cu = Copper(tracks=[Track("DP", plan.layer, a, b, w) for (a, b), w in zip(zip(plan.p, plan.p[1:]), plan.widths(plan.p))]
                + [Track("DN", plan.layer, a, b, w) for (a, b), w in zip(zip(plan.n, plan.n[1:]), plan.widths(plan.n))],
                fills=[Fill("GND", "B.Cu", ((0, 0), (60, 0), (60, 40), (0, 40)))])
    cu.layers = ["F.Cu", "B.Cu"]
    inp = SiInputs(cu=cu, stackup=default_stackup(2), ground={"GND"}, power=set(), roles={"DP": "fast", "DN": "fast"},
                   pairs=[{"name": "X", "p": "DP", "n": "DN", "zdiff": 90.0, "length_match_mm": 1.0}], simulate=False)
    return analyze_si(inp)["pairs"][0]


def test_open_board_gives_a_straight_coupled_pair():
    plan = plan_pair(obstacles_of(ends()), BOUNDS, "F.Cu", ends(), width=W, gap=G, clearance=C)
    assert isinstance(plan, PairPlan), plan
    r = coupled(plan)
    assert r["coupled_pct"] > 90 and r["skew_mm"] < 0.2


def test_detour_round_an_obstacle_stays_coupled_and_clear():
    wall = [Obstacle("F.Cu", (28, 12, 32, 28), "OTHER")]
    plan = plan_pair(obstacles_of(ends(), wall), BOUNDS, "F.Cu", ends(), width=W, gap=G, clearance=C)
    assert isinstance(plan, PairPlan), plan
    for pts, widths in ((plan.p, plan.widths(plan.p)), (plan.n, plan.widths(plan.n))):
        for (a, b), w in zip(zip(pts, pts[1:]), widths):
            assert seg_rect_distance(a, b, wall[0].rect) >= C + w / 2 - 1e-3
    r = coupled(plan)
    assert r["coupled_pct"] > 80 and plan.length_p > 45  # went round
    assert r["skew_mm"] < 2 * (W + G) * 4  # bends cost at most a few (w + g)


def test_a_gap_wide_enough_for_one_track_but_not_the_pair_is_refused():
    # Two walls leave a 0.8 mm channel: one 0.3 mm track fits with 0.2 clearance, the pair does not.
    walls = [Obstacle("F.Cu", (25, 0, 35, 19.85), "A"), Obstacle("F.Cu", (25, 20.65, 35, 40), "B")]
    plan = plan_pair(obstacles_of(ends(), walls), BOUNDS, "F.Cu", ends(), width=W, gap=G, clearance=C)
    assert plan == "no coupled path between the two ends"


def test_legs_that_swap_sides_are_left_to_the_router():
    e = ends(p_far=(50, 20.5), n_far=(50, 20.0))
    plan = plan_pair(obstacles_of(e), BOUNDS, "F.Cu", e, width=W, gap=G, clearance=C)
    assert isinstance(plan, str) and "swap" in plan


def test_pick_ends_takes_the_two_side_by_side_places_farthest_apart():
    a, b = ends()
    mid = (pad("D1", "1", "DP", 30, 30, (30, 31)), pad("D1", "2", "DN", 30.5, 30, (30, 31)))
    e = pick_ends([a[0], mid[0], b[0]], [a[1], mid[1], b[1]], width=W, gap=G)
    assert e is not None and {e[0][0].ref, e[1][0].ref} == {"U1", "J1"}


def test_offset_of_a_right_angle_keeps_the_spacing():
    left = offset_polyline([(0, 0), (10, 0), (10, 10)], 1.0)
    assert left[1] == pytest.approx((9.0, 1.0))
    assert math.dist(left[0], (0, 1)) < 1e-9 and math.dist(left[2], (9, 10)) < 1e-9


def test_a_part_straight_in_front_of_the_pads_is_gone_round_not_through():
    """A capacitor 1.5 mm in front of the pair's pads (a decap at the next pin): the pair leaves
    at an angle and keeps its clearance from it."""
    cap = [Obstacle("F.Cu", (11.5, 19.6, 12.7, 20.9), "3V3", "C1")]
    plan = plan_pair(obstacles_of(ends(), cap), BOUNDS, "F.Cu", ends(), width=W, gap=G, clearance=C)
    assert isinstance(plan, PairPlan), plan
    for pts, widths in ((plan.p, plan.widths(plan.p)), (plan.n, plan.widths(plan.n))):
        for (a, b), w in zip(zip(pts, pts[1:]), widths):
            assert seg_rect_distance(a, b, cap[0].rect) >= C + w / 2 - 1e-3


def test_pads_boxed_in_by_another_part_are_refused():
    """The same part, but too close to leave the pads at all: refused, not routed through it."""
    cap = [Obstacle("F.Cu", (10.6, 18.0, 11.8, 22.5), "3V3", "C1")]
    plan = plan_pair(obstacles_of(ends(), cap), BOUNDS, "F.Cu", ends(), width=W, gap=G, clearance=C)
    assert plan == "no room to leave the pads as a pair"


def _legs_min_distance(centre, s):
    from openhac.compiler.pair_route import _seg_seg

    left, right = offset_polyline(centre, s), offset_polyline(centre, -s)
    return min(_seg_seg(a, b, c, d) for a, b in zip(left, left[1:]) for c, d in zip(right, right[1:]))


def test_a_chamfer_shorter_than_the_pair_is_folded_into_one_corner():
    from openhac.compiler.pair_route import collapse_short

    s = 0.2
    centre = [(0.0, 0.0), (10.0, 0.0), (10.1, 0.1), (10.1, 10.0)]  # 0.14 mm chamfer
    assert _legs_min_distance(centre, s) < 2 * s - 1e-3  # the inner leg turns inside out
    folded = collapse_short(centre, 2 * s + 0.1)
    assert folded == [(0.0, 0.0), pytest.approx((10.1, 0.0)), (10.1, 10.0)]
    assert _legs_min_distance(folded, s) >= 2 * s - 1e-6


def test_a_chamfer_long_enough_for_the_pair_is_kept():
    from openhac.compiler.pair_route import collapse_short

    centre = [(0.0, 0.0), (10.0, 0.0), (11.0, 1.0), (11.0, 10.0)]
    assert collapse_short(centre, 0.5) == centre
    assert _legs_min_distance(centre, 0.2) >= 0.4 - 1e-6


def test_ends_separated_by_a_wall_get_no_path():
    wall = [Obstacle("F.Cu", (29, -1, 31, 41), "OTHER")]  # edge to edge: no way round on this layer
    assert plan_pair(obstacles_of(ends(), wall), BOUNDS, "F.Cu", ends(), width=W, gap=G,
                     clearance=C) == "no coupled path between the two ends"


def test_an_electrically_short_pair_is_left_to_the_router():
    from openhac.compiler.pair_route import skip_reason

    assert "electrically short" in skip_reason({"critical": False})
    assert skip_reason({"critical": True}) is None  # counter-case: a long pair is pre-routed
    assert skip_reason({}) is None  # no judgement available: try


def test_a_plan_over_the_declared_length_match_is_not_locked_in():
    from openhac.compiler.pair_route import plan_verdict

    plan = PairPlan("F.Cu", [(0, 0), (10, 0)], [(0, 1), (11.5, 1)], 0.2, 0.2, stub_width=0.2)
    assert "1.50 mm skew" in plan_verdict(plan, {"length_match_mm": 1.0})
    assert plan_verdict(plan, {"length_match_mm": 2.0}) is None  # counter-case: within the match
    assert plan_verdict(plan, {}) is None
