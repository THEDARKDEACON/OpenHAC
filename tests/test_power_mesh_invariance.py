"""Transformation tests: renaming, rotating or mirroring a board must not change its power and
thermal results, and widening a track must change its drop exactly as R = rho L / (w t) says.

These guard against rules that quietly depend on names or orientation.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import replace

import pytest

from openhac.compiler.power_mesh import Copper, Fill, Pad, PartInfo, Track, Via, analyze

needs_ngspice = pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
CONN = "connector/mechanical"
CORE = "digital core (SIM-003; not analog SPICE)"


def _pad(ref, num, net, x, y, w=1.0, h=1.0, layers=("F.Cu",)):
    return Pad(ref, num, net, (x, y), (x - w / 2, y - h / 2, x + w / 2, y + h / 2), layers)


def _board():
    """J1 feeds VIN; U5 (no model) outputs V33; U9 (no model) and R1 load V33; a GND pour on B.Cu."""
    pads = [_pad("J1", "1", "VIN", 0, 0), _pad("J1", "2", "GND", 0, 10, layers=("F.Cu", "B.Cu")),
            _pad("U5", "1", "VIN", 10, 0), _pad("U5", "2", "V33", 12, 0),
            _pad("U5", "3", "GND", 11, 10, layers=("F.Cu", "B.Cu")),
            _pad("U9", "1", "V33", 30, 0), _pad("U9", "2", "GND", 30, 10, layers=("F.Cu", "B.Cu")),
            _pad("R1", "1", "V33", 25, 4), _pad("R1", "2", "GND", 25, 10, layers=("F.Cu", "B.Cu"))]
    tracks = [Track("VIN", "F.Cu", (0, 0), (10, 0), 0.4), Track("V33", "F.Cu", (12, 0), (30, 0), 0.3),
              Track("V33", "F.Cu", (25, 0), (25, 4), 0.25), Track("V33", "B.Cu", (20, 0), (20, 3), 0.25)]
    vias = [Via("V33", (20, 0), 0.3, 0.6, ("F.Cu", "B.Cu"))]
    fills = [Fill("GND", "B.Cu", ((-1, 8), (31, 8), (31, 12), (-1, 12)), holes=(((14, 9), (16, 9), (16, 11), (14, 11)),))]
    cu = Copper(tracks=tracks, vias=vias, pads=pads, fills=fills, layers=["F.Cu", "B.Cu"],
                cu_mm={"F.Cu": 0.035, "B.Cu": 0.035})
    deck = "\n".join(["* t", f"* skipped J1: {CONN}", f"* skipped U5: {CORE}", f"* skipped U9: {CORE}",
                      "V_VIN VIN 0 DC 5", "V_V33 V33 0 DC 3.3", "R1 V33 0 33", ".op", ".end", ""])
    parts = {"U5": PartInfo("U5", None, CORE, power_out=("2",), power_in=("1",)), "U9": PartInfo("U9", None, CORE),
             "R1": PartInfo("R1")}
    return cu, deck, parts


def _run(tmp_path, cu, deck, parts, nets=("VIN", "V33"), gnd="GND"):
    return analyze(cu, deck, rails={nets[0]: 5.0, nets[1]: 3.3}, ground_nets={gnd},
                   budgets={nets[1]: 0.25}, parts=parts, work=tmp_path, conversions={(nets[0], nets[1]): 0.8})


def _summary(rep, net_map=None, ref_map=None):
    nm = net_map or {}
    rm = ref_map or {}
    inv_n = {v: k for k, v in nm.items()}
    inv_r = {v: k for k, v in rm.items()}

    def unname(text):
        for new, old in sorted(inv_r.items(), key=lambda kv: -len(kv[0])):
            text = re.sub(rf"\b{re.escape(new)}\b", old, text)
        for new, old in sorted(inv_n.items(), key=lambda kv: -len(kv[0])):
            text = re.sub(rf"\b{re.escape(new)}\b", old, text)
        return text

    out = {"state": rep["state"]}
    for n, r in rep["nets"].items():
        out[inv_n.get(n, n)] = (r["state"], unname(r.get("entry", "")), r.get("current_a"),
                                r.get("worst_drop_mv", r.get("worst_rise_mv")), unname(r.get("worst_at", "")))
    out["power_w"] = {inv_r.get(k, k): v for k, v in rep.get("power_w", {}).items()}
    return out


@needs_ngspice
def test_renaming_every_net_and_part_changes_nothing(tmp_path):
    cu, deck, parts = _board()
    base = _summary(_run(tmp_path / "a", cu, deck, parts))
    nm = {"VIN": "NET_17", "V33": "PWR_A", "GND": "RTN_Z"}
    rm = {"J1": "X41", "U5": "IC300", "U9": "IC7", "R1": "R512"}

    def rn(n):
        return nm.get(n, n)

    cu2 = Copper(tracks=[replace(t, net=rn(t.net)) for t in cu.tracks], vias=[replace(v, net=rn(v.net)) for v in cu.vias],
                 pads=[replace(p, net=rn(p.net), ref=rm.get(p.ref, p.ref)) for p in cu.pads],
                 fills=[replace(f, net=rn(f.net)) for f in cu.fills], layers=cu.layers, cu_mm=cu.cu_mm)
    deck2 = deck
    for old, new in {**nm, "GND": "0"}.items():
        deck2 = re.sub(rf"\b{old}\b", new, deck2)
    deck2 = deck2.replace("V_NET_17", "V_A").replace("V_PWR_A", "V_B")
    for old, new in rm.items():
        deck2 = re.sub(rf"\b{old}\b", new, deck2)
    parts2 = {rm[k]: replace(v, ref=rm[k]) for k, v in parts.items()}
    rep2 = _run(tmp_path / "b", cu2, deck2, parts2, nets=("NET_17", "PWR_A"), gnd="RTN_Z")
    assert _summary(rep2, nm, rm) == base


def _transform(cu: Copper, f) -> Copper:
    def box(p, b):
        (x0, y0), (x1, y1) = f((b[0], b[1])), f((b[2], b[3]))
        return (min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1))

    return Copper(tracks=[replace(t, a=f(t.a), b=f(t.b)) for t in cu.tracks],
                  vias=[replace(v, pos=f(v.pos)) for v in cu.vias],
                  pads=[replace(p, pos=f(p.pos), bbox=box(p, p.bbox)) for p in cu.pads],
                  fills=[replace(z, outline=tuple(map(f, z.outline)), holes=tuple(tuple(map(f, h)) for h in z.holes))
                         for z in cu.fills],
                  layers=cu.layers, cu_mm=cu.cu_mm)


@needs_ngspice
@pytest.mark.parametrize("name,f", [("rotate90", lambda p: (-p[1], p[0])), ("mirror", lambda p: (-p[0], p[1])),
                                    ("rotate180", lambda p: (-p[0], -p[1]))])
def test_rotating_or_mirroring_the_board_changes_nothing(tmp_path, name, f):
    cu, deck, parts = _board()
    base = _summary(_run(tmp_path / "a", cu, deck, parts))
    moved = _summary(_run(tmp_path / "b", _transform(cu, f), deck, parts))
    for k, v in base.items():
        if isinstance(v, tuple):
            assert moved[k][:3] == v[:3]
            assert moved[k][3] == pytest.approx(v[3], rel=1e-6)
        else:
            assert moved[k] == v


@needs_ngspice
def test_doubling_a_track_width_halves_its_drop(tmp_path):
    cu, deck, parts = _board()
    base = _run(tmp_path / "a", cu, deck, parts)["nets"]["VIN"]["worst_drop_mv"]
    wide = Copper(tracks=[replace(t, width=t.width * 2) if t.net == "VIN" else t for t in cu.tracks], vias=cu.vias,
                  pads=cu.pads, fills=cu.fills, layers=cu.layers, cu_mm=cu.cu_mm)
    assert _run(tmp_path / "b", wide, deck, parts)["nets"]["VIN"]["worst_drop_mv"] == pytest.approx(base / 2, rel=1e-3)


def test_thermal_is_unchanged_by_rotation_and_mirroring(tmp_path):
    pytest.importorskip("scipy")
    from openhac.compiler.board_thermal import solve_board_thermal

    cu, _deck, _parts = _board()
    outline = Fill("", "", ((-2, -2), (32, -2), (32, 13), (-2, 13)))
    base = solve_board_thermal(cu, outline, {"U5": 0.4, "U9": 0.2}, tmp_path / "a")
    for f in (lambda p: (-p[1], p[0]), lambda p: (-p[0], p[1])):
        moved = solve_board_thermal(_transform(cu, f), replace(outline, outline=tuple(map(f, outline.outline))),
                                    {"U5": 0.4, "U9": 0.2}, tmp_path / "b")
        assert moved.hottest["temp_c"] == pytest.approx(base.hottest["temp_c"], abs=1e-6)
        for a, b in zip(base.parts, moved.parts):
            assert a["board_temp_c"] == pytest.approx(b["board_temp_c"], abs=1e-6)
