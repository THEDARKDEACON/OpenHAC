"""Steady-state board temperature from the routed copper (THM, with L4-ANA-003's dissipation link).

Each copper layer is a grid of square cells over the board outline. A cell conducts sideways
through its copper (``k_cu * t_cu`` times the fraction of the cell covered by copper) and the
FR4 it carries; neighbouring layers are joined through the FR4 and through every via barrel in
the cell; the outer layers lose heat to ambient with a combined surface coefficient ``h``. Each
part's dissipation (from the SPICE operating point: the sum of V * I over its terminals) enters
the copper under its pads. Heat flow is solved like current (W as A, K as V).

Material and environment values are not on the board: they are parameters with stated
defaults, and the report lists them. ``h = 10 W/m^2K`` is a still-air figure for a horizontal
board; a board in an enclosure or with airflow differs, and this model does not know which.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openhac.compiler.power_mesh import Copper, Fill, Mesh, cells_at, cells_in_rect, raster_cells, solve_meshes


@dataclass
class ThermalParams:
    k_cu: float = 385.0  # W/mK, electrodeposited copper
    k_fr4_xy: float = 0.8  # W/mK, in-plane
    k_fr4_z: float = 0.3  # W/mK, through-plane
    h: float = 10.0  # W/m^2K, combined convection + radiation, each outer face
    ambient_c: float = 25.0
    pitch_mm: float = 1.0
    via_plating_mm: float = 0.02

    def notes(self) -> list[str]:
        return [
            f"copper k = {self.k_cu:g} W/mK; FR4 k = {self.k_fr4_xy:g} W/mK in-plane, {self.k_fr4_z:g} W/mK through",
            f"surface coefficient h = {self.h:g} W/m^2K on both faces (still air; an enclosure or a fan changes it)",
            f"ambient {self.ambient_c:g} C; board meshed on a {self.pitch_mm:g} mm grid",
        ]


@dataclass
class ThermalResult:
    rise_k: dict[tuple[str, int, int], float] = field(default_factory=dict)  # (layer, ix, iy) -> K
    parts: list[dict] = field(default_factory=list)
    hottest: dict = field(default_factory=dict)
    total_w: float = 0.0
    notes: list[str] = field(default_factory=list)


def board_outline(pcb_path: str | Path) -> Fill:
    """The board's outline as a polygon (bounding box if KiCad cannot build one)."""
    import pcbnew

    b = pcbnew.LoadBoard(str(pcb_path))
    mm = pcbnew.ToMM
    try:
        ps = pcbnew.SHAPE_POLY_SET()
        if b.GetBoardPolygonOutlines(ps) and ps.OutlineCount():
            o = ps.Outline(0)
            ring = tuple((mm(o.CPoint(k).x), mm(o.CPoint(k).y)) for k in range(o.PointCount()))
            holes = tuple(tuple((mm(h.CPoint(k).x), mm(h.CPoint(k).y)) for k in range(h.PointCount()))
                          for h in (ps.Hole(0, j) for j in range(ps.HoleCount(0))))
            if len(ring) >= 3:
                return Fill("", "", ring, holes)
    except Exception:  # noqa: BLE001 - older bindings: fall back to the bounding box
        pass
    bb = b.GetBoardEdgesBoundingBox()
    x0, y0, x1, y1 = mm(bb.GetX()), mm(bb.GetY()), mm(bb.GetRight()), mm(bb.GetBottom())
    return Fill("", "", ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


def copper_coverage(cu: Copper, cells: set[tuple[int, int]], pitch: float, sub: int = 4) -> dict[str, dict]:
    """Fraction of each cell covered by copper, per layer (any net)."""
    fine = pitch / sub
    area: dict[str, dict[tuple[int, int], float]] = {lay: defaultdict(float) for lay in cu.layers}

    def cell(x: float, y: float) -> tuple[int, int]:
        return (math.floor(x / pitch), math.floor(y / pitch))

    for f in cu.fills:
        for ix, iy in raster_cells(f, fine):
            area[f.layer][cell((ix + 0.5) * fine, (iy + 0.5) * fine)] += fine * fine
    for t in cu.tracks:
        L = math.dist(t.a, t.b)
        n = max(1, math.ceil(L / fine))
        for k in range(n):
            s = (k + 0.5) / n
            x, y = t.a[0] + s * (t.b[0] - t.a[0]), t.a[1] + s * (t.b[1] - t.a[1])
            under = cells_at((x, y), pitch)  # split evenly when the centreline is on a grid line
            for c in under:
                area[t.layer][c] += t.width * L / n / len(under)
    for p in cu.pads:
        x0, y0, x1, y1 = p.bbox
        nx, ny = max(1, math.ceil((x1 - x0) / fine)), max(1, math.ceil((y1 - y0) / fine))
        a = (x1 - x0) * (y1 - y0) / (nx * ny)
        for i in range(nx):
            for j in range(ny):
                c = cell(x0 + (i + 0.5) * (x1 - x0) / nx, y0 + (j + 0.5) * (y1 - y0) / ny)
                for lay in p.layers:
                    if lay in area:
                        area[lay][c] += a
    return {lay: {c: min(1.0, v / (pitch * pitch)) for c, v in d.items() if c in cells} for lay, d in area.items()}


def solve_board_thermal(cu: Copper, outline: Fill, power_w: dict[str, float], work: Path, *,
                        params: ThermalParams | None = None, records: dict[str, dict] | None = None) -> ThermalResult:
    """Temperature rise over the board for the given part dissipations.

    *records*: part -> datasheet thermal values (``theta_jc``, ``theta_ja``, ``tj_max``) for the
    junction estimate. Units: mm geometry, W, K.
    """
    P = params or ThermalParams()
    pitch = P.pitch_mm
    res = ThermalResult(notes=P.notes() + list(cu.notes))
    cells = raster_cells(outline, pitch)
    layers = list(cu.layers) or ["F.Cu", "B.Cu"]
    cov = copper_coverage(cu, cells, pitch)
    gaps = max(1, len(layers) - 1)
    t_gap = cu.board_mm / gaps
    m = Mesh("thermal")
    amb = m.node("ambient")
    a_cell = (pitch * 1e-3) ** 2
    for li, lay in enumerate(layers):
        t_cu = cu.cu_mm.get(lay, 0.035) * 1e-3
        # FR4 carried by this layer: half of each adjacent gap.
        t_fr4 = (t_gap / 2 * (1 if li in (0, len(layers) - 1) else 2)) * 1e-3
        c = cov.get(lay, {})
        for ix, iy in cells:
            a = m.node((lay, ix, iy))
            for nb in ((ix + 1, iy), (ix, iy + 1)):
                if nb in cells:
                    frac = (c.get((ix, iy), 0.0) + c.get(nb, 0.0)) / 2
                    g = P.k_cu * t_cu * frac + P.k_fr4_xy * t_fr4  # W/K per square
                    m.r(a, m.node((lay, *nb)), 1.0 / g)
            if li in (0, len(layers) - 1):
                m.r(a, amb, 1.0 / (P.h * a_cell))
        if li + 1 < len(layers):
            below = layers[li + 1]
            g_fr4 = P.k_fr4_z * a_cell / (t_gap * 1e-3)
            for ix, iy in cells:
                m.r(m.node((lay, ix, iy)), m.node((below, ix, iy)), 1.0 / g_fr4)
    # Via barrels: copper columns between the layers they join.
    for via in cu.vias:
        vcs = [c for c in cells_at(via.pos, pitch) if c in cells]
        if not vcs:
            continue
        r_in = via.drill / 2
        a_b = math.pi * ((r_in + P.via_plating_mm) ** 2 - r_in ** 2) * 1e-6 / len(vcs)  # shared by its cells
        for vc in vcs:
            for la, lb in zip(via.layers, via.layers[1:]):
                m.r(m.node((la, *vc)), m.node((lb, *vc)), (t_gap * 1e-3) / (P.k_cu * a_b))

    # Heat enters under each part's pads, in proportion to pad area.
    pads_by_ref: dict[str, list] = defaultdict(list)
    for p in cu.pads:
        pads_by_ref[p.ref].append(p)
    inj: dict[int, float] = defaultdict(float)
    where: dict[str, list[int]] = {}
    for ref, w in power_w.items():
        pads = pads_by_ref.get(ref)
        if not pads or w <= 0:
            continue
        tot = sum((p.bbox[2] - p.bbox[0]) * (p.bbox[3] - p.bbox[1]) for p in pads) or 1.0
        nodes = []
        for p in pads:
            # The pad's heat enters the cells under it (cells at its centre when it is smaller than one).
            pcs = [c for c in cells_in_rect(p.bbox, pitch) if c in cells] or \
                [c for c in cells_at(p.pos, pitch) if c in cells]
            if not pcs:
                continue
            lay = p.layers[0] if len(p.layers) == 1 else layers[0]
            share = w * (p.bbox[2] - p.bbox[0]) * (p.bbox[3] - p.bbox[1]) / tot / len(pcs)
            for pc in pcs:
                n = m.node((lay, *pc))
                inj[n] += share
                nodes.append(n)
        where[ref] = nodes
        res.total_w += w
    probe = [(0, i) for key, i in m.index.items() if key != "ambient"]
    volts = solve_meshes([(m, [amb], dict(inj))], probe, work)
    key_of = {i: k for k, i in m.index.items()}
    for (_mi, i), rise_k in volts.items():
        res.rise_k[key_of[i]] = rise_k
    if res.rise_k:
        hk, hv = max(res.rise_k.items(), key=lambda kv: kv[1])
        res.hottest = {"layer": hk[0], "x_mm": round((hk[1] + 0.5) * pitch, 2),
                       "y_mm": round((hk[2] + 0.5) * pitch, 2), "temp_c": round(P.ambient_c + hv, 2)}
    for ref, nodes in sorted(where.items()):
        rise = max((volts.get((0, n), 0.0) for n in nodes), default=0.0)
        row: dict[str, Any] = {"ref": ref, "power_w": round(power_w[ref], 5),
                               "board_temp_c": round(P.ambient_c + rise, 2)}
        rec = (records or {}).get(ref) or {}
        if "theta_jc" in rec:
            row["tj_est_c"] = round(P.ambient_c + rise + power_w[ref] * rec["theta_jc"], 2)
            row["tj_basis"] = "board temperature under the part + P * theta_JC"
        if "theta_ja" in rec:
            row["tj_theta_ja_c"] = round(P.ambient_c + power_w[ref] * rec["theta_ja"], 2)
        if "tj_max" in rec:
            row["tj_max_c"] = rec["tj_max"]
            row["ok"] = row.get("tj_est_c", row["board_temp_c"]) <= rec["tj_max"]
        res.parts.append(row)
    return res


def thermal_records(parts: dict[str, Any]) -> dict[str, dict]:
    """Datasheet thermal values for the parts that have them (``theta_jc``, ``theta_ja``, ``tj_max``)."""
    from openhac.compiler.spice_generated import datasheet_record

    out: dict[str, dict] = {}
    for ref, info in parts.items():
        gm = getattr(info, "model", None)
        rec = datasheet_record(getattr(gm, "mpn", "") or "") if gm is not None else None
        if not rec:
            continue
        vals = {}
        for key in ("theta_jc", "theta_ja", "tj_max"):
            p = (rec.get("params") or {}).get(key) or {}
            v = p.get("typ", p.get("max"))
            if isinstance(v, (int, float)):
                vals[key] = float(v)
        if vals:
            out[ref] = vals
    return out
