"""Post-route signal integrity and interference pre-compliance, measured on the routed copper.

Four parts, each against the board's stackup (``openhac.compiler.stackup``):

1. **Return paths** for every signal net: how much of its length has reference copper (a plane
   on the layer the stackup says it references, or a ground pour beside it on its own layer),
   the longest run without, reference splits crossed, the nearest ground via where it changes
   layer, and its loop area.
2. **Declared pairs and controlled nets**: impedance per section from a 2D field solve of the
   real geometry (width, gap, dielectric, a pour beside the pair), how much of the length is
   coupled, length mismatch, vias. Judged only when the line is electrically long for its edge
   (one-way delay above 1/6 of the edge time); otherwise reported as informational.
3. **Crosstalk** between neighbouring nets on a layer: near- and far-end coupling from the field
   solve, the aggressor's edge and swing, the coupled length; against a budget per victim role.
4. **Interference pre-compliance** (never a pass/fail on emissions, which depend on cables and
   enclosure): ground stitching gaps, external connector pins without protection or filtering,
   clock nets long enough to radiate, fast nets near the board edge.

Edge times come from a declared interface standard, else a role default (stated in the report).
Thresholds are rules of thumb and are listed in the report's ``assumptions``.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from openhac.compiler.field2d import C_LIGHT, LineParams, microstrip, solve, stripline
from openhac.compiler.power_mesh import Copper, Fill, Track, raster_cells
from openhac.compiler.routed_length import net_length
from openhac.compiler.stackup import Stackup

# Interface standards: edge (10-90 %) and impedance targets. Values from the standards where they
# fix them; "driver" where the standard leaves it to the transceiver (a typical figure, stated).
# r_drive / r_term: per leg (odd mode); r_term is the far end (on-die, external, or the cable
# seen as a matched line). bit_s: the eye's bit time.
STANDARDS: dict[str, dict[str, Any]] = {
    "usb2-fs": {"edge_s": 4e-9, "zdiff": 90.0, "tol": 0.15, "bit_s": 1 / 12e6, "r_drive": 36.0, "r_term": 45.0,
                "basis": "USB 2.0 full speed: 4-20 ns edges, 28-44 ohm driver, 12 Mb/s (spec)"},
    "usb2-hs": {"edge_s": 0.5e-9, "zdiff": 90.0, "tol": 0.10, "bit_s": 1 / 480e6, "r_drive": 45.0, "r_term": 45.0,
                "basis": "USB 2.0 high speed: >= 500 ps edges, 45 ohm source and load, 480 Mb/s (spec)"},
    "100base-tx": {"edge_s": 3e-9, "zdiff": 100.0, "tol": 0.15, "bit_s": 1 / 125e6, "r_drive": 50.0, "r_term": 50.0,
                   "basis": "100BASE-TX: 3-5 ns edges, 125 Mbaud, 100 ohm (ANSI X3.263; MLT-3 taken as NRZ)"},
    "can": {"edge_s": 20e-9, "zdiff": 120.0, "tol": 0.20, "bit_s": 1e-6, "r_drive": 30.0, "r_term": 60.0,
            "basis": "CAN: 20 ns transceiver slope (typical driver), 1 Mb/s, 120 ohm bus termination"},
    "rs485": {"edge_s": 10e-9, "zdiff": 120.0, "tol": 0.20, "bit_s": 1e-7, "r_drive": 30.0, "r_term": 60.0,
              "basis": "RS-485: 10 ns typical driver, 10 Mb/s, 120 ohm termination"},
    "lvds": {"edge_s": 0.3e-9, "zdiff": 100.0, "tol": 0.10, "bit_s": None, "r_drive": 50.0, "r_term": 50.0,
             "basis": "LVDS: 260-1500 ps (TIA-644)"},
}
DEFAULT_DRIVER_OHM = 30.0
DEFAULT_RX_PF = 5.0
OVERSHOOT_WARN = 0.15  # fraction of swing
EYE_MIN_UI = 0.5
LUMPED_FRACTION = 1.0 / 6.0  # electrically short below delay < edge / 6
BUDGET_DIGITAL = 0.10  # crosstalk budget, fraction of the victim's swing
BUDGET_SENSITIVE = 0.01
VIA_RETURN_MM = 2.0  # ground via within this of a fast net's layer change
EDGE_KEEP_MM = 2.0
SLOT_MIN_MM = 1.0  # a plane gap under a fast net counts as a slot above max(this, 2 x dielectric height)
GAP_CONSIDER_MM = 1.0  # neighbours closer than this are assessed for crosstalk
RASTER = 0.1


@dataclass
class SiInputs:
    cu: Copper
    stackup: Stackup
    ground: set[str]
    power: set[str]
    roles: dict[str, str]
    pairs: list[dict] = field(default_factory=list)  # name, p, n, zdiff, length_match_mm, standard
    swing_v: dict[str, float] = field(default_factory=dict)  # net -> logic swing
    edge_s: dict[str, float] = field(default_factory=dict)  # net -> datasheet edge, when known
    outline: Fill | None = None
    connectors: set[str] = field(default_factory=set)  # refs
    protection: dict[str, str] = field(default_factory=dict)  # ref -> kind (tvs/esd/series_r/filter_c)
    drivers: dict[str, tuple[str, str]] = field(default_factory=dict)  # net -> (ref, pad) driving it
    series_r: dict[str, float] = field(default_factory=dict)  # two-pin resistor ref -> ohms (in a signal path)
    simulate: bool = True  # transient waveforms with ngspice (skipped with a note when absent)


def _seg_len(t: Track) -> float:
    return math.dist(t.a, t.b)


def _samples(t: Track, step: float):
    n = max(1, math.ceil(_seg_len(t) / step))
    for k in range(n):
        s = (k + 0.5) / n
        yield (t.a[0] + s * (t.b[0] - t.a[0]), t.a[1] + s * (t.b[1] - t.a[1])), _seg_len(t) / n


def _cell(p) -> tuple[int, int]:
    return (math.floor(p[0] / RASTER), math.floor(p[1] / RASTER))


class _Planes:
    """Raster of filled copper per layer: cell -> net."""

    def __init__(self, cu: Copper, nets: set[str]):
        self.by_layer: dict[str, dict[tuple[int, int], str]] = defaultdict(dict)
        for f in cu.fills:
            if f.net in nets:
                for c in raster_cells(f, RASTER):
                    self.by_layer[f.layer][c] = f.net

    def net_at(self, layer: str, p) -> str | None:
        return self.by_layer.get(layer, {}).get(_cell(p))

    def near(self, layer: str, p, direction, radius: float) -> float | None:
        """Distance along +-direction (unit normal) to filled copper on *layer*, within radius."""
        cells = self.by_layer.get(layer, {})
        if not cells:
            return None
        k = 1
        while k * RASTER <= radius:
            d = k * RASTER
            for sgn in (1, -1):
                q = (p[0] + sgn * direction[0] * d, p[1] + sgn * direction[1] * d)
                if _cell(q) in cells:
                    return d
            k += 1
        return None


_LP_CACHE: dict[tuple, LineParams] = {}


def line_params(geom: dict, w1: float, w2: float | None = None, gap: float | None = None,
                coplanar: float | None = None) -> LineParams:
    """Field solve for one or two lines on a layer with stackup geometry *geom* (cached)."""
    key = (geom["kind"], round(geom.get("h_mm", geom.get("h_above_mm", 0)), 3), round(geom.get("er", 4.5), 2),
           round(geom["t_mm"], 4), round(w1, 3), None if w2 is None else round(w2, 3),
           None if gap is None else round(gap, 3), None if coplanar is None else round(coplanar, 2))
    if key in _LP_CACHE:
        return _LP_CACHE[key]
    n = 1 if w2 is None else 2
    w = w1 if w2 is None else (w1 + w2) / 2
    if geom["kind"] == "stripline":
        b = geom["h_above_mm"] + geom["h_below_mm"]
        cs = stripline(w, b, geom["t_mm"], geom["er"], gap=gap, n=n)
    else:
        h = geom.get("h_mm", 1.5)
        cs = microstrip(w, h, geom["t_mm"], geom.get("er", 4.5), gap=gap, n=n, coplanar_gap=coplanar)
    lp = solve(cs)
    _LP_CACHE[key] = lp
    return lp


def _unit(a, b):
    L = math.dist(a, b) or 1e-12
    return ((b[0] - a[0]) / L, (b[1] - a[1]) / L)


def _parallel_overlap(t1: Track, t2: Track) -> tuple[float, float] | None:
    """(overlap length, centre-line distance) for two nearly parallel segments, else None."""
    u1, u2 = _unit(t1.a, t1.b), _unit(t2.a, t2.b)
    if abs(u1[0] * u2[0] + u1[1] * u2[1]) < math.cos(math.radians(12)):
        return None
    # Project t2's ends onto t1's axis.
    def proj(p):
        return (p[0] - t1.a[0]) * u1[0] + (p[1] - t1.a[1]) * u1[1]

    s0, s1 = sorted((proj(t2.a), proj(t2.b)))
    lo, hi = max(0.0, s0), min(_seg_len(t1), s1)
    if hi - lo <= 1e-6:
        return None
    mid = (lo + hi) / 2
    p = (t1.a[0] + u1[0] * mid, t1.a[1] + u1[1] * mid)
    # distance from p to t2's line
    n2 = (-u2[1], u2[0])
    d = abs((p[0] - t2.a[0]) * n2[0] + (p[1] - t2.a[1]) * n2[1])
    return hi - lo, d


def _knee_hz(edge_s: float) -> float:
    return 0.35 / edge_s


def analyze_si(inp: SiInputs) -> dict:
    cu, st = inp.cu, inp.stackup
    rep: dict[str, Any] = {
        "schema": "openhac.signal_integrity.v1", "state": "pass",
        "stackup": {"source": st.source, "copper": st.copper, "thickness_mm": round(st.thickness_mm, 3)},
        "assumptions": [
            f"stackup: {st.source}",
            f"a line is electrically long when its one-way delay exceeds {LUMPED_FRACTION:.3g} of its edge time",
            f"crosstalk budget: {BUDGET_DIGITAL:.0%} of the victim's swing (digital), "
            f"{BUDGET_SENSITIVE:.0%} for crystal, analog and reset nets",
            f"a fast net changing layer wants a ground via within {VIA_RETURN_MM:g} mm",
            f"a fast net may not cross a slot in its reference plane wider than max({SLOT_MIN_MM:g} mm, "
            "2 x dielectric height)",
            "ground stitching: no gap wider than lambda/20 at the knee frequency (0.35 / fastest edge)",
            "edge times: declared interface standard, else a role default (listed per net)",
            "impedance and coupling from a quasi-static 2D field solve of each cross-section",
            f"waveforms: driver {DEFAULT_DRIVER_OHM:g} ohm and receiver {DEFAULT_RX_PF:g} pF unless a standard gives "
            "them; lossless lines plus DC resistance; vias and stubs to other receivers not modelled; a pair as its "
            "odd mode",
            f"waveform findings: an edge that re-crosses the threshold band fails; overshoot above "
            f"{OVERSHOOT_WARN:.0%} of swing warns; a pair's eye narrower than {EYE_MIN_UI:g} UI fails",
        ],
        "return_path": {}, "pairs": [], "crosstalk": [], "emc": {}, "warnings": [],
    }
    planes = _Planes(cu, inp.ground | inp.power)
    gplanes = _Planes(cu, inp.ground)
    signal_nets = sorted({t.net for t in cu.tracks} - inp.ground - inp.power)
    tracks_by_net: dict[str, list[Track]] = defaultdict(list)
    for t in cu.tracks:
        tracks_by_net[t.net].append(t)

    from openhac.compiler.net_roles import DEFAULT_EDGE_S

    pair_of: dict[str, dict] = {}
    for p in inp.pairs:
        pair_of[p["p"]] = p
        pair_of[p["n"]] = p

    def edge_of(net: str) -> tuple[float | None, str]:
        if net in pair_of and pair_of[net].get("standard") in STANDARDS:
            s = STANDARDS[pair_of[net]["standard"]]
            return s["edge_s"], s["basis"]
        if net in inp.edge_s:
            return inp.edge_s[net], "datasheet"
        role = inp.roles.get(net, "digital")
        e = DEFAULT_EDGE_S.get(role)
        return e, f"default for a {role} net (assumed)"

    def geom(layer: str) -> dict:
        try:
            return st.geometry(layer)
        except ValueError:
            return {"kind": "none", "t_mm": 0.035, "refs": []}

    # 1. Return paths -------------------------------------------------------------------
    gvias = [v for v in cu.vias if v.net in inp.ground]
    gpads_th = [p for p in cu.pads if p.net in inp.ground and len(p.layers) > 1]
    for net in signal_nets:
        role = inp.roles.get(net, "digital")
        total = over = cop = 0.0
        run = longest = 0.0
        loop = 0.0
        splits: set[tuple[str, ...]] = set()
        last_ref = None
        slots: list[float] = []
        for t in tracks_by_net[net]:
            g = geom(t.layer)
            n_hat = (-_unit(t.a, t.b)[1], _unit(t.a, t.b)[0])
            seq: list[tuple[str | None, float]] = []  # reference plane under each sample (None: none)
            for p, dl in _samples(t, 0.25):
                total += dl
                ref_net = None
                for rl in g.get("refs", []):
                    ref_net = planes.net_at(rl, p)
                    if ref_net:
                        break
                h_ref = g.get("h_mm", g.get("h_above_mm", 1.0))
                d_cop = gplanes.near(t.layer, p, n_hat, min(h_ref, 1.0) + t.width / 2)
                seq.append((ref_net, dl))
                if ref_net:
                    over += dl
                    loop += dl * h_ref
                    if last_ref and ref_net != last_ref:
                        splits.add(tuple(sorted((last_ref, ref_net))))
                    last_ref = ref_net
                    run = 0.0
                elif d_cop is not None:
                    cop += dl
                    loop += dl * max(d_cop - t.width / 2, 0.05)
                    run = 0.0
                else:
                    run += dl
                    longest = max(longest, run)
                    loop += dl * 5.0 * h_ref  # no nearby reference: the return spreads (rough)
            # A slot: a run with no plane under it, with the same plane on both sides.
            # The return spreads about one dielectric height either side of the track: a hole
            # narrower than that barely moves it.
            h_slot = max(SLOT_MIN_MM, 2 * g.get("h_mm", g.get("h_above_mm", 1.0)))
            k = 0
            while k < len(seq):
                if seq[k][0] is None:
                    j = k
                    while j < len(seq) and seq[j][0] is None:
                        j += 1
                    width = sum(d for _, d in seq[k:j])
                    if 0 < k and j < len(seq) and seq[k - 1][0] == seq[j][0] and width > h_slot:
                        slots.append(width)
                    k = j
                else:
                    k += 1
        changes: list[dict[str, Any]] = []
        for v in cu.vias:
            if v.net != net:
                continue
            gd = [math.dist(v.pos, g2.pos) for g2 in gvias] + [math.dist(v.pos, q.pos) for q in gpads_th]
            changes.append({"at": [round(v.pos[0], 2), round(v.pos[1], 2)],
                            "nearest_ground_via_mm": round(min(gd), 2) if gd else None})
        edge, basis = edge_of(net)
        row: dict[str, Any] = {"role": role, "length_mm": round(total, 2),
               "over_plane_pct": round(100 * over / total, 1) if total else None,
               "beside_ground_pct": round(100 * cop / total, 1) if total else None,
               "longest_unreferenced_mm": round(longest, 2), "slots_crossed_mm": [round(w, 2) for w in slots],
               "splits_crossed": sorted("/".join(s) for s in splits),
               "layer_changes": changes, "loop_area_mm2": round(loop, 1), "edge_s": edge, "edge_basis": basis,
               "state": "pass", "notes": []}
        fast = role in ("fast", "clock") or net in pair_of
        if fast:
            if splits:
                row["state"] = "fail"
                row["notes"].append(f"crosses a reference split ({', '.join(row['splits_crossed'])})")
            if slots:
                row["state"] = "fail"
                row["notes"].append(f"crosses {len(slots)} slot(s) in its reference plane "
                                    f"({', '.join(f'{w:.1f}' for w in slots)} mm): the return detours around it")
            bad = [c for c in changes if c["nearest_ground_via_mm"] is None or c["nearest_ground_via_mm"] > VIA_RETURN_MM]
            if bad:
                row["state"] = "fail" if row["state"] == "fail" else "warn"
                row["notes"].append(f"{len(bad)} layer change(s) without a ground via within {VIA_RETURN_MM:g} mm")
            if edge and total:
                g0 = geom(tracks_by_net[net][0].layer)
                eeff = (g0.get("er", 4.5) + 1) / 2 if g0["kind"] == "microstrip" else g0.get("er", 4.5)
                delay = longest * 1e-3 * math.sqrt(eeff) / C_LIGHT
                if delay > edge * LUMPED_FRACTION:
                    row["state"] = "fail"
                    row["notes"].append(f"{longest:.1f} mm without a reference is electrically long for a "
                                        f"{edge * 1e9:.3g} ns edge")
        rep["return_path"][net] = row

    # 2. Pairs ----------------------------------------------------------------------------
    odd: dict[int, tuple[float, float]] = {}  # P-leg track -> (odd-mode Z, eps_eff)
    for pr in inp.pairs:
        tp, tn = tracks_by_net.get(pr["p"], []), tracks_by_net.get(pr["n"], [])
        std = STANDARDS.get(pr.get("standard") or "")
        target = float(pr.get("zdiff") or (std or {}).get("zdiff") or 90.0)
        tol = float((std or {}).get("tol", 0.10))
        prow: dict[str, Any] = {"name": pr.get("name"), "p": pr["p"], "n": pr["n"], "standard": pr.get("standard"),
                               "target_ohm": target, "tolerance": tol, "state": "pass", "notes": []}
        if not tp or not tn:
            prow.update(state="incomplete", notes=["pair not routed"])
            rep["pairs"].append(prow)
            continue
        # Lengths as KiCad's skew rule measures them (tracks, via spans, the straight-line rule
        # inside pads): a track sum missed 3.1 mm of via skew on the UNO USB pair.
        lp_ = net_length(cu, pr["p"]).total_mm
        ln_ = net_length(cu, pr["n"]).total_mm
        tp_len = sum(map(_seg_len, tp))  # track only: the weight of impedance and coupling figures
        coupled = 0.0
        zsum = 0.0
        zs: list[float] = []
        for t in tp:
            g = geom(t.layer)
            best = None
            for u in tn:
                if u.layer != t.layer:
                    continue
                ov = _parallel_overlap(t, u)
                if ov and ov[1] - (t.width + u.width) / 2 <= 3 * max(t.width, u.width):
                    if best is None or ov[1] < best[1]:
                        best = (ov[0], ov[1], u.width)
            n_hat = (-_unit(t.a, t.b)[1], _unit(t.a, t.b)[0])
            mid = ((t.a[0] + t.b[0]) / 2, (t.a[1] + t.b[1]) / 2)
            cop_d = gplanes.near(t.layer, mid, n_hat, 1.0 + t.width)
            if g["kind"] == "none":
                continue
            if best:
                gap = max(best[1] - (t.width + best[2]) / 2, 0.05)
                lp = line_params(g, t.width, best[2], gap, coplanar=None if cop_d is None else max(cop_d - t.width / 2, 0.05))
                z = lp.z_diff()
                odd[id(t)] = (z / 2, lp.eps_eff())
                coupled += best[0]
                zsum += z * _seg_len(t)
            else:
                lp = line_params(g, t.width, coplanar=None if cop_d is None else max(cop_d - t.width / 2, 0.05))
                z = 2 * lp.z0()
                odd[id(t)] = (lp.z0(), lp.eps_eff())
                zsum += z * _seg_len(t)
            zs.append(z)
        zavg = zsum / tp_len if tp_len else None
        pedge = float((std or {}).get("edge_s") or edge_of(pr["p"])[0] or 1e-9)
        eeff = (geom(tp[0].layer).get("er", 4.5) + 1) / 2
        delay = max(lp_, ln_) * 1e-3 * math.sqrt(eeff) / C_LIGHT
        long_ = delay > pedge * LUMPED_FRACTION
        prow.update(length_mm=[round(lp_, 2), round(ln_, 2)], skew_mm=round(abs(lp_ - ln_), 2),
                   coupled_pct=round(100 * coupled / tp_len, 1) if tp_len else 0.0,
                   zdiff_avg_ohm=round(zavg, 1) if zavg else None,
                   zdiff_range_ohm=[round(min(zs), 1), round(max(zs), 1)] if zs else None,
                   vias=[sum(1 for v in cu.vias if v.net == pr["p"]), sum(1 for v in cu.vias if v.net == pr["n"])],
                   edge_s=pedge, electrically_long=long_, delay_ps=round(delay * 1e12, 1))
        if pr.get("length_match_mm") is not None and abs(lp_ - ln_) > float(pr["length_match_mm"]):
            prow["state"] = "fail"
            prow["notes"].append(f"length mismatch {abs(lp_ - ln_):.2f} mm > {pr['length_match_mm']} mm")
        if zs and long_ and (max(zs) > target * (1 + tol) or min(zs) < target * (1 - tol)):
            prow["state"] = "fail"
            prow["notes"].append(f"impedance {min(zs):.0f}-{max(zs):.0f} ohm outside {target:g} ohm +-{tol:.0%} on an "
                                "electrically long line")
        elif zs and not long_:
            prow["notes"].append(f"electrically short for a {pedge * 1e9:.3g} ns edge ({delay * 1e12:.0f} ps < "
                                f"{pedge * LUMPED_FRACTION * 1e12:.0f} ps): impedance not critical")
        if long_ and tp_len and coupled / tp_len < 0.5:
            prow["notes"].append(f"only {100 * coupled / tp_len:.0f}% of the pair is routed together")
        if not std and not pr.get("standard"):
            prow["notes"].append("no interface standard declared: edge assumed "
                                f"{pedge * 1e9:.3g} ns (declare_diff_pair(..., standard=...))")
        rep["pairs"].append(prow)

    # 2b. Waveforms ------------------------------------------------------------------------
    rep["waveforms"] = _waveforms(inp, rep, tracks_by_net, pair_of, odd, edge_of, geom)

    # 3. Crosstalk ------------------------------------------------------------------------
    grid: dict[tuple[int, int, str], list[Track]] = defaultdict(list)
    sig_tracks = [t for t in cu.tracks if t.net in signal_nets]
    for t in sig_tracks:
        grow = GAP_CONSIDER_MM + t.width  # so neighbours across a bucket line still meet
        x0, x1 = sorted((t.a[0], t.b[0]))
        y0, y1 = sorted((t.a[1], t.b[1]))
        x0, y0, x1, y1 = x0 - grow, y0 - grow, x1 + grow, y1 + grow
        for gx in range(math.floor(x0 / 2), math.floor(x1 / 2) + 1):
            for gy in range(math.floor(y0 / 2), math.floor(y1 / 2) + 1):
                grid[(gx, gy, t.layer)].append(t)
    pairs_cl: dict[tuple[str, str], list[tuple[float, float, float, float, str]]] = defaultdict(list)
    seen: set[tuple[int, int]] = set()
    for cellk, ts in grid.items():
        for i, t1 in enumerate(ts):
            for t2 in ts[i + 1:]:
                if t1.net == t2.net:
                    continue
                if pair_of.get(t1.net) is not None and pair_of.get(t1.net) is pair_of.get(t2.net):
                    continue
                key = (id(t1), id(t2)) if id(t1) < id(t2) else (id(t2), id(t1))
                if key in seen:
                    continue
                seen.add(key)
                ov = _parallel_overlap(t1, t2) if _seg_len(t1) >= _seg_len(t2) else _parallel_overlap(t2, t1)
                if not ov:
                    continue
                gap = ov[1] - (t1.width + t2.width) / 2
                if gap > GAP_CONSIDER_MM or gap <= 0:
                    continue
                pairs_cl[(min(t1.net, t2.net), max(t1.net, t2.net))].append((ov[0], gap, t1.width, t2.width, t1.layer))
    for (a, b), secs in pairs_cl.items():
        length = sum(s[0] for s in secs)
        if length < 1.0:
            continue
        gap = min(s[1] for s in secs)
        w1, w2, layer = secs[0][2], secs[0][3], secs[0][4]
        g = geom(layer)
        if g["kind"] == "none":
            continue
        lp = line_params(g, w1, w2, gap)
        for agg, vic in ((a, b), (b, a)):
            ra, rv = inp.roles.get(agg, "digital"), inp.roles.get(vic, "digital")
            e, ebasis = edge_of(agg)
            if not e or ra in ("analog",):
                continue
            vsw = inp.swing_v.get(agg, 3.3)
            td = length * 1e-3 * math.sqrt(lp.eps_eff()) / C_LIGHT
            nxt = lp.next_coefficient(0, 1) * vsw * min(1.0, 2 * td / e)
            fxt = abs(lp.fext_coefficient_s_per_m(0, 1)) * length * 1e-3 * vsw / e
            noise = max(nxt, fxt)
            sens = rv in ("crystal", "analog", "reset")
            budget = (BUDGET_SENSITIVE if sens else BUDGET_DIGITAL) * inp.swing_v.get(vic, 3.3)
            if noise < budget * 0.1:
                continue
            row = {"aggressor": agg, "victim": vic, "victim_role": rv, "coupled_mm": round(length, 2),
                   "min_gap_mm": round(gap, 3), "layer": layer, "next_mv": round(nxt * 1000, 1),
                   "fext_mv": round(fxt * 1000, 1), "budget_mv": round(budget * 1000, 1),
                   "edge_basis": ebasis, "state": "fail" if noise > budget else "pass"}
            rep["crosstalk"].append(row)
    rep["crosstalk"].sort(key=lambda r: -max(r["next_mv"], r["fext_mv"]))

    # 4. Interference pre-compliance --------------------------------------------------------
    emc: dict[str, Any] = {}
    edges = [e for e in (edge_of(n)[0] for n in signal_nets) if e]
    fastest = min(edges) if edges else None
    if fastest:
        f = _knee_hz(fastest)
        er_eff = (st.geometry(st.copper[0]).get("er", 4.5) + 1) / 2
        lam20 = C_LIGHT / (f * math.sqrt(er_eff)) / 20 * 1000
        both = None
        if len(st.copper) >= 2:
            top = set(gplanes.by_layer.get(st.copper[0], {}))
            bot = set(gplanes.by_layer.get(st.copper[-1], {}))
            both = top & bot
        worst = 0.0
        if both and gvias:
            import numpy as np
            from scipy.spatial import cKDTree

            pts = np.array([((c[0] + 0.5) * RASTER, (c[1] + 0.5) * RASTER) for c in list(both)[::25]])
            tree = cKDTree(np.array([v.pos for v in gvias] + [q.pos for q in gpads_th]))
            dist, _ = tree.query(pts)
            worst = float(dist.max()) * 2 if len(dist) else 0.0
        emc["stitching"] = {"fastest_edge_s": fastest, "knee_mhz": round(f / 1e6, 1), "limit_mm": round(lam20, 1),
                            "widest_gap_mm": round(worst, 1) if both else None,
                            "state": "warn" if both and worst > lam20 else "pass",
                            "note": None if both else "no ground pour on both outer layers to stitch"}
        clocks = []
        for n in signal_nets:
            if inp.roles.get(n) == "clock":
                L = sum(map(_seg_len, tracks_by_net[n]))
                if L > lam20:
                    clocks.append({"net": n, "length_mm": round(L, 1), "limit_mm": round(lam20, 1)})
        emc["clock_antennas"] = clocks
    if inp.outline is not None:
        ring = inp.outline.outline
        near: list[dict[str, Any]] = []
        for n in signal_nets:
            if not (inp.roles.get(n) in ("fast", "clock") or n in pair_of):
                continue
            dmin = min((_dist_to_ring(q, ring) for t in tracks_by_net[n] for q, _ in _samples(t, 0.5)), default=None)
            if dmin is not None and dmin < EDGE_KEEP_MM:
                near.append({"net": n, "closest_mm": round(dmin, 2)})
        emc["near_edge"] = near
    unprot: list[dict[str, Any]] = []
    for pad in cu.pads:
        if pad.ref not in inp.connectors or pad.net in inp.ground or pad.net in inp.power or not pad.net:
            continue
        on_net = {q.ref for q in cu.pads if q.net == pad.net} - {pad.ref}
        by = sorted({inp.protection[r] for r in on_net if r in inp.protection})
        if not by:
            unprot.append({"ref": pad.ref, "pad": pad.num, "net": pad.net, "role": inp.roles.get(pad.net, "digital")})
    emc["unprotected_connector_pins"] = unprot
    emc["switching_loops"] = "not checked (no switching-regulator model yet)"
    rep["emc"] = emc

    if any(r["state"] == "fail" for r in rep["return_path"].values()) or \
            any(r["state"] == "fail" for r in rep["pairs"]) or any(r["state"] == "fail" for r in rep["crosstalk"]) or \
            any(r.get("state") == "fail" for r in rep["waveforms"].get("nets", {}).values()):
        rep["state"] = "fail"
    elif any(r["state"] == "incomplete" for r in rep["pairs"]):
        rep["state"] = "incomplete"
    warn = []
    if emc.get("stitching", {}).get("state") == "warn":
        warn.append("ground stitching gap wider than lambda/20")
    if emc.get("clock_antennas"):
        warn.append(f"{len(emc['clock_antennas'])} clock net(s) longer than lambda/20")
    if emc.get("near_edge"):
        warn.append(f"{len(emc['near_edge'])} fast net(s) within {EDGE_KEEP_MM:g} mm of the board edge")
    if unprot:
        warn.append(f"{len(unprot)} external connector pin(s) without protection or filtering")
    warn += [f"{n}: {', '.join(r['notes'])}" for n, r in rep["return_path"].items() if r["state"] == "warn"]
    warn += [f"{n}: {', '.join(r['notes'])}" for n, r in rep["waveforms"].get("nets", {}).items()
             if r.get("state") == "warn"]
    rep["warnings"] = warn
    return rep


def routed_path(cu: Copper, start: tuple[str, str], nets: set[str], series_r: dict[str, float]):
    """Edges from pad *start* (ref, pad) to the farthest other pad reachable over the routed
    tracks of *nets* and through the series resistors in *series_r*. Returns (path, end pad):
    path is a list of ("track", Track) / ("resistor", ref, ohms). None when the start is not
    connected to anything."""
    import heapq

    def key(p) -> tuple[int, int]:
        return (round(p[0] * 1000), round(p[1] * 1000))

    adj: dict[Any, list[tuple[Any, float, tuple]]] = defaultdict(list)
    for t in cu.tracks:
        if t.net in nets:
            a, b = key(t.a), key(t.b)
            adj[a].append((b, _seg_len(t), ("track", t)))
            adj[b].append((a, _seg_len(t), ("track", t)))
    pad_node: dict[tuple[str, str], Any] = {}
    for pd in cu.pads:
        if pd.net not in nets:
            continue
        node = ("pad", pd.ref, pd.num)
        pad_node[(pd.ref, pd.num)] = node
        x0, y0, x1, y1 = pd.bbox
        for t in cu.tracks:
            if t.net != pd.net:
                continue
            for q in (t.a, t.b):
                if x0 - 1e-3 <= q[0] <= x1 + 1e-3 and y0 - 1e-3 <= q[1] <= y1 + 1e-3:
                    adj[node].append((key(q), 0.0, ("pad",)))
                    adj[key(q)].append((node, 0.0, ("pad",)))
    for ref, ohms in series_r.items():
        ends = [n for (r, _num), n in pad_node.items() if r == ref]
        if len(ends) == 2:
            adj[ends[0]].append((ends[1], 0.0, ("resistor", ref, ohms)))
            adj[ends[1]].append((ends[0], 0.0, ("resistor", ref, ohms)))
    src = pad_node.get(start)
    if src is None or not adj.get(src):
        return None
    dist: dict[Any, float] = {src: 0.0}
    prev: dict[Any, tuple[Any, tuple]] = {}
    heap: list[tuple[float, int, Any]] = [(0.0, 0, src)]
    cnt = 0
    while heap:
        d, _, u = heapq.heappop(heap)
        if d > dist.get(u, float("inf")):
            continue
        for v, w, e in adj[u]:
            nd = d + w
            if nd < dist.get(v, float("inf")) - 1e-12:
                dist[v] = nd
                prev[v] = (u, e)
                cnt += 1
                heapq.heappush(heap, (nd, cnt, v))
    ends = [(dist[n], n) for n in pad_node.values() if n != src and n in dist and n[1] != start[0]]
    if not ends:
        return None
    _, end = max(ends)
    path: list[tuple] = []
    node = end
    while node != src:
        u, e = prev[node]
        if e[0] != "pad":
            path.append(e)
        node = u
    return list(reversed(path)), (end[1], end[2])


def _sections(path, geom, odd: dict[int, tuple[float, float]] | None, cu_mm: dict[str, float]):
    from openhac.compiler.waveform import Section, track_resistance

    out = []
    for e in path:
        if e[0] == "resistor":
            out.append(Section(0.0, 0.0, 0.0, r_ohm=float(e[2]), kind="resistor"))
            continue
        t = e[1]
        g = geom(t.layer)
        if odd is not None and id(t) in odd:
            z, ee = odd[id(t)]
        elif g["kind"] == "none":
            continue
        else:
            lp = line_params(g, t.width)
            z, ee = lp.z0(), lp.eps_eff()
        r = track_resistance(_seg_len(t), t.width, cu_mm.get(t.layer, 0.035))
        prev = out[-1] if out else None
        if prev is not None and prev.kind == "line" and abs(prev.z0 - z) < 0.5 and abs(prev.eps_eff - ee) < 0.01:
            prev.length_mm += _seg_len(t)
            prev.r_ohm += r
        else:
            out.append(Section(_seg_len(t), z, ee, r))
    return out


def _waveforms(inp: SiInputs, rep: dict, tracks_by_net, pair_of, odd, edge_of, geom) -> dict:
    import shutil

    from openhac.compiler.waveform import Driver, Load, coalesce, eye, step_response

    out: dict[str, Any] = {"nets": {}, "notes": []}
    if not inp.simulate:
        out["notes"].append("not simulated (simulate=False)")
        return out
    if shutil.which("ngspice") is None:
        out["notes"].append("ngspice not installed: no waveforms")
        return out
    nets_r = {r: ohms for r, ohms in inp.series_r.items()}
    # Nets joined through a series resistor simulate as one path.
    joined: dict[str, set[str]] = defaultdict(set)
    pad_nets: dict[str, set[str]] = defaultdict(set)
    for pd in inp.cu.pads:
        if pd.ref in nets_r and pd.net:
            pad_nets[pd.ref].add(pd.net)
    for nets in pad_nets.values():
        for n in nets:
            joined[n] |= nets
    covered: set[str] = set()  # nets already on a simulated path (e.g. past a series resistor)
    # Nets with their own driver first, so a path through a resistor starts at the real driver.
    for net in sorted(tracks_by_net, key=lambda n: (n not in inp.drivers, n)):
        role = inp.roles.get(net, "digital")
        pr = pair_of.get(net)
        if net in covered:
            continue
        if pr is not None and net != pr["p"]:
            if pr["p"] in tracks_by_net or any(pair_of.get(m) is pr for m in covered):
                continue
        if pr is None and role not in ("fast", "clock"):
            continue
        drv_pad = inp.drivers.get(net)
        if drv_pad is None:
            for n2 in joined.get(net, ()):  # driven from the far side of a series resistor
                drv_pad = drv_pad or inp.drivers.get(n2)
        row: dict[str, Any] = {"role": role, "notes": []}
        if drv_pad is None:
            row.update(state="not_run", notes=["no driver pin found (an output, or the MCU on a bus)"])
            out["nets"][net] = row
            continue
        drv_net = next((q.net for q in inp.cu.pads if (q.ref, q.num) == drv_pad), net)
        span = {net, drv_net} | joined.get(net, set()) | joined.get(drv_net, set())
        found = routed_path(inp.cu, drv_pad, span, nets_r)
        if found is None:
            row.update(state="not_run", notes=["driver pad not connected by routed copper"])
            out["nets"][net] = row
            continue
        path, end = found
        covered |= {e[1].net for e in path if e[0] == "track"}
        if pr is not None:  # the N leg and whatever lies past its series resistor
            covered |= {pr["n"]} | joined.get(pr["n"], set())
        secs = _sections(path, geom, odd if pr is not None else None, inp.cu.cu_mm)
        row["path"] = {"from": "/".join(drv_pad), "to": "/".join(end), "sections": len(secs),
                       "series_r": [e[1] for e in path if e[0] == "resistor"],
                       "length_mm": round(sum(x.length_mm for x in secs), 2)}
        try:
            if pr is not None:
                std = STANDARDS.get(pr.get("standard") or "") or {}
                edge = float(std.get("edge_s") or edge_of(net)[0] or 1e-9)
                secs = coalesce(secs, edge / 20)
                drv = Driver(v_high=1.0, edge_s=edge, r_out=float(std.get("r_drive") or DEFAULT_DRIVER_OHM),
                             basis=std.get("basis") or "assumed")
                load = Load(c_pf=1.0, r_term=float(std.get("r_term") or 0) or None)
                st = step_response(secs, drv, load)
                row.update(kind="pair (odd mode)", pair=pr.get("name"), step=st.metrics, driver=drv.basis)
                row["path"]["sections"] = len(secs)
                if std.get("bit_s"):
                    ey = eye(secs, drv, load, bit_s=float(std["bit_s"]), differential=True)
                    row["eye"] = ey.metrics
                    row["state"] = "fail" if ey.metrics["eye_width_ui"] < EYE_MIN_UI else "pass"
                    if row["state"] == "fail":
                        row["notes"].append(f"eye {ey.metrics['eye_width_ui']:.2f} UI wide at "
                                            f"{ey.metrics['bit_rate_mbps']:g} Mb/s")
                else:
                    row["state"] = "pass"
                if row["state"] == "pass" and st.metrics["overshoot_pct"] > 100 * OVERSHOOT_WARN:
                    row["state"] = "warn"
                    row["notes"].append(f"overshoot {st.metrics['overshoot_pct']:.0f}% at the far end"
                                        + ("" if std else " (no standard declared: driver and edge assumed)"))
            else:
                edge_e, basis = edge_of(net)
                edge = float(edge_e or 1e-9)
                secs = coalesce(secs, edge / 20)
                v = inp.swing_v.get(net, 3.3)
                drv = Driver(v_high=v, edge_s=edge, r_out=DEFAULT_DRIVER_OHM, basis=f"{DEFAULT_DRIVER_OHM:g} ohm "
                             f"(assumed), edge: {basis}")
                st = step_response(secs, drv, Load(c_pf=DEFAULT_RX_PF))
                m = st.metrics
                row.update(kind="single-ended", step=m, driver=drv.basis, state="pass")
                row["path"]["sections"] = len(secs)
                if m["recrosses_threshold"] or not m["reaches_vih"]:
                    row["state"] = "fail"
                    row["notes"].append("edge re-crosses the input threshold band (double clocking)"
                                        if m["reaches_vih"] else "never reaches VIH")
                elif m["overshoot_pct"] > 100 * OVERSHOOT_WARN:
                    row["state"] = "warn"
                    row["notes"].append(f"overshoot {m['overshoot_pct']:.0f}% of swing; a series resistor at the "
                                        "driver would damp it")
        except Exception as e:  # ngspice failure is a finding about the tool, not the board
            row.update(state="not_run", notes=[f"simulation failed: {e}"])
        out["nets"][net] = row
    return out


def _dist_to_ring(p, ring) -> float:
    best = float("inf")
    for a, b in zip(ring, ring[1:] + ring[:1]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        L2 = dx * dx + dy * dy or 1e-12
        s = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
        best = min(best, math.dist(p, (a[0] + s * dx, a[1] + s * dy)))
    return best


def report_markdown(rep: dict) -> str:
    L = ["# Signal integrity and interference pre-compliance", "", f"State: **{rep['state']}**", "",
         f"Stackup: {rep['stackup']['source']}", ""]
    if rep["pairs"]:
        L += ["## Pairs", "", "| Pair | Target | Zdiff (avg, range) | Coupled | Skew | Vias | Long? | State |",
              "|---|---|---|---|---|---|---|---|"]
        for r in rep["pairs"]:
            L.append(f"| {r['name']} | {r['target_ohm']:g} | {r.get('zdiff_avg_ohm')} {r.get('zdiff_range_ohm')} | "
                     f"{r.get('coupled_pct')}% | {r.get('skew_mm')} mm | {r.get('vias')} | "
                     f"{r.get('electrically_long')} | {r['state']} |")
        L += [""] + [f"- {r['name']}: {n}" for r in rep["pairs"] for n in r["notes"]] + [""]
    bad = {n: r for n, r in rep["return_path"].items() if r["state"] != "pass"}
    L += ["## Return paths", "", f"{len(rep['return_path'])} signal nets; {len(bad)} with findings.", ""]
    if bad:
        L += ["| Net | Role | Over plane | Beside ground | Longest unreferenced | Splits | State | Notes |",
              "|---|---|---|---|---|---|---|---|"]
        for n, r in sorted(bad.items()):
            L.append(f"| {n} | {r['role']} | {r['over_plane_pct']}% | {r['beside_ground_pct']}% | "
                     f"{r['longest_unreferenced_mm']} mm | {', '.join(r['splits_crossed'])} | {r['state']} | "
                     f"{'; '.join(r['notes'])} |")
        L.append("")
    if rep["crosstalk"]:
        L += ["## Crosstalk", "", "| Aggressor | Victim | Coupled | Gap | NEXT | FEXT | Budget | State |",
              "|---|---|---|---|---|---|---|---|"]
        for r in rep["crosstalk"][:40]:
            L.append(f"| {r['aggressor']} | {r['victim']} ({r['victim_role']}) | {r['coupled_mm']} mm | "
                     f"{r['min_gap_mm']} mm | {r['next_mv']} mV | {r['fext_mv']} mV | {r['budget_mv']} mV | {r['state']} |")
        L.append("")
    L += ["## Interference pre-compliance (not an emissions prediction)", ""]
    for w in rep.get("warnings", []):
        L.append(f"- {w}")
    L += ["", "## Assumptions", ""] + [f"- {a}" for a in rep["assumptions"]]
    return "\n".join(L) + "\n"
