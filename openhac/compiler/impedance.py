"""SIG-010 — controlled-impedance solver for the compile path.

Closed-form models (quasi-static; no dispersion, roughness or solder mask):

* microstrip  — Hammerstad & Jensen (1980) with thickness correction; ~1% vs. field
  solvers for 0.05 < w/h < 20.
* stripline   — Wheeler (1978) symmetric stripline with finite thickness; ~1%.
* cpw         — coplanar waveguide on a finite substrate, no bottom ground
  (conformal mapping, exact elliptic integrals).
* gcpw        — conductor-backed (grounded) CPW: the usual case on a PCB with a
  ground plane under the line (conformal mapping, exact elliptic integrals).
* diff_pair   — edge-coupled microstrip, IPC-2141A coupling approximation
  ``Zdiff = 2·Z0·(1 − 0.48·exp(−0.96·s/h))``; ~±10%. Treat as a starting point and
  confirm with the fab's stackup calculator.

Every solver searches over a bounded geometry range and raises
:class:`ImpedanceTargetError` when the target is not reachable, instead of returning
the search bound as if it were a solution. Results report the impedance the returned
geometry actually achieves.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from typing import Any

from openhac.rf.geometry import Substrate

logger = logging.getLogger("openhac.impedance")

#: Narrowest/widest geometry the solvers will return (mm).
MIN_FEATURE_MM = 0.05
MAX_FEATURE_MM = 20.0


class ImpedanceTargetError(ValueError):
    """The requested impedance cannot be met within the solver's geometry range."""


# --------------------------------------------------------------------------------------
# Numerical helpers
# --------------------------------------------------------------------------------------


def _agm(a: float, b: float) -> float:
    for _ in range(200):
        if abs(a - b) <= 1e-15 * a:
            break
        a, b = (a + b) / 2.0, math.sqrt(a * b)
    return a


def ellipk(k: float) -> float:
    """Complete elliptic integral of the first kind K(k) (modulus *k*), via the AGM."""
    if not 0.0 <= k < 1.0:
        raise ValueError(f"elliptic modulus must be in [0, 1), got {k}")
    return math.pi / (2.0 * _agm(1.0, math.sqrt((1.0 - k) * (1.0 + k))))


def _k_ratio(k: float, kp: float | None = None) -> float:
    """K(k) / K(k') with k' = sqrt(1 − k²) (pass *kp* when it is known more precisely).

    Uses K(k) = π / (2·agm(1, k')) and K(k') = π / (2·agm(1, k)), which stays accurate
    when k or k' approaches 0 (very wide or very narrow geometry on thin dielectrics).
    """
    if kp is None:
        if not 0.0 < k < 1.0:
            raise ValueError(f"elliptic modulus must be in (0, 1), got {k}")
        kp = math.sqrt((1.0 - k) * (1.0 + k))
    return _agm(1.0, k) / _agm(1.0, kp)


def _log_cosh(x: float) -> float:
    return x + math.log1p(math.exp(-2.0 * x)) - math.log(2.0)


def _log_sinh(x: float) -> float:
    return x + math.log1p(-math.exp(-2.0 * x)) - math.log(2.0)


def _solve_monotonic(
    z_of: Callable[[float], float],
    target: float,
    lo: float,
    hi: float,
    *,
    what: str,
) -> float:
    """Bisect *x* in [lo, hi] for ``z_of(x) == target``; *z_of* must be monotonic."""
    z_lo, z_hi = z_of(lo), z_of(hi)
    zmin, zmax = min(z_lo, z_hi), max(z_lo, z_hi)
    if not zmin <= target <= zmax:
        raise ImpedanceTargetError(
            f"{what}: {target:.1f} Ω is outside the reachable range "
            f"{zmin:.1f}–{zmax:.1f} Ω for geometry {lo:g}–{hi:g} mm on this stackup."
        )
    increasing = z_hi > z_lo
    for _ in range(100):
        mid = (lo + hi) / 2.0
        if (z_of(mid) < target) == increasing:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-7:
            break
    return (lo + hi) / 2.0


# --------------------------------------------------------------------------------------
# Forward models: geometry -> impedance
# --------------------------------------------------------------------------------------


def microstrip_z0(w_mm: float, sub: Substrate) -> float:
    """Microstrip characteristic impedance (Ω), Hammerstad & Jensen with thickness."""
    h, t, er = sub.h_mm, sub.t_mm, sub.er
    u = w_mm / h

    def z01(x: float) -> float:
        f = 6.0 + (2.0 * math.pi - 6.0) * math.exp(-((30.666 / x) ** 0.7528))
        return 60.0 * math.log(f / x + math.sqrt(1.0 + (2.0 / x) ** 2))

    def eps_e(x: float) -> float:
        a = 1.0 + math.log((x**4 + (x / 52.0) ** 2) / (x**4 + 0.432)) / 49.0 + math.log(
            1.0 + (x / 18.1) ** 3
        ) / 18.7
        b = 0.564 * ((er - 0.9) / (er + 3.0)) ** 0.053
        return (er + 1.0) / 2.0 + (er - 1.0) / 2.0 * (1.0 + 10.0 / x) ** (-a * b)

    if t > 0:
        tn = t / h
        coth = 1.0 / math.tanh(math.sqrt(6.517 * u))
        du1 = tn / math.pi * math.log(1.0 + 4.0 * math.e / (tn * coth**2))
        dur = 0.5 * (1.0 + 1.0 / math.cosh(math.sqrt(er - 1.0))) * du1
        u1, ur = u + du1, u + dur
    else:
        u1 = ur = u
    eff = eps_e(ur) * (z01(u1) / z01(ur)) ** 2
    return z01(ur) / math.sqrt(eff)


def stripline_z0(w_mm: float, sub: Substrate) -> float:
    """Symmetric stripline impedance (Ω), Wheeler with finite thickness.

    ``sub.h_mm`` is the dielectric between the trace and *each* plane, so the plane
    spacing is ``b = 2·h + t``.
    """
    t, er = sub.t_mm, sub.er
    b = 2.0 * sub.h_mm + t
    if t > 0:
        x = t / b
        m = 2.0 / (1.0 + (2.0 / 3.0) * x / (1.0 - x))
        dw = (x / (math.pi * (1.0 - x))) * (
            1.0
            - 0.5
            * math.log((x / (2.0 - x)) ** 2 + ((0.0796 * x) / (w_mm / b + 1.1 * x)) ** m)
        )
        w_eff = w_mm / (b - t) + dw
    else:
        w_eff = w_mm / b
    inv = 1.0 / w_eff
    return (30.0 / math.sqrt(er)) * math.log(
        1.0 + (4.0 / math.pi) * inv * ((8.0 / math.pi) * inv + math.sqrt(((8.0 / math.pi) * inv) ** 2 + 6.27))
    )


def cpw_z0(w_mm: float, gap_mm: float, sub: Substrate) -> float:
    """Coplanar waveguide (no bottom ground) on a substrate of height h (Ω)."""
    h, er = sub.h_mm, sub.er
    a, b = w_mm / 2.0, w_mm / 2.0 + gap_mm
    k0 = a / b
    k1 = math.sinh(math.pi * a / (2.0 * h)) / math.sinh(math.pi * b / (2.0 * h))
    eff = 1.0 + (er - 1.0) / 2.0 * _k_ratio(k1) / _k_ratio(k0)
    return 30.0 * math.pi / math.sqrt(eff) / _k_ratio(k0)


def gcpw_z0(w_mm: float, gap_mm: float, sub: Substrate) -> float:
    """Conductor-backed (grounded) coplanar waveguide (Ω)."""
    h, er = sub.h_mm, sub.er
    a, b = w_mm / 2.0, w_mm / 2.0 + gap_mm
    r0 = _k_ratio(a / b)
    xa, xb = math.pi * a / (2.0 * h), math.pi * b / (2.0 * h)
    k3 = math.tanh(xa) / math.tanh(xb)
    # 1 − k3 = sinh(xb − xa) / (cosh(xa)·sinh(xb)); the direct form rounds to 0 once tanh saturates.
    one_minus = math.exp(math.log(math.sinh(xb - xa)) - _log_cosh(xa) - _log_sinh(xb))
    r3 = _k_ratio(k3, math.sqrt(one_minus * (2.0 - one_minus)))
    q = r3 / r0
    eff = (1.0 + er * q) / (1.0 + q)
    return 60.0 * math.pi / math.sqrt(eff) / (r0 + r3)


def diff_microstrip_zdiff(w_mm: float, gap_mm: float, sub: Substrate) -> float:
    """Edge-coupled microstrip differential impedance (Ω), IPC-2141A closed form.

    Against a 2-D field solve (``scripts/physics_crosscheck.py``): −3 % to +10 % for
    ``w ≥ h`` and ``gap ≥ h``, but it overstates Zdiff by up to +50 % for narrow or tightly
    coupled pairs (``w < h`` or ``gap < h/2``). The compile sizes pairs with the field solve
    (:func:`size_pair_on_stackup`); use this only as a quick estimate."""
    return 2.0 * microstrip_z0(w_mm, sub) * (1.0 - 0.48 * math.exp(-0.96 * gap_mm / sub.h_mm))


# --------------------------------------------------------------------------------------
# Solvers: impedance -> geometry
# --------------------------------------------------------------------------------------


def _substrate_from_board(board, layer: str = "F.Cu") -> Substrate:
    """Outer-layer microstrip substrate from the board's stackup (``openhac.compiler.stackup``:
    declared, else the stated default for its layer count). A legacy ``board.stackup`` dict
    with ``er`` / ``h_mm`` / ``t_mm`` still wins when present."""
    stack = getattr(board, "stackup", None)
    if isinstance(stack, dict) and stack:
        er = float(stack.get("er") or stack.get("dk") or 4.4)
        h = float(stack.get("h_mm") or stack.get("dielectric_mm") or 0.2)
        t = float(stack.get("t_mm") or stack.get("copper_mm") or 0.035)
        return Substrate(er=er, h_mm=h, t_mm=t)
    from openhac.compiler.stackup import board_stackup

    g = board_stackup(board).geometry(layer)
    if g["kind"] != "microstrip":
        return Substrate()
    return Substrate(er=float(g["er"]), h_mm=float(g["h_mm"]), t_mm=float(g["t_mm"]))


def solve_microstrip_width_mm(z0: float, substrate: Substrate | None = None) -> float:
    sub = substrate or Substrate()
    return _solve_monotonic(
        lambda w: microstrip_z0(w, sub), float(z0), MIN_FEATURE_MM, MAX_FEATURE_MM, what="microstrip"
    )


def solve_stripline_width_mm(z0: float, substrate: Substrate | None = None) -> float:
    sub = substrate or Substrate()
    return _solve_monotonic(
        lambda w: stripline_z0(w, sub), float(z0), MIN_FEATURE_MM, MAX_FEATURE_MM, what="stripline"
    )


#: Default coplanar gap when solving for width (mm): comfortably above typical fab minimums.
DEFAULT_COPLANAR_GAP_MM = 0.15


def _solve_coplanar(
    z_fn: Callable[[float, float, Substrate], float],
    z0: float,
    sub: Substrate,
    width_mm: float | None,
    gap_mm: float | None,
    what: str,
) -> dict[str, float]:
    """Fix one dimension and solve the other: gap given *width_mm*, else width at *gap_mm*."""
    if width_mm:
        w = float(width_mm)
        gap = _solve_monotonic(lambda g: z_fn(w, g, sub), float(z0), MIN_FEATURE_MM, 5.0, what=what)
    else:
        gap = float(gap_mm or DEFAULT_COPLANAR_GAP_MM)
        w = _solve_monotonic(lambda x: z_fn(x, gap, sub), float(z0), MIN_FEATURE_MM, MAX_FEATURE_MM, what=what)
    return {"width_mm": w, "gap_mm": gap, "z0_ohm": z_fn(w, gap, sub)}


def solve_cpw_mm(
    z0: float,
    substrate: Substrate | None = None,
    *,
    width_mm: float | None = None,
    gap_mm: float | None = None,
) -> dict[str, float]:
    """CPW (no bottom ground): width at a fixed gap, or gap at a fixed *width_mm*."""
    return _solve_coplanar(cpw_z0, z0, substrate or Substrate(), width_mm, gap_mm, "cpw")


def solve_gcpw_mm(
    z0: float,
    substrate: Substrate | None = None,
    *,
    width_mm: float | None = None,
    gap_mm: float | None = None,
) -> dict[str, float]:
    """Grounded CPW: width at a fixed gap, or gap at a fixed *width_mm*."""
    return _solve_coplanar(gcpw_z0, z0, substrate or Substrate(), width_mm, gap_mm, "gcpw")


def solve_diff_pair_mm(
    zdiff: float,
    substrate: Substrate | None = None,
    *,
    gap_ratio: float = 1.0,
) -> dict[str, float | str]:
    """Edge-coupled microstrip width for *zdiff* with ``gap = gap_ratio · width``, from the
    IPC-2141A closed form (see :func:`diff_microstrip_zdiff` for its error band).
    ``in_validated_range`` is false when the result has ``w < h`` or ``gap < h``, where the
    closed form overstates Zdiff by more than 10 %; size such pairs with
    :func:`size_pair_on_stackup` instead."""
    sub = substrate or Substrate()
    ratio = float(gap_ratio)
    w = _solve_monotonic(
        lambda x: diff_microstrip_zdiff(x, ratio * x, sub),
        float(zdiff),
        MIN_FEATURE_MM,
        MAX_FEATURE_MM,
        what="diff pair",
    )
    gap = ratio * w
    in_range = w >= sub.h_mm and gap >= sub.h_mm
    if not in_range:
        logger.warning("solve_diff_pair_mm: w=%.3f mm, gap=%.3f mm on h=%.3f mm is outside the range where the "
                       "IPC-2141A closed form is within 10 %% of a field solve; use size_pair_on_stackup.",
                       w, gap, sub.h_mm)
    return {
        "width_mm": w,
        "gap_mm": gap,
        "zdiff_ohm": diff_microstrip_zdiff(w, gap, sub),
        "z0_single_ohm": microstrip_z0(w, sub),
        "model": ("IPC-2141A edge-coupled microstrip (-3 % to +10 % of a 2-D field solve for w >= h and gap >= h; "
                  "up to +50 % outside)"),
        "in_validated_range": in_range,
    }


def emit_impedance_netclasses(board) -> list[dict[str, Any]]:
    """Build netclass intents for declared controlled-Z / diff-pair nets (SIG-010/011)."""
    sub = _substrate_from_board(board)
    out: list[dict[str, Any]] = []

    for entry in getattr(board, "_controlled_impedance", None) or []:
        if not isinstance(entry, dict):
            continue
        z0 = float(entry.get("z0") or entry.get("impedance_ohm") or 50.0)
        nets = list(entry.get("nets") or [])
        geom = str(entry.get("geometry") or "microstrip")
        if geom == "stripline":
            w = solve_stripline_width_mm(z0, sub)
            out.append({"nets": nets, "z0_ohm": stripline_z0(w, sub), "width_mm": w, "geometry": geom})
        elif geom in ("cpw", "gcpw"):
            solver = solve_gcpw_mm if geom == "gcpw" else solve_cpw_mm
            out.append({"nets": nets, **solver(z0, sub), "geometry": geom})
        else:
            w = solve_microstrip_width_mm(z0, sub)
            out.append({"nets": nets, "z0_ohm": microstrip_z0(w, sub), "width_mm": w, "geometry": "microstrip"})

    for rule in diff_pair_rules(board):
        d: dict[str, Any] = dict(rule)
        d["geometry"] = "diff_pair"
        d["model"] = "2D field solve on the board stackup"
        out.append(d)
        bad = rule.get("impractical") or not rule.get("reachable", True)
        for note in rule.get("notes", []):
            (logger.warning if bad else logger.info)("SIG-011 %s: %s", rule.get("name") or "/".join(rule["nets"]), note)

    board._impedance_netclasses = out  # type: ignore[attr-defined]
    return out


# --- Pair sizing on the board's own stackup (2D field solve) -------------------------------
PAIR_MIN_GAP_MM = 0.2  # the default net-class clearance (project_gen)
PRACTICAL_PAIR_WIDTH_MM = 0.8  # wider than this does not leave connector / IC pads cleanly (stated)
_PAIR_CACHE: dict[tuple, dict[str, Any]] = {}


def _pair_zdiff(geom: dict, w: float, gap: float, coplanar: float | None = None) -> float:
    from openhac.compiler.field2d import microstrip, solve, stripline

    if geom["kind"] == "stripline":
        cs = stripline(w, geom["h_above_mm"] + geom["h_below_mm"], geom["t_mm"], geom["er"], gap=gap, n=2)
    else:
        cs = microstrip(w, geom["h_mm"], geom["t_mm"], geom["er"], gap=gap, n=2, coplanar_gap=coplanar)
    return solve(cs).z_diff()


def size_pair_on_stackup(stackup, layer: str, zdiff: float, *, min_w: float, min_gap: float,
                         coplanar_gap: float | None = None, max_w: float = 3.0) -> dict[str, Any]:
    """Width for *zdiff* at the tightest allowed gap (*min_gap*: tight coupling keeps the pair
    together through bends), from a field solve of the layer's real geometry. Returns width,
    gap, the solved Zdiff and whether it is reachable inside [min_w, max_w]."""
    geom = stackup.geometry(layer)
    if geom["kind"] == "none":
        return {"reachable": False, "why": f"{layer} has no reference plane in the stackup"}
    key = (id(stackup), stackup.thickness_mm, layer, round(zdiff, 2), round(min_w, 4), round(min_gap, 4),
           coplanar_gap, max_w)
    if key in _PAIR_CACHE:
        return dict(_PAIR_CACHE[key])
    lo, hi = min_w, max_w
    z_lo, z_hi = _pair_zdiff(geom, lo, min_gap, coplanar_gap), _pair_zdiff(geom, hi, min_gap, coplanar_gap)
    out: dict[str, Any] = {"layer": layer, "geometry": geom["kind"], "gap_mm": min_gap,
                           "coplanar_gap_mm": coplanar_gap}
    if z_lo < zdiff:  # even the narrowest track is below target: widen the gap instead
        glo, ghi = min_gap, 5.0
        if _pair_zdiff(geom, lo, ghi, coplanar_gap) < zdiff:
            out.update(reachable=False, width_mm=lo, zdiff_ohm=round(z_lo, 1),
                       why=f"{zdiff:g} ohm is above what {layer} reaches at {lo:g} mm")
        else:
            for _ in range(14):
                g = (glo + ghi) / 2
                if _pair_zdiff(geom, lo, g, coplanar_gap) < zdiff:
                    glo = g
                else:
                    ghi = g
            out.update(reachable=True, width_mm=round(lo, 3), gap_mm=round(ghi, 3),
                       zdiff_ohm=round(_pair_zdiff(geom, lo, ghi, coplanar_gap), 1))
    elif z_hi > zdiff:
        out.update(reachable=False, width_mm=hi, zdiff_ohm=round(z_hi, 1),
                   why=f"{zdiff:g} ohm needs tracks wider than {hi:g} mm on {layer}")
    else:
        for _ in range(14):
            w = (lo + hi) / 2
            if _pair_zdiff(geom, w, min_gap, coplanar_gap) > zdiff:
                lo = w
            else:
                hi = w
        w = round((lo + hi) / 2, 3)
        out.update(reachable=True, width_mm=w, zdiff_ohm=round(_pair_zdiff(geom, w, min_gap, coplanar_gap), 1))
    _PAIR_CACHE[key] = out
    return dict(out)


def diff_pair_rules(board) -> list[dict[str, Any]]:
    """Width and gap for every pair declared with ``declare_diff_pair``, on the board's stackup.

    * Electrically short at its standard's edge across the whole board (its diagonal as the
      longest route): impedance is not critical; the pair gets the fab's minimum gap and the
      default width, so it still routes coupled.
    * Otherwise the field-solved width at the minimum gap. Wider than
      ``PRACTICAL_PAIR_WIDTH_MM``: the size is kept, flagged impractical, and the report gives
      what would bring it down (ground pour beside the pair, a 4-layer stackup).
    """
    cached = getattr(board, "_diff_pair_rules_cache", None)
    if cached is not None:
        return cached
    import math

    from openhac.compiler.si_check import LUMPED_FRACTION, STANDARDS
    from openhac.compiler.stackup import board_stackup, default_stackup

    try:
        from openhac.compiler.fab_design_settings import resolve_fab_geometry_mm

        fab = resolve_fab_geometry_mm(board)
        min_w = float(fab.get("min_trace_width_mm") or 0.15)
        min_gap = float(fab.get("min_trace_clearance_mm") or 0.15)
    except Exception:
        min_w, min_gap = 0.15, 0.15
    # The legs' gap is a clearance between two nets: DRC and FreeRouting hold it to the class
    # clearance (0.2 mm by default), so the pair is sized at that gap, not the fab minimum.
    min_gap = max(min_gap, PAIR_MIN_GAP_MM)
    st = board_stackup(board)
    size = getattr(board, "size_mm", None) or (100.0, 100.0)
    try:
        diag = math.hypot(float(size[0]), float(size[1]))
    except Exception:
        diag = 141.0
    out: list[dict[str, Any]] = []
    for d in getattr(board, "_diff_pairs", None) or []:
        if not isinstance(d, dict):
            continue
        p, n = d.get("pos") or d.get("a"), d.get("neg") or d.get("b")
        zdiff = float(d.get("zdiff") or 90.0)
        std = STANDARDS.get(str(d.get("standard") or "")) or {}
        rec: dict[str, Any] = {"name": d.get("name"), "nets": [x for x in (p, n) if x], "zdiff_target_ohm": zdiff,
                               "standard": d.get("standard"), "stackup": st.source,
                               "length_match_mm": d.get("length_match_mm"), "notes": []}
        edge = std.get("edge_s")
        geom = st.geometry(st.copper[0])
        eeff = (geom.get("er", 4.5) + 1) / 2
        delay = diag * 1e-3 * math.sqrt(eeff) / 299_792_458.0
        if edge and delay < edge * LUMPED_FRACTION:
            rec.update(width_mm=max(min_w, 0.2), gap_mm=min_gap, critical=False)
            rec["notes"].append(f"electrically short on this board for a {edge * 1e9:g} ns edge ({delay * 1e12:.0f} ps "
                                f"across its diagonal): impedance not critical; routed coupled at the minimum gap")
            out.append(rec)
            continue
        rec["critical"] = True
        s = size_pair_on_stackup(st, st.copper[0], zdiff, min_w=min_w, min_gap=min_gap)
        rec.update(width_mm=s.get("width_mm"), gap_mm=s.get("gap_mm"), zdiff_ohm=s.get("zdiff_ohm"),
                   reachable=s.get("reachable"))
        if not s.get("reachable"):
            rec["notes"].append(s.get("why", "target not reachable"))
        if not edge:
            rec["notes"].append("no interface standard declared: sized as if impedance matters")
        if s.get("reachable") and float(s["width_mm"]) > PRACTICAL_PAIR_WIDTH_MM or not s.get("reachable"):
            alt = []
            cp = size_pair_on_stackup(st, st.copper[0], zdiff, min_w=min_w, min_gap=min_gap, coplanar_gap=min_gap)
            if cp.get("reachable"):
                alt.append(f"ground pour {min_gap:g} mm beside the pair: {cp['width_mm']:g} mm tracks")
            if len(st.copper) == 2:
                f4 = size_pair_on_stackup(default_stackup(4), "F.Cu", zdiff, min_w=min_w, min_gap=min_gap)
                if f4.get("reachable"):
                    alt.append(f"4-layer stackup (0.2 mm to the plane): {f4['width_mm']:g} mm tracks")
            rec["impractical"] = True
            rec["notes"].append(f"needs {rec['width_mm']} mm tracks (practical limit {PRACTICAL_PAIR_WIDTH_MM:g} mm)"
                                + (f"; alternatives: {'; '.join(alt)}" if alt else "")
                                + "; routed coupled at the default width meanwhile (impedance target not met)")
            rec["width_mm_needed"] = rec["width_mm"]
            rec["width_mm"] = max(min_w, 0.2)
        out.append(rec)
    board._diff_pair_rules_cache = out
    return out
