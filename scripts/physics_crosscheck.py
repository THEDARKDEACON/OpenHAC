#!/usr/bin/env python3
"""Cross-check OpenHaC's physics against independent closed-form references, over a sweep.

Each comparison uses formulas written here from their published sources, not OpenHaC's own code:

* microstrip Z0 (t -> 0): Hammerstad 1975 as given in Pozar, *Microwave Engineering* 4th ed.,
  eq. 3.196-3.197 (~1 % for 0.05 < w/h < 20), and the classic IPC-2141 formula
  ``87/sqrt(er+1.41) ln(5.98h/(0.8w+t))`` (stated valid for 0.1 < w/h < 2.0, ~5-10 %).
* stripline Z0 (t -> 0): Cohn's exact conformal-mapping result ``30 pi/sqrt(er) K(k')/K(k)``,
  ``k = sech(pi w / 2b)``; IPC-2141 ``60/sqrt(er) ln(1.9 b/(0.8w+t))`` for finite t.
* edge-coupled microstrip Zdiff: OpenHaC's 2-D field solver (``field2d``, which the compile uses to
  size pairs) is the reference for the public IPC-2141A closed form ``diff_microstrip_zdiff``. The
  field solver is itself checked against Pozar above (single line, t -> 0) and, for pairs, against
  its uncoupled limit: at gap = 10 h, Zdiff must approach twice the single line's Z0.
* trace current: IPC-2221 ``I = k dT^0.44 A^0.725`` (k = 0.048 external, 0.024 internal). No
  IPC-2152 reference is included: its charts are not available here in a form that can be checked.
* DC resistance: ``R = rho L / (w t)`` with rho(T) of annealed copper, against the power-integrity
  mesh (tracks, and a filled zone between full-width contacts: ``rho/t * L/W``).
* board temperature: the thermal mesh against (a) uniform heating, ``dT = P / (2 h A)``, and (b) a
  point source on a wide plate, the fin solution ``dT(r) = P / (2 pi G) K0(r / lambda)``,
  ``lambda = sqrt(G / 2h)``, ``G`` the sheet's in-plane conductance.
* clearance: OpenHaC's IPC-2221B table against Table 6-1 (B1 internal, B2 external uncoated).

    python3 scripts/physics_crosscheck.py -o /tmp/physics      # writes physics-crosscheck.{json,md}
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_REPO))

ETA0 = 376.730313668

# ---------------------------------------------------------------------------------------------
# Independent references
# ---------------------------------------------------------------------------------------------


def pozar_microstrip(w: float, h: float, er: float) -> float:
    ee = (er + 1) / 2 + (er - 1) / 2 / math.sqrt(1 + 12 * h / w)
    u = w / h
    if u <= 1:
        return 60 / math.sqrt(ee) * math.log(8 / u + u / 4)
    return 120 * math.pi / (math.sqrt(ee) * (u + 1.393 + 0.667 * math.log(u + 1.444)))


def ipc2141_microstrip(w: float, h: float, t: float, er: float) -> float:
    return 87 / math.sqrt(er + 1.41) * math.log(5.98 * h / (0.8 * w + t))


def _K(k: float) -> float:
    from scipy.special import ellipk

    return float(ellipk(k * k))  # scipy takes m = k^2


def cohn_stripline(w: float, b: float, er: float) -> float:
    k = 1 / math.cosh(math.pi * w / (2 * b))
    kp = math.tanh(math.pi * w / (2 * b))
    return 30 * math.pi / math.sqrt(er) * _K(k) / _K(kp)


def ipc2141_stripline(w: float, b: float, t: float, er: float) -> float:
    return 60 / math.sqrt(er) * math.log(1.9 * b / (0.8 * w + t))


def ipc2221_amps(width_mm: float, oz: float, dt: float, external: bool = True) -> float:
    area = (width_mm / 0.0254) * oz * 1.378
    return (0.048 if external else 0.024) * dt ** 0.44 * area ** 0.725


def ipc2221b_clearance(volts: float, column: str) -> float:
    """IPC-2221B Table 6-1, B1 (internal), B2 (external uncoated <= 3050 m), B4 (external coated)."""
    rows = [(15, 0.05, 0.1, 0.05), (30, 0.05, 0.1, 0.05), (50, 0.1, 0.6, 0.13), (100, 0.1, 0.6, 0.13),
            (150, 0.2, 0.6, 0.4), (170, 0.2, 1.25, 0.4), (250, 0.2, 1.25, 0.4), (300, 0.2, 1.25, 0.4),
            (500, 0.25, 2.5, 0.8)]
    col = {"B1": 1, "B2": 2, "B4": 3}[column]
    for r in rows:
        if volts <= r[0]:
            return r[col]
    per_v = {"B1": 0.0025, "B2": 0.005, "B4": 0.00305}[column]
    return rows[-1][col] + (volts - 500) * per_v


# ---------------------------------------------------------------------------------------------
# Comparisons
# ---------------------------------------------------------------------------------------------


def _band(errs: list[float]) -> dict:
    a = [abs(e) for e in errs]
    return {"n": len(errs), "min_pct": round(min(errs), 2), "max_pct": round(max(errs), 2),
            "max_abs_pct": round(max(a), 2), "mean_abs_pct": round(sum(a) / len(a), 2)}


def _pct(got: float, ref: float) -> float:
    return 100.0 * (got - ref) / ref


def check_microstrip(quick: bool) -> dict:
    from openhac.compiler import field2d
    from openhac.compiler.impedance import microstrip_z0
    from openhac.rf.geometry import Substrate

    hs = [0.2, 1.0] if quick else [0.1, 0.2, 0.36, 1.0, 1.6]
    us = [0.2, 1.0, 4.0] if quick else [0.1, 0.25, 0.5, 1.0, 2.0, 4.0, 8.0]
    ers = [4.3] if quick else [3.0, 4.3, 10.0]
    hj, fs, ipc, hj_t, rows = [], [], [], [], []
    for h in hs:
        for u in us:
            for er in ers:
                w = u * h
                ref = pozar_microstrip(w, h, er)
                z_hj = microstrip_z0(w, Substrate(er=er, h_mm=h, t_mm=0.0))
                z_fs = field2d.solve(field2d.microstrip(w, h, h * 1e-3, er)).z0()
                hj.append(_pct(z_hj, ref))
                fs.append(_pct(z_fs, ref))
                row = {"h": h, "w": round(w, 4), "er": er, "pozar": round(ref, 2), "hj": round(z_hj, 2),
                       "field2d": round(z_fs, 2)}
                # The compile's own model with its thickness correction, against the field solver
                # at the same 35 um copper (Pozar has no thickness term).
                z_fs_t = field2d.solve(field2d.microstrip(w, h, 0.035, er)).z0()
                z_hj_t = microstrip_z0(w, Substrate(er=er, h_mm=h, t_mm=0.035))
                hj_t.append(_pct(z_hj_t, z_fs_t))
                row["hj_t35um"], row["field2d_t35um"] = round(z_hj_t, 2), round(z_fs_t, 2)
                if 0.1 <= u <= 2.0:
                    z_ipc = ipc2141_microstrip(w, h, 0.035, er)
                    ipc.append(_pct(z_ipc, z_fs_t))
                    row["ipc2141_t35um"] = round(z_ipc, 2)
                rows.append(row)
    return {"reference": "Pozar eq. 3.196-3.197 (t = 0); IPC-2141 and the compile's thickness-corrected model vs field solver at t = 35 um",
            "compile_hj_vs_pozar": _band(hj), "field2d_vs_pozar": _band(fs),
            "ipc2141_vs_field2d": _band(ipc), "compile_hj_t35um_vs_field2d": _band(hj_t), "rows": rows}


def check_stripline(quick: bool) -> dict:
    from openhac.compiler import field2d
    from openhac.compiler.impedance import stripline_z0
    from openhac.rf.geometry import Substrate

    bs = [0.5, 1.0] if quick else [0.3, 0.5, 1.0, 1.6]
    ratios = [0.1, 0.5, 2.0] if quick else [0.1, 0.25, 0.5, 1.0, 2.0]
    wh, fs, rows = [], [], []
    for b in bs:
        for r in ratios:
            w = r * b
            ref = cohn_stripline(w, b, 4.3)
            z_w = stripline_z0(w, Substrate(er=4.3, h_mm=b / 2, t_mm=0.0))
            z_fs = field2d.solve(field2d.stripline(w, b, b * 1e-3, 4.3)).z0()
            wh.append(_pct(z_w, ref))
            fs.append(_pct(z_fs, ref))
            rows.append({"b": b, "w": round(w, 4), "cohn": round(ref, 2), "wheeler": round(z_w, 2),
                         "field2d": round(z_fs, 2)})
    return {"reference": "Cohn exact (t = 0), er 4.3", "compile_wheeler_vs_cohn": _band(wh),
            "field2d_vs_cohn": _band(fs), "rows": rows}


def check_diff_pair(quick: bool) -> dict:
    from openhac.compiler import field2d
    from openhac.compiler.impedance import diff_microstrip_zdiff
    from openhac.rf.geometry import Substrate

    hs = [0.2] if quick else [0.1, 0.2, 0.36]
    errs, rows = [], []
    for h in hs:
        for u in ([0.5, 1.5] if quick else [0.5, 1.0, 1.5, 2.0]):
            for s in ([0.5, 2.0] if quick else [0.25, 0.5, 1.0, 2.0, 3.0]):
                w, g = u * h, s * h
                z_c = diff_microstrip_zdiff(w, g, Substrate(er=4.3, h_mm=h, t_mm=0.035))
                z_f = field2d.solve(field2d.microstrip(w, h, 0.035, 4.3, gap=g, n=2)).z_diff()
                errs.append(_pct(z_c, z_f))
                rows.append({"h": h, "w": round(w, 3), "gap": round(g, 3), "ipc2141a": round(z_c, 2),
                             "field2d": round(z_f, 2)})
    limit = []
    for h in hs:
        for u in ([1.0] if quick else [0.5, 1.0, 2.0]):
            w = u * h
            # Same conductor thickness on both sides: Pozar is a t = 0 result, and 35 um on a thin
            # dielectric lowers Z0 by up to ~10 %, so the uncoupled limit is 2 x the single line.
            z_f = field2d.solve(field2d.microstrip(w, h, 0.035, 4.3, gap=10 * h, n=2)).z_diff()
            limit.append(_pct(z_f, 2 * field2d.solve(field2d.microstrip(w, h, 0.035, 4.3)).z0()))

    def in_range(r: dict) -> bool:
        return r["w"] >= r["h"] - 1e-9 and r["gap"] >= r["h"] - 1e-9

    ranged = [_pct(r["ipc2141a"], r["field2d"]) for r in rows if in_range(r)]
    return {"reference": "field2d (2-D finite volume, used by the compile to size pairs) vs the public IPC-2141A "
                         "closed form; field2d pair at gap = 10 h vs 2 x its single line",
            "ipc2141a_vs_field2d": _band(errs), "ipc2141a_vs_field2d_w_and_gap_ge_h": _band(ranged),
            "field2d_uncoupled_pair_vs_2x_single": _band(limit), "rows": rows}


def check_current(quick: bool) -> dict:
    from openhac.core.physics import ipc2221_width_mm, via_current_capacity_a

    e221, rows = [], []
    for amps in [0.25, 0.5, 1.0, 2.0, 3.0, 5.0, 10.0]:
        for dt in [10.0, 20.0, 30.0]:
            w = ipc2221_width_mm(amps, temp_rise_c=dt, min_width_mm=0.0)
            e221.append(_pct(ipc2221_amps(w, 1.0, dt), amps))
            rows.append({"amps": amps, "dt": dt, "ipc2221_mm": round(w, 4)})
    via = via_current_capacity_a(0.3, plating_um=25.0, temp_rise_c=10.0)
    via_ref = 0.024 * 10 ** 0.44 * (math.pi * (0.3 / 0.0254 + 25 / 25.4) * (25 / 25.4)) ** 0.725
    return {"reference": "IPC-2221 eq. 6-4 (same constants)",
            "compile_width_vs_ipc2221": _band(e221),
            "via_0p3mm_25um_amps": {"compile": round(via, 3), "ipc2221_barrel_outer_area": round(via_ref, 3)},
            "rows": rows}


def check_resistance(quick: bool) -> dict:
    from openhac.compiler.power_mesh import Copper, Fill, Pad, Track, build_mesh, rho_cu, solve_meshes

    work = Path(tempfile.mkdtemp(prefix="oh_phys_"))
    errs, rows = [], []
    for w, L in [(0.25, 10.0), (0.5, 25.0), (1.0, 40.0), (2.0, 20.0)]:
        cu = Copper(layers=["F.Cu"], cu_mm={"F.Cu": 0.035})
        cu.tracks.append(Track("N", "F.Cu", (0.0, 0.0), (L, 0.0), w))
        cu.pads += [Pad("A", "1", "N", (0.0, 0.0), (-0.01, -0.01, 0.01, 0.01), ("F.Cu",)),
                    Pad("B", "1", "N", (L, 0.0), (L - 0.01, -0.01, L + 0.01, 0.01), ("F.Cu",))]
        m = build_mesh(cu, "N", temp_c=25.0)
        a, b = m.pad_nodes[("A", "1")][0], m.pad_nodes[("B", "1")][0]
        v = solve_meshes([(m, [a], {b: -1.0})], [(0, b)], work)[(0, b)]
        ref = rho_cu(25.0) * (L * 1e-3) / (w * 1e-3 * 0.035e-3)
        errs.append(_pct(abs(v), ref))
        rows.append({"kind": "track", "w": w, "L": L, "mesh_ohm": round(abs(v), 6), "ref_ohm": round(ref, 6)})
    zerr = []
    for W, L, pitch in [(5.0, 20.0, 0.25), (10.0, 30.0, 0.25), (10.0, 30.0, 0.5)]:
        cu = Copper(layers=["F.Cu"], cu_mm={"F.Cu": 0.035})
        cu.fills.append(Fill("N", "F.Cu", ((0, 0), (L, 0), (L, W), (0, W))))
        cu.pads += [Pad("A", "1", "N", (0.1, W / 2), (0.0, 0.0, 0.2, W), ("F.Cu",)),
                    Pad("B", "1", "N", (L - 0.1, W / 2), (L - 0.2, 0.0, L, W), ("F.Cu",))]
        m = build_mesh(cu, "N", pitch_mm=pitch, temp_c=25.0)
        a, b = m.pad_nodes[("A", "1")][0], m.pad_nodes[("B", "1")][0]
        v = solve_meshes([(m, [a], {b: -1.0})], [(0, b)], work)[(0, b)]
        ref = rho_cu(25.0) / 0.035e-3 * ((L - 0.4) / W)
        zerr.append(_pct(abs(v), ref))
        rows.append({"kind": "zone", "W": W, "L": L, "pitch": pitch, "mesh_ohm": round(abs(v), 6),
                     "ref_ohm": round(ref, 6)})
    return {"reference": "R = rho L / (w t), annealed copper at 25 C; zone: sheet resistance x squares",
            "track_mesh_vs_analytic": _band(errs), "zone_mesh_vs_analytic": _band(zerr), "rows": rows}


def check_thermal(quick: bool) -> dict:
    from scipy.special import k0

    from openhac.compiler.board_thermal import ThermalParams, solve_board_thermal
    from openhac.compiler.power_mesh import Copper, Fill, Pad

    work = Path(tempfile.mkdtemp(prefix="oh_therm_"))
    P = ThermalParams(pitch_mm=1.0)
    out: dict = {"reference": "uniform heating dT = P/(2hA); point source: fin solution K0(r/lambda)"}
    # (a) uniform: heat spread over every cell of a 40 x 40 mm two-layer board.
    S = 40.0
    cu = Copper(layers=["F.Cu", "B.Cu"], cu_mm={"F.Cu": 0.035, "B.Cu": 0.035}, board_mm=1.6)
    pads, power = [], {}
    for i in range(int(S)):
        for j in range(int(S)):
            ref = f"H{i}_{j}"
            pads.append(Pad(ref, "1", "", (i + 0.5, j + 0.5), (i + 0.05, j + 0.05, i + 0.95, j + 0.95), ("F.Cu",)))
            power[ref] = 1.0 / (S * S)
    cu.pads = pads
    outline = Fill("", "", ((0, 0), (S, 0), (S, S), (0, S)))
    r = solve_board_thermal(cu, outline, power, work, params=P)
    rise = max(v for k, v in r.rise_k.items())
    ref = 1.0 / (2 * P.h * (S * 1e-3) ** 2)
    out["uniform_1W_40mm"] = {"mesh_k": round(rise, 3), "analytic_k": round(ref, 3), "err_pct": round(_pct(rise, ref), 2)}
    # (b) point source, 1 W in the middle of a 200 x 200 mm board with full copper on both faces.
    S = 120.0 if quick else 200.0
    cu = Copper(layers=["F.Cu", "B.Cu"], cu_mm={"F.Cu": 0.035, "B.Cu": 0.035}, board_mm=1.6)
    from openhac.compiler.power_mesh import Fill as F

    cu.fills = [F("GND", lay, ((0, 0), (S, 0), (S, S), (0, S))) for lay in ("F.Cu", "B.Cu")]
    c = S / 2
    cu.pads = [Pad("U1", "1", "GND", (c, c), (c - 1, c - 1, c + 1, c + 1), ("F.Cu",))]
    r = solve_board_thermal(cu, Fill("", "", ((0, 0), (S, 0), (S, S), (0, S))), {"U1": 1.0}, work, params=P)
    G = 2 * P.k_cu * 0.035e-3 + P.k_fr4_xy * 1.6e-3  # W/K per square, both layers in parallel
    lam = math.sqrt(G / (2 * P.h))
    errs, rows = [], []
    for d in (5.0, 10.0, 20.0, 30.0):
        ix, iy = int((c + d) // 1.0), int(c // 1.0)
        got = (r.rise_k.get(("F.Cu", ix, iy)) + r.rise_k.get(("B.Cu", ix, iy))) / 2
        rr = (ix + 0.5 - c) * 1e-3
        want = 1.0 / (2 * math.pi * G) * float(k0(rr / lam))
        errs.append(_pct(got, want))
        rows.append({"r_mm": round(rr * 1e3, 2), "mesh_k": round(got, 3), "fin_k": round(want, 3)})
    out["point_source_fin"] = {"lambda_mm": round(lam * 1e3, 1), **_band(errs), "rows": rows}
    return out


def check_clearance(quick: bool) -> dict:
    from openhac.core.safety_tables import clearance_mm_ipc2221

    rows, worst = [], {"external": 0.0, "internal": 0.0}
    for v in [10, 15, 24, 30, 40, 48, 50, 60, 100, 120, 150, 160, 230, 300, 400, 500, 700, 1000]:
        ext = clearance_mm_ipc2221(v, location="external")
        inn = clearance_mm_ipc2221(v, location="internal")
        r_ext, r_int = ipc2221b_clearance(v, "B2"), ipc2221b_clearance(v, "B1")
        worst["external"] = min(worst["external"], _pct(ext, r_ext))
        worst["internal"] = min(worst["internal"], _pct(inn, r_int))
        rows.append({"volts": v, "external": round(ext, 3), "B2": r_ext, "internal": round(inn, 3), "B1": r_int})
    return {"reference": "IPC-2221B Table 6-1 (B1 internal, B2 external uncoated)",
            "most_unsafe_external_pct": round(worst["external"], 1),
            "most_unsafe_internal_pct": round(worst["internal"], 1), "rows": rows}


CHECKS = {"microstrip": check_microstrip, "stripline": check_stripline, "diff_pair": check_diff_pair,
          "current": check_current, "resistance": check_resistance, "thermal": check_thermal,
          "clearance": check_clearance}


def run(quick: bool = False, only: list[str] | None = None) -> dict:
    return {k: fn(quick) for k, fn in CHECKS.items() if not only or k in only}


def _md(rep: dict) -> str:
    lines = ["# Physics cross-check", ""]
    for name, r in rep.items():
        lines.append(f"## {name}\n\n{r.get('reference', '')}\n")
        for k, v in r.items():
            if k in ("rows", "reference"):
                continue
            lines.append(f"- {k}: {json.dumps(v)}")
        lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("-o", "--output", required=True)
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--only", default="")
    a = ap.parse_args(argv)
    rep = run(a.quick, [s for s in a.only.split(",") if s])
    out = Path(a.output)
    out.mkdir(parents=True, exist_ok=True)
    (out / "physics-crosscheck.json").write_text(json.dumps(rep, indent=2) + "\n")
    md = _md(rep)
    (out / "physics-crosscheck.md").write_text(md)
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
