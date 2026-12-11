"""Property tests on randomly generated copper (seeded, so failures reproduce).

Every resistor network obeys these, whatever the board: current conservation, linearity,
reciprocity, and drops that only grow when a load grows. The generated boards share nothing
with the benchmark boards.
"""

from __future__ import annotations

import random
import shutil

import pytest

from openhac.compiler.power_mesh import Copper, Fill, Pad, Track, Via, build_mesh, components, solve_meshes

pytest.importorskip("scipy")
SEEDS = range(12)


def random_board(seed: int):
    rnd = random.Random(seed)
    layers = ["F.Cu", "B.Cu"]
    pts = [(rnd.uniform(0, 40), rnd.uniform(0, 30)) for _ in range(rnd.randint(6, 14))]
    tracks, vias = [], []
    lay_of = {0: "F.Cu"}
    for i in range(1, len(pts)):  # a random tree, then a few extra loops
        j = rnd.randrange(i)
        lay_of[i] = rnd.choice(layers)
        if lay_of[i] != lay_of[j]:
            vias.append(Via("N", pts[j], 0.3, 0.6, tuple(layers)))
        tracks.append(Track("N", lay_of[i], pts[j], pts[i], rnd.choice([0.2, 0.3, 0.5, 1.0])))
    for _ in range(rnd.randint(0, 3)):
        i, j = rnd.sample(range(len(pts)), 2)
        if lay_of[i] == lay_of[j]:
            tracks.append(Track("N", lay_of[i], pts[i], pts[j], 0.25))
    fills = []
    if rnd.random() < 0.6:
        x, y = rnd.uniform(0, 20), rnd.uniform(0, 15)
        fills.append(Fill("N", "B.Cu", ((x, y), (x + 15, y), (x + 15, y + 10), (x, y + 10))))
    pads = [Pad("P", str(i), "N", p, (p[0] - 0.4, p[1] - 0.4, p[0] + 0.4, p[1] + 0.4), (lay_of[i],))
            for i, p in enumerate(pts)]
    cu = Copper(tracks=tracks, vias=vias, pads=pads, fills=fills, layers=layers, cu_mm={"F.Cu": 0.035, "B.Cu": 0.035})
    m = build_mesh(cu, "N", pitch_mm=0.5)
    src = m.pad_nodes[("P", "0")]
    comp = components(m)
    live = {comp[i] for i in src}
    loads = [m.pad_nodes[("P", str(i))][0] for i in range(1, len(pts)) if comp[m.pad_nodes[("P", str(i))][0]] in live]
    keep = {i for i in range(len(comp)) if comp[i] in live}
    m.res = [r for r in m.res if r[0] in keep]
    return m, src, loads, rnd


def solve(m, src, inj, probe, tmp_path, solver="scipy"):
    v = solve_meshes([(m, src, inj)], [(0, i) for i in probe], tmp_path, solver=solver)
    return [v.get((0, i), 0.0) for i in probe]


@pytest.mark.parametrize("seed", SEEDS)
def test_linearity_monotonicity_and_sign(tmp_path, seed):
    m, src, loads, rnd = random_board(seed)
    if not loads:
        pytest.skip("no load joined to the source")
    amps = {n: rnd.uniform(0.01, 0.5) for n in loads}
    v1 = solve(m, src, {n: -a for n, a in amps.items()}, loads, tmp_path)
    v2 = solve(m, src, {n: -2 * a for n, a in amps.items()}, loads, tmp_path)
    assert all(v <= 1e-12 for v in v1)  # sinks only: nothing rises above the entry
    assert v2 == pytest.approx([2 * v for v in v1], rel=1e-9, abs=1e-15)
    bump = dict(amps)
    k = rnd.choice(loads)
    bump[k] += 0.3
    v3 = solve(m, src, {n: -a for n, a in bump.items()}, loads, tmp_path)
    assert all(b <= a + 1e-15 for a, b in zip(v1, v3))  # a bigger load never shrinks any drop


@pytest.mark.parametrize("seed", SEEDS)
def test_reciprocity(tmp_path, seed):
    m, src, loads, _rnd = random_board(seed)
    if len(loads) < 2:
        pytest.skip("needs two loads")
    a, b = loads[0], loads[-1]
    va = solve(m, src, {a: -1.0}, [b], tmp_path)[0]
    vb = solve(m, src, {b: -1.0}, [a], tmp_path)[0]
    assert va == pytest.approx(vb, rel=1e-9)


@pytest.mark.parametrize("seed", SEEDS)
def test_current_is_conserved(tmp_path, seed):
    """Sum of currents leaving the source nodes through the mesh equals the sum of the loads."""
    m, src, loads, rnd = random_board(seed)
    if not loads:
        pytest.skip("no load joined to the source")
    inj = {n: -rnd.uniform(0.01, 0.5) for n in loads}
    nodes = sorted({x for a, b, _ in m.res for x in (a, b)})
    v = dict(zip(nodes, solve(m, src, inj, nodes, tmp_path)))
    srcs = set(src)
    for s_ in srcs:
        v[s_] = 0.0
    out = sum((v[b] - v[a]) / r if a in srcs and b not in srcs else (v[a] - v[b]) / r if b in srcs and a not in srcs
              else 0.0 for a, b, r in m.res)
    assert -out == pytest.approx(-sum(inj.values()), rel=1e-6)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
@pytest.mark.parametrize("seed", SEEDS[:4])
def test_scipy_and_ngspice_agree_on_random_boards(tmp_path, seed):
    m, src, loads, rnd = random_board(seed)
    if not loads:
        pytest.skip("no load joined to the source")
    inj = {n: -rnd.uniform(0.01, 0.5) for n in loads}
    fast = solve(m, src, inj, loads, tmp_path, "scipy")
    slow = solve(m, src, inj, loads, tmp_path, "ngspice")
    assert fast == pytest.approx(slow, rel=1e-4, abs=1e-9)


# --------------------------------------------------------------------------------------
# Entry rules on random rail topologies: the generator knows the true source of each rail and
# adds distractors. The check may say "incomplete", but must never name a distractor.
# --------------------------------------------------------------------------------------

CONN = "connector/mechanical"
CORE = "digital core (SIM-003; not analog SPICE)"


def random_rails(seed: int):
    from openhac.compiler.power_mesh import PartInfo, series_kind

    rnd = random.Random(1000 + seed)
    pads, tracks, deck, skipped, parts = [], [], [], [], {}
    truth: dict[str, set[str]] = {}
    x = [0.0]

    def pad(ref, num, net):
        x[0] += 3.0
        pads.append(Pad(ref, num, net, (x[0], 0.0 if net != "GND" else 20.0),
                        (x[0] - 0.4, -0.4 if net != "GND" else 19.6, x[0] + 0.4, 0.4 if net != "GND" else 20.4),
                        ("F.Cu",)))

    pad("J1", "1", "R0")
    pad("J1", "2", "GND")
    skipped.append(("J1", CONN))
    truth["R0"] = {"J1"}
    deck.append("V_R0 R0 0 DC 12")
    volts = {"R0": 12.0}
    for k in range(1, rnd.randint(2, 4)):
        up = f"R{rnd.randrange(k)}"
        net = f"R{k}"
        v = round(volts[up] * rnd.uniform(0.3, 0.9), 2)
        volts[net] = v
        deck.append(f"V_{net} {net} 0 DC {v}")
        how = rnd.choice(["regulator", "series"])
        if how == "regulator":
            ref = f"U{k}"
            pad(ref, "1", up)
            pad(ref, "2", net)
            pad(ref, "3", "GND")
            skipped.append((ref, CORE))
            parts[ref] = PartInfo(ref, None, CORE, power_out=("2",), power_in=("1",))
        else:
            ref = f"FB{k}"
            pad(ref, "1", up)
            pad(ref, "2", net)
            parts[ref] = PartInfo(ref, kind=rnd.choice(["ferrite", "fuse", "inductor", "shunt"]))
            deck.append(f"R_{ref} {up} {net} 0.01")
            volts[net] = volts[up]
        truth[net] = {ref}
        # Distractors on this rail.
        for d in range(rnd.randint(1, 3)):
            kind = rnd.choice(["header", "pullup", "led", "tvs", "load"])
            dref = f"Z{k}{d}"
            if kind == "header":
                dref = f"JH{k}{d}"
                pad(dref, "1", net)
                pad(dref, "2", "GND")
                skipped.append((dref, CONN))
            elif kind == "pullup":
                sig = f"S{k}{d}"
                pad(dref, "1", net)
                pad(dref, "2", sig)
                pad(f"JS{k}{d}", "1", sig)
                skipped.append((f"JS{k}{d}", CONN))
                parts[dref] = PartInfo(dref, kind=series_kind("Device:R", rnd.choice(["4k7", "10k", "2k2"])))
                deck.append(f"R{dref} {net} {sig} 4700")
            elif kind in ("led", "tvs"):
                pad(dref, "1", net)
                pad(dref, "2", "GND")
                parts[dref] = PartInfo(dref, kind=series_kind("Device:LED" if kind == "led" else "Device:D_TVS"))
            else:
                pad(dref, "1", net)
                pad(dref, "2", "GND")
                skipped.append((dref, CORE))
                parts[dref] = PartInfo(dref, None, CORE)
    by: dict[str, list] = {}
    for p in pads:
        by.setdefault(p.net, []).append(p)
    for net, ps in by.items():
        tracks += [Track(net, "F.Cu", a.pos, b.pos, 0.5) for a, b in zip(ps, ps[1:])]
    cu = Copper(tracks=tracks, pads=pads, layers=["F.Cu", "B.Cu"], cu_mm={"F.Cu": 0.035, "B.Cu": 0.035})
    text = "\n".join(["* t", *[f"* skipped {r}: {w}" for r, w in skipped], *deck, ".op", ".end", ""])
    rails = {n: v for n, v in volts.items()}
    return cu, text, parts, rails, truth


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
@pytest.mark.parametrize("seed", range(30))
def test_entry_is_the_true_source_or_incomplete_never_a_distractor(tmp_path, seed):
    from openhac.compiler.power_mesh import analyze

    cu, text, parts, rails, truth = random_rails(seed)
    rep = analyze(cu, text, rails=rails, ground_nets={"GND"}, budgets={n: 0.05 for n in rails}, parts=parts,
                  work=tmp_path)
    for net, srcs in truth.items():
        entry = rep["nets"][net].get("entry")
        if entry is None:
            assert rep["nets"][net]["state"] == "incomplete"
            continue
        named = set(entry.replace(",", " ").replace("(", " ").split())
        assert named & srcs, f"{net}: entry {entry!r}, true source {srcs}"
        assert not (named - srcs) & {p.ref for p in cu.pads}, f"{net}: entry {entry!r} names a distractor"
