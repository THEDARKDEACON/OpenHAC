"""Pin-aware PCB placement refinement, on a fake board (no KiCad needed)."""

from __future__ import annotations

import math

from openhac.compiler.pin_affinity import Plan, _side_normal, refine_pin_affinity


class FakeBoard:
    """Footprints as local pad offsets + half-size; rotation is CCW in degrees, y down."""

    def __init__(self):
        self.parts: dict[str, dict] = {}

    def add(self, ref, x, y, hw, hh, pads):
        self.parts[ref] = {"x": x, "y": y, "rot": 0.0, "hw": hw, "hh": hh, "pads": pads}

    @staticmethod
    def _rot(dx, dy, deg):
        r = math.radians(deg)
        return dx * math.cos(r) + dy * math.sin(r), -dx * math.sin(r) + dy * math.cos(r)

    def refs(self):
        return list(self.parts)

    def pads(self, ref):
        p = self.parts[ref]
        out = []
        for num, net, dx, dy in p["pads"]:
            rx, ry = self._rot(dx, dy, p["rot"])
            out.append((num, net, p["x"] + rx, p["y"] + ry))
        return out

    def rect(self, ref):
        p = self.parts[ref]
        hw, hh = (p["hw"], p["hh"]) if p["rot"] % 180 == 0 else (p["hh"], p["hw"])
        return (p["x"] - hw, p["y"] - hh, p["x"] + hw, p["y"] + hh)

    def pose(self, ref):
        p = self.parts[ref]
        return p["x"], p["y"], p["rot"]

    def set_pose(self, ref, x, y, rot):
        p = self.parts[ref]
        p["x"], p["y"], p["rot"] = x, y, rot % 360


def _qfn(board, ref="U1", x=50.0, y=50.0):
    # 7 mm package: VDD on the left (pins 1, 2), GND exposed pad, XIN/XOUT on the right,
    # a signal on top.
    board.add(ref, x, y, 3.5, 3.5, [
        ("1", "3V3", -3.0, -1.0), ("2", "3V3", -3.0, 1.0), ("3", "XIN", 3.0, -0.5),
        ("4", "XOUT", 3.0, 0.5), ("5", "SDA", 0.0, -3.0), ("57", "GND", 0.0, 0.0),
    ])


def _cap(board, ref, x, y, net1, net2):
    board.add(ref, x, y, 0.8, 0.4, [("1", net1, -0.75, 0.0), ("2", net2, 0.75, 0.0)])


def _dist_to_pad(board, ref, net, ic, ic_net):
    a = next(p for p in board.pads(ref) if p[1] == net)
    b = min((p for p in board.pads(ic) if p[1] == ic_net), key=lambda p: math.dist(a[2:], p[2:]))
    return math.dist(a[2:], b[2:])


def _no_overlaps(board, gap):
    refs = board.refs()
    for i, a in enumerate(refs):
        ra = board.rect(a)
        for b in refs[i + 1:]:
            rb = board.rect(b)
            assert not (ra[0] < rb[2] + gap - 1e-9 and rb[0] < ra[2] + gap - 1e-9
                        and ra[1] < rb[3] + gap - 1e-9 and rb[1] < ra[3] + gap - 1e-9), (a, b)


def test_side_normal():
    r = (0.0, 0.0, 10.0, 10.0)
    assert _side_normal(r, 0.5, 5.0) == (-1, 0)
    assert _side_normal(r, 9.5, 5.0) == (1, 0)
    assert _side_normal(r, 5.0, 0.2) == (0, -1)
    assert _side_normal(r, 5.0, 9.9) == (0, 1)


def test_decaps_land_beside_their_supply_pins_rail_pad_first():
    b = FakeBoard()
    _qfn(b)
    _cap(b, "C1", 10.0, 10.0, "GND", "3V3")  # far away, rail on pad 2
    _cap(b, "C2", 12.0, 10.0, "3V3", "GND")
    plan = Plan(decaps={"C1": ("U1", "3V3", 100e-9), "C2": ("U1", "3V3", 100e-9)},
                movable={"C1", "C2"}, power_nets={"3V3", "GND"})
    stats = refine_pin_affinity(b, plan, gap=0.5)
    assert stats["decaps"] == 2
    for c in ("C1", "C2"):
        x, _y, _r = b.pose(c)
        assert x < 50.0 - 3.5  # left side, where the VDD pins are
        assert _dist_to_pad(b, c, "3V3", "U1", "3V3") < 2.5
        rail = next(p for p in b.pads(c) if p[1] == "3V3")
        gnd = next(p for p in b.pads(c) if p[1] == "GND")
        assert rail[2] > gnd[2]  # rail pad faces the IC
    _no_overlaps(b, 0.5)


def test_crystal_then_its_load_caps_and_a_pullup():
    b = FakeBoard()
    _qfn(b)
    b.add("Y1", 0.0, 0.0, 1.6, 1.25, [("1", "XIN", -1.1, 0.8), ("2", "GND", 1.1, 0.8),
                                      ("3", "XOUT", 1.1, -0.8), ("4", "GND", -1.1, -0.8)])
    _cap(b, "C3", 5.0, 0.0, "XIN", "GND")
    b.add("R1", 8.0, 0.0, 0.9, 0.5, [("1", "3V3", -0.9, 0.0), ("2", "SDA", 0.9, 0.0)])
    b.add("J1", 80.0, 80.0, 2.0, 2.0, [("1", "X", 0.0, 0.0)])  # board extends right and down
    plan = Plan(crystals={"Y1"}, movable={"C3", "R1"}, power_nets={"3V3", "GND"})
    stats = refine_pin_affinity(b, plan, gap=0.5)
    assert stats["crystals"] == 1 and stats["passives"] == 2
    yx, _yy, _ = b.pose("Y1")
    assert yx > 50.0 + 3.5  # right side, at XIN/XOUT
    # The load cap anchors on the crystal (fewest pads), not on the 6-pad IC.
    # (The XIN pad faces the IC; the gap there is too narrow, so the cap goes just round it.)
    assert _dist_to_pad(b, "C3", "XIN", "Y1", "XIN") < 4.5
    # The pull-up sits on the SDA pin (top edge of U1).
    assert b.pose("R1")[1] < 50.0 - 3.5 and _dist_to_pad(b, "R1", "SDA", "U1", "SDA") < 2.5
    _no_overlaps(b, 0.5)


def test_frozen_and_non_movable_parts_stay_put():
    b = FakeBoard()
    _qfn(b)
    _cap(b, "C1", 10.0, 10.0, "3V3", "GND")
    b.add("SW1", 20.0, 20.0, 3.0, 3.0, [("1", "SDA", -2.0, 0.0), ("2", "GND", 2.0, 0.0)])
    plan = Plan(decaps={"C1": ("U1", "3V3", 1e-7)}, movable={"C1"}, power_nets={"3V3", "GND"}, frozen={"C1"})
    refine_pin_affinity(b, plan)
    assert b.pose("C1")[:2] == (10.0, 10.0)
    assert b.pose("SW1")[:2] == (20.0, 20.0)  # switch: not a movable family


def test_refinement_never_grows_the_board_or_breaks_a_chain():
    b = FakeBoard()
    _qfn(b, x=10.0, y=10.0)
    # Pull-up's IC pin (SDA, top edge) is at the board's top edge: no room above inside the extent.
    b.add("R1", 20.0, 20.0, 0.9, 0.5, [("1", "3V3", -0.9, 0.0), ("2", "SDA", 0.9, 0.0)])
    # LED resistor: IC pin XIN on one side, LED on the other; the LED does not move.
    b.add("R2", 22.0, 14.0, 0.9, 0.5, [("1", "XIN", -0.9, 0.0), ("2", "LED_A", 0.9, 0.0)])
    b.add("D1", 25.0, 14.0, 0.9, 0.5, [("1", "LED_A", -0.9, 0.0), ("2", "GND", 0.9, 0.0)])
    before = {r: b.rect(r) for r in b.refs()}
    ext = (min(r[0] for r in before.values()), min(r[1] for r in before.values()),
           max(r[2] for r in before.values()), max(r[3] for r in before.values()))
    plan = Plan(movable={"R1", "R2"}, power_nets={"3V3", "GND"})
    refine_pin_affinity(b, plan)
    for r in b.refs():
        x0, y0, x1, y1 = b.rect(r)
        assert x0 >= ext[0] - 1e-6 and y0 >= ext[1] - 1e-6 and x1 <= ext[2] + 1e-6 and y1 <= ext[3] + 1e-6, r
    assert b.pose("R2")[:2] == (22.0, 14.0)  # stays with its LED


def test_ic_on_the_board_edge_gets_its_part_on_an_inner_side():
    b = FakeBoard()
    _qfn(b, x=10.0, y=10.0)
    _cap(b, "C1", 40.0, 40.0, "3V3", "GND")  # VDD pins face left, but the IC is on the left edge
    plan = Plan(decaps={"C1": ("U1", "3V3", 1e-7)}, movable={"C1"}, power_nets={"3V3", "GND"})
    assert refine_pin_affinity(b, plan)["decaps"] == 1
    assert math.dist(b.pose("C1")[:2], (10.0, 10.0)) < 7.0  # beside the IC, not left where it was


# --- differential pairs: series parts side by side, in the order the pair arrives in -------

def _pair_layout(r_dp_x, r_dm_x, r_dp_y=20.0, r_dm_y=20.0):
    """IC at the bottom with D+ left of D- on its top edge; two series resistors up the board,
    vertical, their pair-side pad (pin 2) facing down toward the IC."""
    b = FakeBoard()
    b.add("U1", 30.0, 50.0, 3.5, 3.5, [("46", "DM", 0.2, -3.0), ("47", "DP", -0.2, -3.0), ("1", "X1", -3.0, 0.0),
                                        ("2", "X2", 3.0, 0.0)])
    for ref, x, y, net, other in (("R1", r_dp_x, r_dp_y, "DP", "CDP"), ("R2", r_dm_x, r_dm_y, "DM", "CDM")):
        b.add(ref, x, y, 0.4, 0.9, [("1", other, 0.0, -0.9), ("2", net, 0.0, 0.9)])
    return b


def _order_ok(b):
    """Looking up the board from the IC, D+ is left of D- at the IC; it must be at the resistors."""
    return b.pose("R1")[0] < b.pose("R2")[0]


def _pair_plan():
    return Plan(movable={"R1", "R2"}, pairs=[("DP", "DM")])


def test_series_parts_in_the_wrong_order_are_swapped():
    from openhac.compiler.pin_affinity import _Placer

    b = _pair_layout(r_dp_x=32.6, r_dm_x=30.0)  # D+ right of D-: the legs would cross
    p = _Placer(b, _pair_plan(), 0.5)
    assert p.pairs() == 1 and _order_ok(b)


def test_series_parts_already_in_order_are_left_alone():
    from openhac.compiler.pin_affinity import _Placer

    b = _pair_layout(r_dp_x=27.4, r_dm_x=30.0)
    before = (b.pose("R1"), b.pose("R2"))
    p = _Placer(b, _pair_plan(), 0.5)
    assert p.pairs() == 0 and (b.pose("R1"), b.pose("R2")) == before


def test_series_parts_far_apart_are_brought_side_by_side_in_order():
    from openhac.compiler.pin_affinity import _Placer

    b = _pair_layout(r_dp_x=30.0, r_dm_x=30.0, r_dp_y=20.0, r_dm_y=10.0)  # stacked 10 mm apart
    p = _Placer(b, _pair_plan(), 0.5)
    assert p.pairs() == 1
    assert abs(b.pose("R1")[1] - b.pose("R2")[1]) < 1e-6 and abs(b.pose("R1")[0] - b.pose("R2")[0]) < 2.0
    assert _order_ok(b)


def test_no_declared_pair_means_no_pair_moves():
    from openhac.compiler.pin_affinity import _Placer

    b = _pair_layout(r_dp_x=32.6, r_dm_x=30.0)
    p = _Placer(b, Plan(movable={"R1", "R2"}), 0.5)
    assert p.pairs() == 0


def test_far_apart_is_judged_by_the_pads_not_the_footprint_size():
    """A wide courtyard must not make two resistors 9 mm apart count as side by side."""
    from openhac.compiler.pin_affinity import _Placer

    b = _pair_layout(r_dp_x=27.5, r_dm_x=30.0, r_dp_y=23.3, r_dm_y=14.3)
    for ref in ("R1", "R2"):
        b.parts[ref]["hw"], b.parts[ref]["hh"] = 0.98, 1.7  # 0603 with silk: 3.4 mm long box
    p = _Placer(b, _pair_plan(), 0.5)
    assert p.pairs() == 1
    pa = next(q for q in b.pads("R1") if q[1] == "DP")
    pn = next(q for q in b.pads("R2") if q[1] == "DM")
    assert math.dist(pa[2:], pn[2:]) <= 3.0 and _order_ok(b)


def _pair_and_decap_layout():
    b = _pair_layout(r_dp_x=27.4, r_dm_x=30.0)
    b.parts["U1"]["pads"].append(("48", "3V3", -0.6, -3.0))  # supply pin next to D+
    b.parts["U1"]["pads"].append(("57", "GND", 0.0, 0.0))
    _cap(b, "C1", 10.0, 80.0, "3V3", "GND")
    return b


def _exit_rect(b):
    """Copper the pair needs straight out of the IC's top edge (0.2 mm legs, 0.2 mm gap)."""
    return (30.0 - 0.2 - 0.3, 46.5 - 3.0, 30.0 + 0.2 + 0.3, 46.5)


def _hits(rect, other):
    return rect[0] < other[2] and other[0] < rect[2] and rect[1] < other[3] and other[1] < rect[3]


def test_a_decap_is_kept_out_of_a_pairs_exit():
    b = _pair_and_decap_layout()
    plan = Plan(decaps={"C1": ("U1", "3V3", 100e-9)}, movable={"R1", "R2"}, power_nets={"3V3", "GND"},
                pairs=[("DP", "DM")])
    refine_pin_affinity(b, plan)
    assert _dist_to_pad(b, "C1", "3V3", "U1", "3V3") < 4.0  # still beside its pin
    assert not _hits(b.rect("C1"), _exit_rect(b))


def test_without_a_declared_pair_the_decap_sits_at_its_pin():
    """Counter-case: no pair declared, nothing reserved; the decap takes the spot in front of its pin."""
    b = _pair_and_decap_layout()
    plan = Plan(decaps={"C1": ("U1", "3V3", 100e-9)}, movable={"R1", "R2"}, power_nets={"3V3", "GND"})
    refine_pin_affinity(b, plan)
    assert _hits(b.rect("C1"), _exit_rect(b))


_SEED_SCRIPT = r'''
import json, sys
sys.path.insert(0, "tests")
from test_pin_affinity import FakeBoard, _cap
from openhac.compiler.pin_affinity import Plan, refine_pin_affinity
b = FakeBoard()
# Regulator: pin 2 and the tab are both "2" (5V), 6.3 mm apart.
b.add("U4", 30.0, 30.0, 3.3, 3.6, [("1", "GND", -2.3, 3.0), ("2", "5V", 0.0, 3.0), ("3", "VIN", 2.3, 3.0),
                                    ("2", "5V", 0.0, -3.15)])
_cap(b, "C10", 5.0, 5.0, "5V", "GND")
_cap(b, "C11", 8.0, 5.0, "5V", "GND")
refine_pin_affinity(b, Plan(decaps={"C10": ("U4", "5V", 1e-7), "C11": ("U4", "5V", 1e-5)}, power_nets={"5V", "GND"}))
print(json.dumps({r: b.pose(r) for r in ("C10", "C11")}))
'''


def test_decap_placement_does_not_depend_on_the_hash_seed():
    """Two pads with one number (pin 2 and the tab): the tie was left to set order, so the
    capacitor went to either pad from one compile to the next."""
    import os
    import subprocess
    import sys

    outs = set()
    for seed in ("0", "1", "4", "7", "8", "11"):
        env = dict(os.environ, PYTHONHASHSEED=seed)
        r = subprocess.run([sys.executable, "-c", _SEED_SCRIPT], capture_output=True, text=True, env=env, check=True)
        outs.add(r.stdout.strip().splitlines()[-1])
    assert len(outs) == 1, outs
