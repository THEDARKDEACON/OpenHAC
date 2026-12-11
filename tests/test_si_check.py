"""Signal-integrity check on synthetic copper: each planted defect is found, and its clean
counterpart is not (no KiCad needed)."""

from __future__ import annotations

import pytest

from openhac.compiler.power_mesh import Copper, Fill, Pad, Track, Via
from openhac.compiler.si_check import SiInputs, analyze_si
from openhac.compiler.stackup import default_stackup

L2 = ["F.Cu", "B.Cu"]


def _rect(net, layer, x0, y0, x1, y1):
    return Fill(net, layer, ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


def _inp(cu, roles, *, pairs=(), stack=None, ground=("GND",), outline=None, connectors=(), protection=None):
    cu.layers = L2
    return SiInputs(cu=cu, stackup=stack or default_stackup(2), ground=set(ground), power=set(), roles=roles,
                    pairs=list(pairs), outline=outline, connectors=set(connectors), protection=protection or {})


def test_track_over_a_full_ground_plane_has_its_return_path():
    cu = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2)], fills=[_rect("GND", "B.Cu", 0, 0, 50, 20)])
    r = analyze_si(_inp(cu, {"CLK": "clock"}))["return_path"]["CLK"]
    assert r["over_plane_pct"] == pytest.approx(100.0) and r["state"] == "pass"


def test_fast_net_over_a_gap_in_the_plane_fails():
    # The plane is cut 10 mm wide under the clock: 10 mm unreferenced is long for a 1 ns edge.
    cu = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2)],
                fills=[_rect("GND", "B.Cu", 0, 0, 20, 20), _rect("GND", "B.Cu", 30, 0, 50, 20)])
    r = analyze_si(_inp(cu, {"CLK": "clock"}))["return_path"]["CLK"]
    assert r["longest_unreferenced_mm"] == pytest.approx(10.0, abs=0.3)
    assert r["state"] == "fail"


def test_the_same_gap_under_a_slow_net_is_not_a_failure():
    cu = Copper(tracks=[Track("LED", "F.Cu", (5, 10), (45, 10), 0.2)],
                fills=[_rect("GND", "B.Cu", 0, 0, 20, 20), _rect("GND", "B.Cu", 30, 0, 50, 20)])
    r = analyze_si(_inp(cu, {"LED": "digital"}))["return_path"]["LED"]
    assert r["state"] == "pass" and r["longest_unreferenced_mm"] > 9


def test_crossing_from_ground_to_a_power_plane_is_a_split():
    cu = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2)],
                fills=[_rect("GND", "B.Cu", 0, 0, 25, 20), _rect("3V3", "B.Cu", 25.1, 0, 50, 20)])
    inp = _inp(cu, {"CLK": "clock"})
    inp.power = {"3V3"}
    r = analyze_si(inp)["return_path"]["CLK"]
    assert r["splits_crossed"] == ["3V3/GND"] and r["state"] == "fail"


def test_layer_change_without_a_ground_via_is_flagged_and_with_one_is_not():
    tracks = [Track("CLK", "F.Cu", (5, 10), (25, 10), 0.2), Track("CLK", "B.Cu", (25, 10), (45, 10), 0.2)]
    fills = [_rect("GND", "B.Cu", 0, 0, 50, 8), _rect("GND", "F.Cu", 0, 12, 50, 20)]
    via = Via("CLK", (25, 10), 0.3, 0.6, tuple(L2))
    bad = analyze_si(_inp(Copper(tracks=list(tracks), vias=[via], fills=list(fills)), {"CLK": "clock"}))
    assert "without a ground via" in " ".join(bad["return_path"]["CLK"]["notes"])
    good = analyze_si(_inp(Copper(tracks=list(tracks), vias=[via, Via("GND", (26, 11.5), 0.3, 0.6, tuple(L2))],
                                  fills=list(fills)), {"CLK": "clock"}))
    assert not any("ground via" in n for n in good["return_path"]["CLK"]["notes"])


def _pair(w, gap, length=60.0, y=10.0, layer="F.Cu"):
    c = gap / 2 + w / 2
    return [Track("DP", layer, (5, y - c), (5 + length, y - c), w), Track("DN", layer, (5, y + c), (5 + length, y + c), w)]


def test_a_pair_sized_for_its_stackup_passes_and_a_thin_one_fails():
    st = default_stackup(4)
    pr = {"name": "USB", "p": "DP", "n": "DN", "zdiff": 90.0, "length_match_mm": 0.5, "standard": "usb2-hs"}
    plane = [_rect("GND", "In1.Cu", 0, 0, 80, 20)]
    # 0.2 mm prepreg, er 4.4: about 0.30 mm / 0.15 mm gives ~90 ohm differential.
    cu = Copper(tracks=_pair(0.30, 0.15), fills=list(plane))
    cu.layers = st.copper
    good = analyze_si(SiInputs(cu=cu, stackup=st, ground={"GND"}, power=set(), roles={"DP": "fast", "DN": "fast"},
                               pairs=[pr]))["pairs"][0]
    assert good["coupled_pct"] > 95 and 80 < good["zdiff_avg_ohm"] < 100 and good["state"] == "pass", good
    cu2 = Copper(tracks=_pair(0.10, 0.40), fills=list(plane))
    cu2.layers = st.copper
    thin = analyze_si(SiInputs(cu=cu2, stackup=st, ground={"GND"}, power=set(), roles={"DP": "fast", "DN": "fast"},
                               pairs=[pr]))["pairs"][0]
    assert thin["zdiff_avg_ohm"] > 120 and thin["state"] == "fail"


def test_the_same_mismatch_is_not_judged_on_a_short_slow_line():
    pr = {"name": "CAN", "p": "DP", "n": "DN", "zdiff": 120.0, "length_match_mm": None, "standard": "can"}
    cu = Copper(tracks=_pair(0.2, 0.2, length=20), fills=[_rect("GND", "B.Cu", 0, 0, 40, 20)])
    r = analyze_si(_inp(cu, {"DP": "fast", "DN": "fast"}, pairs=[pr]))["pairs"][0]
    assert r["electrically_long"] is False and r["state"] == "pass"
    assert any("impedance not critical" in n for n in r["notes"])


def test_pair_length_mismatch_fails():
    t = _pair(0.3, 0.15)
    t[1] = Track("DN", "F.Cu", t[1].a, (t[1].b[0] - 3, t[1].b[1]), 0.3)
    pr = {"name": "P", "p": "DP", "n": "DN", "zdiff": 90.0, "length_match_mm": 0.5, "standard": "usb2-fs"}
    r = analyze_si(_inp(Copper(tracks=t, fills=[_rect("GND", "B.Cu", 0, 0, 80, 20)]), {}, pairs=[pr]))["pairs"][0]
    assert r["skew_mm"] == pytest.approx(3.0) and r["state"] == "fail"


def test_clock_beside_a_crystal_line_fails_and_moving_it_away_passes():
    near = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2), Track("XIN", "F.Cu", (5, 10.4), (45, 10.4), 0.2)],
                  fills=[_rect("GND", "B.Cu", 0, 0, 50, 20)])
    rep = analyze_si(_inp(near, {"CLK": "clock", "XIN": "crystal"}))
    row = [r for r in rep["crosstalk"] if r["aggressor"] == "CLK"][0]
    assert row["victim_role"] == "crystal" and row["state"] == "fail" and rep["state"] == "fail"
    far = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2), Track("XIN", "F.Cu", (5, 13), (45, 13), 0.2)],
                 fills=[_rect("GND", "B.Cu", 0, 0, 50, 20)])
    assert not [r for r in analyze_si(_inp(far, {"CLK": "clock", "XIN": "crystal"}))["crosstalk"] if r["state"] == "fail"]


def test_crosstalk_grows_with_coupled_length_and_falls_with_gap():
    def noise(length, gap):
        cu = Copper(tracks=[Track("A", "F.Cu", (0, 10), (length, 10), 0.2),
                            Track("B", "F.Cu", (0, 10.2 + gap), (length, 10.2 + gap), 0.2)],
                    fills=[_rect("GND", "B.Cu", -5, 0, 200, 20)])
        rows = [r for r in analyze_si(_inp(cu, {"A": "fast", "B": "digital"}))["crosstalk"] if r["aggressor"] == "A"]
        return max(rows[0]["next_mv"], rows[0]["fext_mv"]) if rows else 0.0

    assert noise(5, 0.2) < noise(20, 0.2)
    assert noise(20, 0.6) < noise(20, 0.2)


def test_unprotected_connector_pin_is_listed_and_a_tvs_clears_it():
    pads = [Pad("J1", "1", "SIG", (1, 1), (0.5, 0.5, 1.5, 1.5), ("F.Cu",)),
            Pad("U1", "3", "SIG", (9, 1), (8.5, 0.5, 9.5, 1.5), ("F.Cu",))]
    cu = Copper(pads=list(pads), tracks=[Track("SIG", "F.Cu", (1, 1), (9, 1), 0.2)])
    rep = analyze_si(_inp(cu, {"SIG": "digital"}, connectors={"J1"}))
    assert [u["net"] for u in rep["emc"]["unprotected_connector_pins"]] == ["SIG"]
    cu2 = Copper(pads=pads + [Pad("D1", "1", "SIG", (5, 1), (4.5, 0.5, 5.5, 1.5), ("F.Cu",))],
                 tracks=[Track("SIG", "F.Cu", (1, 1), (9, 1), 0.2)])
    rep2 = analyze_si(_inp(cu2, {"SIG": "digital"}, connectors={"J1"}, protection={"D1": "tvs/esd"}))
    assert rep2["emc"]["unprotected_connector_pins"] == []


def test_fast_net_near_the_board_edge_is_listed():
    outline = _rect("", "Edge.Cuts", 0, 0, 50, 20)
    cu = Copper(tracks=[Track("CLK", "F.Cu", (5, 0.8), (45, 0.8), 0.2)], fills=[_rect("GND", "B.Cu", 0, 0, 50, 20)])
    rep = analyze_si(_inp(cu, {"CLK": "clock"}, outline=outline))
    assert rep["emc"]["near_edge"][0]["net"] == "CLK"
    cu2 = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2)], fills=[_rect("GND", "B.Cu", 0, 0, 50, 20)])
    assert analyze_si(_inp(cu2, {"CLK": "clock"}, outline=outline))["emc"]["near_edge"] == []


def test_result_is_unchanged_by_renaming_and_rotating():
    def board(rot, names):
        def R(p):
            return (p[0], p[1]) if not rot else (-p[1], p[0])
        a, b = names
        cu = Copper(tracks=[Track(a, "F.Cu", R((5, 10)), R((45, 10)), 0.2), Track(b, "F.Cu", R((5, 10.4)), R((45, 10.4)), 0.2)],
                    fills=[Fill("GND", "B.Cu", tuple(R(q) for q in ((0, 0), (50, 0), (50, 20), (0, 20))))])
        rep = analyze_si(_inp(cu, {a: "clock", b: "crystal"}))
        return sorted((r["next_mv"], r["fext_mv"], r["state"]) for r in rep["crosstalk"]), \
            sorted(r["over_plane_pct"] for r in rep["return_path"].values())

    assert board(False, ("CLK", "XIN")) == board(True, ("NET_7", "NET_2"))


def test_a_hole_narrower_than_the_return_spread_is_not_a_slot_but_on_a_thin_dielectric_it_is():
    fills2 = [_rect("GND", "B.Cu", 0, 0, 24, 20), _rect("GND", "B.Cu", 26, 0, 50, 20)]  # 2 mm hole, h = 1.51 mm
    cu = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2)], fills=fills2)
    assert analyze_si(_inp(cu, {"CLK": "clock"}))["return_path"]["CLK"]["slots_crossed_mm"] == []
    st = default_stackup(4)  # h = 0.2 mm under the top layer
    cu4 = Copper(tracks=[Track("CLK", "F.Cu", (5, 10), (45, 10), 0.2)],
                 fills=[_rect("GND", "In1.Cu", 0, 0, 24, 20), _rect("GND", "In1.Cu", 26, 0, 50, 20)])
    cu4.layers = st.copper
    r = analyze_si(SiInputs(cu=cu4, stackup=st, ground={"GND"}, power=set(), roles={"CLK": "clock"}))
    assert r["return_path"]["CLK"]["state"] == "fail" and r["return_path"]["CLK"]["slots_crossed_mm"]


def _p2p_board(length, *, series=None):
    """Driver U1.1 to receiver U2.1 over one track over a full plane; optional series R near U1."""
    pads = [Pad("U1", "1", "A", (0, 10), (-0.3, 9.7, 0.3, 10.3), ("F.Cu",)),
            Pad("U2", "1", "B" if series else "A", (length, 10), (length - 0.3, 9.7, length + 0.3, 10.3), ("F.Cu",))]
    tracks = []
    if series:
        pads += [Pad("R1", "1", "A", (2, 10), (1.7, 9.7, 2.3, 10.3), ("F.Cu",)),
                 Pad("R1", "2", "B", (3, 10), (2.7, 9.7, 3.3, 10.3), ("F.Cu",))]
        tracks += [Track("A", "F.Cu", (0, 10), (2, 10), 0.2), Track("B", "F.Cu", (3, 10), (length, 10), 0.2)]
    else:
        tracks.append(Track("A", "F.Cu", (0, 10), (length, 10), 0.2))
    return Copper(pads=pads, tracks=tracks, fills=[_rect("GND", "B.Cu", -5, 0, length + 5, 20)])


@pytest.mark.skipif(__import__("shutil").which("ngspice") is None, reason="ngspice not installed")
def test_waveform_follows_the_routed_path_through_a_series_resistor_and_it_damps_overshoot():
    roles = {"A": "clock", "B": "clock"}
    bare = analyze_si(_with(_inp(_p2p_board(150), roles), drivers={"A": ("U1", "1")}))
    w = bare["waveforms"]["nets"]["A"]
    assert w["path"]["to"] == "U2/1" and w["step"]["overshoot_pct"] > 15 and w["state"] == "warn"
    damped = analyze_si(_with(_inp(_p2p_board(150, series=True), roles), drivers={"A": ("U1", "1")},
                              series_r={"R1": 33.0}))
    wd = damped["waveforms"]["nets"]["A"]
    assert wd["path"]["series_r"] == ["R1"] and "B" not in damped["waveforms"]["nets"]
    # About 139 ohm line: first arrival 2Z/(Z+Rs) - 1 = 64 % with 30 ohm, 38 % with 30 + 33 ohm.
    assert w["step"]["overshoot_pct"] == pytest.approx(64, abs=6)
    assert wd["step"]["overshoot_pct"] == pytest.approx(38, abs=6)


def _with(inp, **kw):
    for k, v in kw.items():
        setattr(inp, k, v)
    return inp
