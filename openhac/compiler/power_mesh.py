"""Post-layout DC voltage drop on power nets (L4-ANA-008).

The routed copper of each power net (tracks, vias, pads, filled zones) becomes a resistor mesh;
the current each part draws from the net comes from the SPICE operating point, measured per pin
by a 0 V source in series with every terminal on a power net. The mesh is solved with ngspice
(already required for SPICE), so this adds no dependency.

Physics used (no fitted constants):

* track: ``R = rho * L / (w * t)``; filled zone: a square grid of pitch ``h`` whose neighbouring
  cells are joined by the sheet resistance ``rho / t`` (one square);
* via barrel: ``R = rho * h_layer / (pi * ((d/2 + t_p)^2 - (d/2)^2))``;
* ``rho = 1.724e-8 ohm*m * (1 + 0.00393 * (T - 20 C))`` (annealed copper, IACS);
* copper thickness ``t`` from the board's stackup; KiCad's default (0.035 mm) when the board
  declares none, and the report says so. Via plating ``t_p`` is not on the board: it is a
  parameter, written into the report as an assumption.

Where the current enters a net: the pad of the part whose generated model drives it (an LDO
output), else the pads of the one connector on the net. Parts with no SPICE model draw an unknown
current: the rail's declared budget (``set_net_current``) minus what modelled parts draw is
split evenly over them, as a stated assumption; with no budget the net is ``incomplete``.
"""

from __future__ import annotations

import logging
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger("openhac.power_mesh")

Pt = tuple[float, float]
Rect = tuple[float, float, float, float]  # x0, y0, x1, y1 (mm)

RHO_CU_20C = 1.724e-8  # ohm*m, annealed copper (IACS)
ALPHA_CU = 0.00393  # 1/K
KICAD_DEFAULT_CU_MM = 0.035
NONPHYSICAL_A = 1e3  # a terminal current above this means the deck has a short, not a load
R_CONTACT = 1e-8  # ohm: joins items that touch (track end in a pad, pad to its zone cells)


def rho_cu(temp_c: float) -> float:
    return RHO_CU_20C * (1.0 + ALPHA_CU * (float(temp_c) - 20.0))


# ---------------------------------------------------------------------------------------
# Geometry
# ---------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Track:
    net: str
    layer: str
    a: Pt
    b: Pt
    width: float


@dataclass(frozen=True)
class Via:
    net: str
    pos: Pt
    drill: float
    diameter: float
    layers: tuple[str, ...]


@dataclass(frozen=True)
class Pad:
    ref: str
    num: str
    net: str
    pos: Pt
    bbox: Rect
    layers: tuple[str, ...]


@dataclass(frozen=True)
class Fill:
    net: str
    layer: str
    outline: tuple[Pt, ...]
    holes: tuple[tuple[Pt, ...], ...] = ()


@dataclass
class Copper:
    tracks: list[Track] = field(default_factory=list)
    vias: list[Via] = field(default_factory=list)
    pads: list[Pad] = field(default_factory=list)
    fills: list[Fill] = field(default_factory=list)
    layers: list[str] = field(default_factory=list)  # copper layers, top to bottom
    cu_mm: dict[str, float] = field(default_factory=dict)
    board_mm: float = 1.6
    notes: list[str] = field(default_factory=list)
    # Depth of each copper layer as KiCad measures a via's length (``stackup.copper_heights``),
    # from the board file's stackup block or KiCad's default for its thickness.
    z_mm: dict[str, float] = field(default_factory=dict)


def stackup_copper_mm(pcb_text: str) -> dict[str, float]:
    """Copper thickness per layer from a ``(stackup ...)`` block, if the board has one."""
    out: dict[str, float] = {}
    i = pcb_text.find("(stackup")
    if i < 0:
        return out
    for m in re.finditer(r'\(layer\s+"([^"]+\.Cu)"\s*\(type\s+"copper"\)\s*\(thickness\s+([\d.]+)\)',
                         pcb_text[i:i + 20000]):
        out[m.group(1)] = float(m.group(2))
    return out


def extract_copper(pcb_path: str | Path) -> Copper:
    """Copper of every net on a routed board (needs KiCad's ``pcbnew``)."""
    import pcbnew

    b = pcbnew.LoadBoard(str(pcb_path))
    mm = pcbnew.ToMM
    cu = Copper()
    cu.layers = [b.GetLayerName(lay) for lay in b.GetEnabledLayers().CuStack()]
    cu.board_mm = float(mm(b.GetDesignSettings().GetBoardThickness()))
    text = Path(pcb_path).read_text(encoding="utf-8", errors="replace")
    declared = stackup_copper_mm(text)
    for lay in cu.layers:
        cu.cu_mm[lay] = declared.get(lay, KICAD_DEFAULT_CU_MM)
    if not declared:
        cu.notes.append(f"the board declares no stackup: copper {KICAD_DEFAULT_CU_MM * 1000:g} um on every layer "
                        "(KiCad's default)")
    from openhac.compiler.stackup import copper_heights, kicad_default_stackup, parse_kicad_stackup

    cu.z_mm = copper_heights(parse_kicad_stackup(text) or kicad_default_stackup(len(cu.layers), cu.board_mm))
    lay_index = {name: i for i, name in enumerate(cu.layers)}

    for t in b.GetTracks():
        net = t.GetNetname()
        if not net:
            continue
        if t.GetClass() == "PCB_VIA":
            top, bot = b.GetLayerName(t.TopLayer()), b.GetLayerName(t.BottomLayer())
            i0, i1 = sorted((lay_index.get(top, 0), lay_index.get(bot, len(cu.layers) - 1)))
            p = t.GetPosition()
            cu.vias.append(Via(net, (mm(p.x), mm(p.y)), float(mm(t.GetDrillValue())),
                               float(mm(t.GetWidth(pcbnew.F_Cu))), tuple(cu.layers[i0:i1 + 1])))
        elif t.GetClass() == "PCB_TRACK":
            a, e = t.GetStart(), t.GetEnd()
            cu.tracks.append(Track(net, b.GetLayerName(t.GetLayer()), (mm(a.x), mm(a.y)), (mm(e.x), mm(e.y)),
                                   float(mm(t.GetWidth()))))
        # PCB_ARC: arcs are rare from FreeRouting; their chord would understate length, so they are
        # reported instead of approximated.
        elif t.GetClass() == "PCB_ARC":
            cu.notes.append(f"arc track on {net} not modelled")
    for fp in b.GetFootprints():
        ref = fp.GetReference()
        for p in fp.Pads():
            net = p.GetNetname()
            if not net:
                continue
            bb = p.GetBoundingBox()
            x0, y0 = mm(bb.GetX()), mm(bb.GetY())
            layers = tuple(b.GetLayerName(lay) for lay in p.GetLayerSet().CuStack())
            pos = p.GetPosition()
            cu.pads.append(Pad(ref, str(p.GetNumber()), net, (mm(pos.x), mm(pos.y)),
                               (x0, y0, x0 + mm(bb.GetWidth()), y0 + mm(bb.GetHeight())), layers))
    for z in b.Zones():
        net = z.GetNetname()
        if not net or z.GetIsRuleArea():
            continue
        for lay in z.GetLayerSet().CuStack():
            polys = z.GetFilledPolysList(lay)
            for i in range(polys.OutlineCount()):
                ring = _ring(polys.Outline(i), mm)
                holes = tuple(_ring(polys.Hole(i, h), mm) for h in range(polys.HoleCount(i)))
                if len(ring) >= 3:
                    cu.fills.append(Fill(net, b.GetLayerName(lay), ring, holes))
    return cu


def _ring(chain: Any, mm: Any) -> tuple[Pt, ...]:
    return tuple((mm(chain.CPoint(k).x), mm(chain.CPoint(k).y)) for k in range(chain.PointCount()))


# ---------------------------------------------------------------------------------------
# Mesh
# ---------------------------------------------------------------------------------------


@dataclass
class Mesh:
    """Resistor network of one net. Node 0..n-1; ``res`` holds (a, b, ohms)."""

    net: str
    index: dict[Any, int] = field(default_factory=dict)
    res: list[tuple[int, int, float]] = field(default_factory=list)
    pad_nodes: dict[tuple[str, str], list[int]] = field(default_factory=dict)  # (ref, pad) -> node per layer
    notes: list[str] = field(default_factory=list)

    def node(self, key: Any) -> int:
        i = self.index.get(key)
        if i is None:
            i = self.index[key] = len(self.index)
        return i

    def r(self, a: int, b: int, ohms: float) -> None:
        if a != b:
            self.res.append((a, b, max(float(ohms), R_CONTACT)))


def _key(layer: str, p: Pt) -> tuple:
    return ("p", layer, round(p[0], 4), round(p[1], 4))


def _dist_point_seg(p: Pt, a: Pt, b: Pt) -> tuple[float, float]:
    """Distance from *p* to segment ab, and the projection parameter t in [0, 1]."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    t = 0.0 if L2 == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy)), t


def _in_rect(p: Pt, r: Rect, grow: float = 0.0) -> bool:
    return r[0] - grow <= p[0] <= r[2] + grow and r[1] - grow <= p[1] <= r[3] + grow


def cells_at(q: Pt, pitch: float) -> list[tuple[int, int]]:
    """Every grid cell whose closed square contains *q*: one cell, or two / four when *q* lies on
    a grid line, so the result does not depend on which side of the line the board was drawn."""
    xs = {math.floor(q[0] / pitch)}
    ys = {math.floor(q[1] / pitch)}
    if math.isclose(q[0] / pitch, round(q[0] / pitch), abs_tol=1e-9):
        xs = {round(q[0] / pitch) - 1, round(q[0] / pitch)}
    if math.isclose(q[1] / pitch, round(q[1] / pitch), abs_tol=1e-9):
        ys = {round(q[1] / pitch) - 1, round(q[1] / pitch)}
    return sorted((x, y) for x in xs for y in ys)


def cells_in_rect(r: Rect, pitch: float, grow: float = 0.0) -> list[tuple[int, int]]:
    """Grid cells whose centre lies in the closed rectangle *r* grown by *grow* on every side."""
    x0, y0, x1, y1 = r[0] - grow, r[1] - grow, r[2] + grow, r[3] + grow
    eps = 1e-9
    xs = range(math.ceil(x0 / pitch - 0.5 - eps), math.floor(x1 / pitch - 0.5 + eps) + 1)
    ys = range(math.ceil(y0 / pitch - 0.5 - eps), math.floor(y1 / pitch - 0.5 + eps) + 1)
    return [(ix, iy) for ix in xs for iy in ys]


def raster_cells(fill: Fill, pitch: float, origin: Pt = (0.0, 0.0)) -> set[tuple[int, int]]:
    """Grid cells (ix, iy) whose centre lies inside *fill* (even-odd over outline and holes)."""
    rings = [fill.outline, *fill.holes]
    ys = [p[1] for p in fill.outline]
    iy0 = math.floor((min(ys) - origin[1]) / pitch)
    iy1 = math.ceil((max(ys) - origin[1]) / pitch)
    edges = [(r[k], r[(k + 1) % len(r)]) for r in rings for k in range(len(r))]
    cells: set[tuple[int, int]] = set()
    for iy in range(iy0, iy1 + 1):
        yc = origin[1] + (iy + 0.5) * pitch
        cross = []
        for (x1, y1), (x2, y2) in edges:
            if (y1 <= yc) != (y2 <= yc):
                cross.append(x1 + (yc - y1) * (x2 - x1) / (y2 - y1))
        cross.sort()
        for k in range(0, len(cross) - 1, 2):
            ix_a = math.ceil((cross[k] - origin[0]) / pitch - 0.5)
            ix_b = math.floor((cross[k + 1] - origin[0]) / pitch - 0.5)
            for ix in range(ix_a, ix_b + 1):
                cells.add((ix, iy))
    return cells


def build_mesh(cu: Copper, net: str, *, pitch_mm: float = 0.25, temp_c: float = 25.0,
               via_plating_mm: float = 0.02) -> Mesh:
    """Resistor mesh of *net*'s copper. Units: mm in, ohm out."""
    rho = rho_cu(temp_c) * 1e3  # ohm*mm
    m = Mesh(net)
    tracks = [t for t in cu.tracks if t.net == net]
    vias = [v for v in cu.vias if v.net == net]
    pads = [p for p in cu.pads if p.net == net]
    fills = [f for f in cu.fills if f.net == net]

    # Points where something meets a track: other tracks' ends, vias. Split tracks there.
    pts_by_layer: dict[str, set[Pt]] = defaultdict(set)
    for t in tracks:
        pts_by_layer[t.layer].update((t.a, t.b))
    for v in vias:
        for lay in v.layers:
            pts_by_layer[lay].add(v.pos)
    for p in pads:  # a track running through a pad joins it at the pad centre
        for lay in p.layers:
            pts_by_layer[lay].add(p.pos)
    for t in tracks:
        cuts = [(0.0, t.a), (1.0, t.b)]
        for q in pts_by_layer[t.layer]:
            if q in (t.a, t.b):
                continue
            d, s = _dist_point_seg(q, t.a, t.b)
            if d <= t.width / 2 and 0.0 < s < 1.0:
                cuts.append((s, q))
        cuts.sort()
        th = cu.cu_mm.get(t.layer, KICAD_DEFAULT_CU_MM)
        for (_s0, p0), (_s1, p1) in zip(cuts, cuts[1:]):
            L = math.dist(p0, p1)
            m.r(m.node(_key(t.layer, p0)), m.node(_key(t.layer, p1)), rho * L / (t.width * th))

    # Vias: barrel between consecutive copper layers; the dielectric between them is the board
    # thickness shared evenly when no stackup gives the real distances.
    gaps = max(1, len(cu.layers) - 1)
    for v in vias:
        r_in = v.drill / 2
        area = math.pi * ((r_in + via_plating_mm) ** 2 - r_in ** 2)
        for la, lb in zip(v.layers, v.layers[1:]):
            m.r(m.node(_key(la, v.pos)), m.node(_key(lb, v.pos)), rho * (cu.board_mm / gaps) / area)
        # Track ends inside the via's copper ring join it.
        for lay in v.layers:
            for q in pts_by_layer[lay]:
                if q != v.pos and math.dist(q, v.pos) <= v.diameter / 2:
                    m.r(m.node(_key(lay, q)), m.node(_key(lay, v.pos)), R_CONTACT)

    # Pads: one node per copper layer, joined through the hole for through-hole pads.
    for p in pads:
        nodes = [m.node(("pad", p.ref, p.num, lay)) for lay in p.layers]
        m.pad_nodes.setdefault((p.ref, p.num), []).extend(nodes)
        for a, b2 in zip(nodes, nodes[1:]):
            m.r(a, b2, R_CONTACT)
        for lay, n in zip(p.layers, nodes):
            for q in pts_by_layer.get(lay, ()):
                if _in_rect(q, p.bbox):
                    m.r(n, m.node(_key(lay, q)), R_CONTACT)

    # Zones: square grid; neighbours one sheet resistance apart.
    if fills:
        cells_by_layer: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for f in fills:
            cells_by_layer[f.layer] |= raster_cells(f, pitch_mm)
        for lay, cells in cells_by_layer.items():
            r_sq = rho / cu.cu_mm.get(lay, KICAD_DEFAULT_CU_MM)
            for ix, iy in cells:
                a = m.node(("z", lay, ix, iy))
                for nb in ((ix + 1, iy), (ix, iy + 1)):
                    if nb in cells:
                        m.r(a, m.node(("z", lay, *nb)), r_sq)

            for q in pts_by_layer.get(lay, ()):
                for c in cells_at(q, pitch_mm):
                    if c in cells:
                        m.r(m.node(_key(lay, q)), m.node(("z", lay, *c)), R_CONTACT)
            # A pad joins the cells touching it (solid connection or thermal-relief spoke ends).
            for p in pads:
                if lay not in p.layers:
                    continue
                n = m.node(("pad", p.ref, p.num, lay))
                for c in cells_in_rect(p.bbox, pitch_mm, grow=pitch_mm):
                    if c in cells:
                        m.r(n, m.node(("z", lay, *c)), R_CONTACT)
    return m


def components(mesh: Mesh) -> list[int]:
    """Connected-component label of every node."""
    parent = list(range(len(mesh.index)))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in mesh.res:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    return [find(i) for i in range(len(parent))]


# ---------------------------------------------------------------------------------------
# Solving
# ---------------------------------------------------------------------------------------


def mesh_deck(meshes: list[tuple[Mesh, list[int], dict[int, float]]], probe: list[tuple[int, int]]) -> str:
    """ngspice deck: each mesh's reference nodes are tied to 0, currents injected at nodes.

    *meshes*: (mesh, reference nodes, {node: amps injected}). *probe*: (mesh number, node) pairs
    whose voltages are printed.
    """
    lines = ["* OpenHaC power-net resistor mesh (L4-ANA-008)"]
    k = 0
    for mi, (mesh, refs, inj) in enumerate(meshes):
        ref = set(refs)

        def nm(i: int, mi: int = mi, ref: set[int] = ref) -> str:
            return "0" if i in ref else f"m{mi}_{i}"

        for a, b, ohms in mesh.res:
            na, nb = nm(a), nm(b)
            if na == nb:
                continue
            k += 1
            lines.append(f"R{k} {na} {nb} {ohms:.6g}")
        for i, amps in inj.items():
            if nm(i) != "0" and amps:
                k += 1
                lines.append(f"I{k} 0 {nm(i)} DC {amps:.6g}")
    lines.append(".op")
    lines.append(".control")
    lines.append("op")
    names = [f"m{mi}_{i}" for mi, i in probe]
    for j in range(0, len(names), 40):
        lines.append("print " + " ".join(f"v({n})" for n in names[j:j + 40]))
    lines += [".endc", ".end", ""]
    return "\n".join(lines)


def _solve_sparse(meshes: list[tuple[Mesh, list[int], dict[int, float]]],
                  probe: list[tuple[int, int]]) -> dict[tuple[int, int], float]:
    """Nodal analysis G v = i with scipy (same system ngspice solves, much faster on big pours)."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import spsolve

    out: dict[tuple[int, int], float] = {}
    for mi, (mesh, refs, inj) in enumerate(meshes):
        ref = set(refs)
        idx: dict[int, int] = {}
        for a, b, _ in mesh.res:
            for x in (a, b):
                if x not in ref and x not in idx:
                    idx[x] = len(idx)
        if not idx:
            continue
        rows: list[int] = []
        cols: list[int] = []
        vals: list[float] = []
        for a, b, ohms in mesh.res:
            g = 1.0 / ohms
            ia, ib = idx.get(a), idx.get(b)
            for i in (ia, ib):
                if i is not None:
                    rows.append(i)
                    cols.append(i)
                    vals.append(g)
            if ia is not None and ib is not None:
                rows += [ia, ib]
                cols += [ib, ia]
                vals += [-g, -g]
        G = coo_matrix((vals, (rows, cols)), shape=(len(idx), len(idx))).tocsc()
        rhs = np.zeros(len(idx))
        for node, amps in inj.items():
            if node in idx:
                rhs[idx[node]] += amps
        v = spsolve(G, rhs)
        for m2, node in probe:
            if m2 == mi and node in idx:
                out[(mi, node)] = float(v[idx[node]])
    return out


def solve_meshes(meshes: list[tuple[Mesh, list[int], dict[int, float]]], probe: list[tuple[int, int]],
                 work: Path, *, solver: str = "auto") -> dict[tuple[int, int], float]:
    """Node voltages at *probe*. ``solver``: ``auto`` (scipy when installed, else ngspice),
    ``scipy`` or ``ngspice``."""
    if solver in ("auto", "scipy"):
        try:
            return _solve_sparse(meshes, [(mi, i) for mi, i in probe if i not in set(meshes[mi][1])])
        except ImportError:
            if solver == "scipy":
                raise
    from openhac.compiler.ngspice_runner import op_did_not_converge, parse_ngspice_op_voltages, run_ngspice_headless

    work.mkdir(parents=True, exist_ok=True)
    cir = work / "power_mesh.cir"
    probe = [(mi, i) for mi, i in probe if i not in set(meshes[mi][1])]
    cir.write_text(mesh_deck(meshes, probe), encoding="utf-8")
    log = Path(run_ngspice_headless(cir, log_path=work / "power_mesh.log", timeout_s=600)).read_text(
        encoding="utf-8", errors="replace")
    bad = op_did_not_converge(log)
    if bad:
        raise RuntimeError(f"power mesh did not solve ({bad}); see {work / 'power_mesh.log'}")
    volts = {k.lower(): v for k, v in parse_ngspice_op_voltages(log).items()}
    out: dict[tuple[int, int], float] = {}
    for mi, i in probe:
        key = f"m{mi}_{i}"
        if key in volts:
            out[(mi, i)] = volts[key]
        elif f"v({key})" in volts:
            out[(mi, i)] = volts[f"v({key})"]
    return out


# ---------------------------------------------------------------------------------------
# Per-pin currents from the SPICE operating point
# ---------------------------------------------------------------------------------------

_NODE_SLOTS = {"R": (1, 3), "C": (1, 3), "L": (1, 3), "D": (1, 3), "M": (1, 5), "Q": (1, 4), "J": (1, 4)}


def insert_pin_ammeters(cir_text: str, power_nodes: set[str] | None = None) -> tuple[str, dict[str, tuple[str, str, int]]]:
    """Put a 0 V source between each power node (every node when *power_nodes* is None) and every
    device terminal on it.

    Returns the new deck (``.control`` replaced by ``op`` + ``print all``) and
    ``{ammeter name: (device, node, terminal index)}``. The ammeter's branch current is the
    current flowing from the net into that terminal.
    """
    power = {n.lower() for n in power_nodes} if power_nodes is not None else None
    text = re.sub(r"(?ims)^\s*\.control\b.*?^\s*\.endc\b[^\n]*\n?", "", cir_text)
    text = re.sub(r"(?im)^\s*\.end\s*$", "", text)
    out: list[str] = []
    meta: dict[str, tuple[str, str, int]] = {}
    in_sub = False
    k = 0
    for ln in text.splitlines():
        low = ln.strip().lower()
        if low.startswith(".subckt"):
            in_sub = True
        elif low.startswith(".ends"):
            in_sub = False
            out.append(ln)
            continue
        if in_sub or not ln.strip() or ln.lstrip().startswith(("*", ".", "+")):
            out.append(ln)
            continue
        toks = ln.split()
        dev = toks[0]
        kind = dev[:1].upper()
        if kind == "X":
            body = [t for t in toks[1:] if "=" not in t]
            slots = range(1, len(body))  # last non-parameter token is the subckt name
        elif kind in _NODE_SLOTS and not dev.upper().startswith("RHIZ_"):
            a, b = _NODE_SLOTS[kind]
            slots = range(a, min(b, len(toks)))
        else:
            out.append(ln)
            continue
        new = list(toks)
        extra = []
        for pos in slots:
            node = toks[pos]
            if power is None or node.lower() in power:
                k += 1
                am = f"VAM{k}"
                inner = f"{node}__am{k}"
                new[pos] = inner
                extra.append(f"{am} {node} {inner} DC 0")
                meta[am.lower()] = (dev, node.lower(), pos)
        out.append(" ".join(new))
        out.extend(extra)
    out += [".control", "op", "print all", ".endc", ".end", ""]
    return "\n".join(out), meta


def parse_branch_currents(log_text: str) -> dict[str, float]:
    out = {}
    for m in re.finditer(r"(?im)^\s*(?:i\()?([a-z0-9_]+)#branch\)?\s*=\s*([-+0-9.eE]+)", log_text or ""):
        out[m.group(1).lower()] = float(m.group(2))
    return out


def subckt_ports(cir_text: str) -> dict[str, list[str]]:
    """``.subckt`` name -> port names (``P<pin>`` for generated models)."""
    out = {}
    for m in re.finditer(r"(?im)^\s*\.subckt\s+(\S+)\s+(.*)$", cir_text):
        out[m.group(1).lower()] = [t for t in m.group(2).split() if "=" not in t]
    return out


def device_ref(dev: str, refs: set[str]) -> str | None:
    """Board reference of a SPICE device: ``XU1`` -> ``U1`` when the X was added for a subcircuit."""
    if dev in refs:
        return dev
    if dev[:1].upper() == "X" and dev[1:] in refs:
        return dev[1:]
    return None


# ---------------------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------------------


@dataclass
class PartInfo:
    """What is known about one board part: its deck model and its pin types."""

    ref: str
    model: Any = None  # GeneratedModel, when the part has one
    skip_reason: str = ""  # "* skipped" reason in the deck, '' when the part is in it
    kind: str = ""  # series_kind(): fuse / ferrite / inductor / shunt / diode, '' otherwise
    power_out: tuple[str, ...] = ()  # pins whose electrical type is power output
    power_in: tuple[str, ...] = ()  # pins whose electrical type is power input


SERIES_KINDS = frozenset({"fuse", "ferrite", "inductor", "shunt", "diode"})
_SI = {"": 1.0, "r": 1.0, "m": 1e-3, "k": 1e3, "meg": 1e6, "u": 1e-6}


def parse_ohms(value: str) -> float | None:
    """'0R05', '10m', '4k7', '0.1', '1 ohm' -> ohms (None when it is not a resistance)."""
    v = str(value or "").strip().lower().replace("ohms", "").replace("ohm", "").replace("\u03c9", "").strip()
    m = re.fullmatch(r"(\d*)(r|k|m|meg)(\d*)", v)
    if m and (m.group(1) or m.group(3)):
        return float(f"{m.group(1) or 0}.{m.group(3) or 0}") * _SI[m.group(2)]
    m = re.fullmatch(r"(\d+(?:\.\d*)?|\.\d+)\s*(meg|r|k|m|u)?", v)
    if m:
        return float(m.group(1)) * _SI[m.group(2) or ""]
    # A catalog name or description ("R_USB_DP_22R", "Resistor 22 0805"): the same reading
    # the SPICE deck uses.
    from openhac.compiler.spice_gen import extract_passive_spice_value

    tok = extract_passive_spice_value(str(value or ""), kind="R")
    if tok and tok.lower() != v:
        return parse_ohms(tok)
    return None


_GND_EXPLICIT = r"[A-Z]?GND\d*|VSS[A-Z]?\d*|GROUND"
_GND_PIN_RE = re.compile(_GND_EXPLICIT + r"|COM|EP|PAD|VREFN|VEE|V-")


def _pin_tokens(name: str) -> list[str]:
    n = (name or "").upper().strip()
    return [n] if n in ("V-", "VEE") else [t for t in re.split(r"[^A-Z0-9]+", n) if t]


def ground_nets_from_pins(net_pins: dict[str, list[tuple[str, str]]]) -> set[str]:
    """Nets that are grounds by the parts' own pins: every power-type pin on the net is named as
    a ground or negative-supply pin in its datasheet (GND, UGND, VSS, V-, ...), and at least one
    says ground outright. KiCad types IC ground pins ``power_in`` and connector ground pins
    ``power_out``, so the type alone cannot tell.

    *net_pins*: net -> [(electrical type, pin name)]. Net names are not used.
    """
    out = set()
    for net, pins in net_pins.items():
        power = [nm for t, nm in pins if t in ("power_in", "power", "power_out")]
        if not power:
            continue
        named = [any(_GND_PIN_RE.fullmatch(tok) for tok in _pin_tokens(nm)) for nm in power]
        explicit = [any(re.fullmatch(_GND_EXPLICIT, tok) for tok in _pin_tokens(nm)) for nm in power]
        if all(named) and any(explicit):
            out.add(net)
    return out


def series_kind(symbol: str, value: str = "", category: str = "") -> str:
    """What a two-pin part is when it can sit in series in a power path, from its symbol and
    category ('' when it cannot: a pull-up, an LED, a TVS)."""
    s = f"{symbol} {category}".lower()
    lib = (symbol or "").split(":")[-1].lower()
    if any(k in s for k in ("led", "tvs", "zener", "esd", "varistor")):
        return ""
    if "fuse" in s:
        return "fuse"
    if "ferrite" in s or "bead" in s:
        return "ferrite"
    if "inductor" in s or re.fullmatch(r"l(_.*)?", lib):
        return "inductor"
    if "diode" in s or "schottky" in s or re.fullmatch(r"d(_.*)?", lib):
        return "diode"
    if "resistor" in s or re.fullmatch(r"r(_.*)?", lib):
        ohms = parse_ohms(value)
        return "shunt" if ohms is not None and ohms <= 1.0 else ""
    return ""


def skipped_parts(cir_text: str) -> dict[str, str]:
    out = {}
    for m in re.finditer(r"(?m)^\* skipped (\S+?): (.*)$", cir_text):
        out[m.group(1)] = m.group(2)
    return out


def _is_connector(reason: str) -> bool:
    return "connector" in reason.lower() or "mechanical" in reason.lower()


def _resolve_by_series_groups(*, nets, unresolved, ground_nets, parts, nets_of_ref, pad_total, pads_on, conns_on,
                              entry_src, upstream, rail_entry_conns, report,
                              declared: dict[str, list[str]] | None = None) -> None:
    """Entries of the rails no stronger rule resolved, from the series paths between nets.

    Nets joined by two-pin series parts (fuse, ferrite, inductor, diode, resistor <= 1 ohm) form
    groups. A source in a group is a net that already has an entry (declared, regulator, power
    output) or one with exactly one connector. A group with exactly one source feeds the others
    along its series tree from that source; a net reached by two paths, a net with more than one
    connector, and every net of a group with competing sources stay ``incomplete``, naming the
    candidates. A net with no series part behaves as a group of one. A group holding a declared
    entry (``declared``, on a rail or on a net upstream of one) takes it as its only source: a
    declaration settles what a connector could only suggest.
    """
    declared = declared or {}
    edges: dict[str, list[tuple[str, str]]] = defaultdict(list)  # net -> [(part, other net)]
    for ref, rnets in nets_of_ref.items():
        kind = parts[ref].kind if ref in parts else ""
        if kind in SERIES_KINDS and pad_total[ref] == 2 and len(rnets) == 2 and not (rnets & set(ground_nets)):
            a, b = sorted(rnets)
            edges[a].append((ref, b))
            edges[b].append((ref, a))
    todo = set(unresolved)
    seen: set[str] = set()
    for start in sorted(todo):
        if start in seen:
            continue
        group, stack = [], [start]
        seen.add(start)
        while stack:
            n = stack.pop()
            group.append(n)
            for _ref, o in edges.get(n, []):
                if o not in seen:
                    seen.add(o)
                    stack.append(o)
        decl = [n for n in group if n in declared]
        if decl:
            for n in decl:
                if n not in entry_src:
                    entry_src[n] = [(r, num) for r in declared[n] for num in pads_on.get((r, n), [])]
            strong, weak, many = decl, [], []
        else:
            strong = [n for n in group if n in entry_src]
            weak = [n for n in group if n not in entry_src and len(conns_on(n)) == 1]
            many = [n for n in group if n not in entry_src and len(conns_on(n)) > 1]
        roots = strong + weak
        if len(roots) == 1 and not many:
            root = roots[0]
            if root in weak:
                c = conns_on(root)[0]
                entry_src[root] = [(c, num) for num in pads_on[(c, root)]]
                if root in report["nets"]:
                    report["nets"][root]["entry"] = f"connector {c}"
                rail_entry_conns.add(c)
            # Feed the group outward from the root; a net reached twice is ambiguous.
            reached = {root: 0}
            frontier = [root]
            via: dict[str, list[tuple[str, str]]] = defaultdict(list)
            while frontier:
                nxt = []
                for n in frontier:
                    for ref, o in edges.get(n, []):
                        if o == root or reached.get(o, 1 << 30) < reached[n]:
                            continue
                        via[o].append((ref, n))
                        if o not in reached:
                            reached[o] = reached[n] + 1
                            nxt.append(o)
                frontier = nxt
            for o, ways in via.items():
                if o not in todo:
                    continue
                if len(ways) == 1:
                    ref, up = ways[0]
                    entry_src[o] = [(ref, num) for num in pads_on[(ref, o)]]
                    upstream[o] = (up, ref, pads_on[(ref, up)][0])
                    report["nets"][o]["entry"] = f"through {ref} ({parts[ref].kind}) from {up}"
                    todo.discard(o)
                else:
                    report["nets"][o]["notes"].append(
                        "fed by more than one series path (" + ", ".join(f"{r} from {u}" for r, u in ways) + ")")
            todo.discard(root)
        elif len(roots) > 1 or many:
            cands = [f"{c} on {n}" for n in weak + many for c in conns_on(n)] + \
                    [f"the entry of {n}" for n in strong]
            for n in group:
                if n in todo and n in report["nets"]:
                    report["nets"][n]["notes"].append(
                        "more than one possible source joined by series parts (" + "; ".join(cands) +
                        "): declare the entry")
    for n in sorted(todo):
        rep = report["nets"][n]
        rep["state"] = "incomplete"
        conns = conns_on(n)
        if not any("declare the entry" in x or "series path" in x for x in rep["notes"]):
            rep["notes"].append("where current enters is unknown: " + (
                f"connectors {', '.join(conns)} (declare the entry)" if conns
                else "no connector or modelled regulator feeds it (declare_power_entry)"))
    unresolved[:] = sorted(todo)


def analyze(cu: Copper, cir_text: str, *, rails: dict[str, float], ground_nets: set[str],
            budgets: dict[str, float], parts: dict[str, PartInfo], work: Path,
            entries: dict[str, list[str]] | None = None, pitch_mm: float = 0.25, temp_c: float = 25.0,
            via_plating_mm: float = 0.02,
            conversions: dict[tuple[str, str], float | None] | None = None) -> dict:
    """Voltage drop on every declared rail and ground net of a routed board.

    *rails*: declared rail -> nominal volts. *ground_nets*: board ground net names. *budgets*:
    declared net currents (A). *entries*: net -> board refs where current enters (overrides the
    single-connector rule). *conversions*: (input rail, output rail) -> declared efficiency (None
    when not declared), for parts without a model whose power-output pin feeds a rail. Returns
    the report (JSON-ready); ``state`` is ``pass``, ``fail`` (a part's supply pins below its
    datasheet minimum) or ``incomplete``.

    Where current enters a rail, in order: a declared entry; a modelled regulator driving it; a
    part's power-output pin; the one connector on it; a two-pin series part (fuse, ferrite,
    inductor, diode, resistor of 1 ohm or less) from a rail whose entry is known. Anything else
    is ``incomplete``: the check never guesses between candidates.
    """
    from openhac.compiler.ngspice_runner import op_did_not_converge, parse_ngspice_op_voltages, run_ngspice_headless
    from openhac.compiler.spice_nodes import ground_alias_set, spice_token

    entries = dict(entries or {})
    board_nets = {p.net for p in cu.pads}
    gnames = ground_alias_set(sorted(ground_nets))
    nets = [n for n in sorted(rails) if n in board_nets and n not in ground_nets]
    nets += [g for g in sorted(ground_nets) if g in board_nets]
    token = {n: spice_token(n, ground_names=gnames) for n in nets}
    report: dict = {"schema": "openhac.power_integrity.v1", "assumptions": list(cu.notes), "nets": {}, "parts": [],
                    "state": "pass"}
    report["assumptions"] += [
        f"copper resistivity {rho_cu(temp_c):.4g} ohm*m (annealed copper at {temp_c:g} C)",
        f"via plating {via_plating_mm * 1000:g} um (not on the board; fab dependent)",
        f"zones meshed on a {pitch_mm:g} mm grid",
    ]

    # 1. Current into every terminal on a power net, from the operating point.
    am_deck, meta = insert_pin_ammeters(cir_text)
    from openhac.compiler.ngspice_runner import floating_nodes_in_netlist

    if floating_nodes_in_netlist(cir_text):
        # As handoff simulation does: nodes left floating by unmodelled parts solve through 1 TOhm.
        am_deck = am_deck.replace("\n", "\n.options rshunt=1e12\n", 1)
        report["assumptions"].append("floating SPICE nodes (parts without a model) solved through a 1 TOhm shunt")
    work.mkdir(parents=True, exist_ok=True)
    (work / "power_currents.cir").write_text(am_deck, encoding="utf-8")
    log = Path(run_ngspice_headless(work / "power_currents.cir", log_path=work / "power_currents.log",
                                    timeout_s=300)).read_text(encoding="utf-8", errors="replace")
    bad = op_did_not_converge(log)
    if bad:
        report.update(state="incomplete", reason=f"operating point did not converge ({bad})")
        return report
    branch = parse_branch_currents(log)
    wild = sorted((abs(a), am) for am, a in branch.items() if am in meta and abs(a) > NONPHYSICAL_A)
    if wild:
        amps, am = wild[-1]
        report.update(state="fail", reason=(
            f"{meta[am][0]} carries {amps:.3g} A in the operating point: non-physical, so the circuit has an "
            "error (e.g. a diode straight across a rail with nothing to limit its current)"))
        return report
    op_volts = {k.lower(): v for k, v in parse_ngspice_op_voltages(log).items()}
    ports = subckt_ports(cir_text)
    inst_model = {}
    for ln in cir_text.splitlines():
        t = ln.split()
        if t and t[0][:1].upper() == "X":
            inst_model[t[0]] = [x for x in t[1:] if "=" not in x][-1].lower()

    refs = {p.ref for p in cu.pads}
    pads_on: dict[tuple[str, str], list[str]] = defaultdict(list)  # (ref, net) -> pad numbers
    for p in cu.pads:
        if p.num not in pads_on[(p.ref, p.net)]:
            pads_on[(p.ref, p.net)].append(p.num)
    tok_nets: dict[str, list[str]] = defaultdict(list)
    for n, tok in token.items():
        tok_nets[tok.lower()].append(n)

    inj_pin: dict[tuple[str, str, str], float] = defaultdict(float)  # (net, ref, pad) -> A into the part
    power_w: dict[str, float] = defaultdict(float)  # part -> W dissipated (sum of V * I over its terminals)
    power_basis: dict[str, str] = {}
    for am, (dev, node, pos) in meta.items():
        i_am = branch.get(am)
        ref = device_ref(dev, refs)
        if i_am is None or ref is None:
            continue
        power_w[ref] += (0.0 if node == "0" else op_volts.get(node, 0.0)) * i_am
        cand = [n for n in tok_nets.get(node, []) if pads_on.get((ref, n))]
        if not cand:
            continue
        net = cand[0]
        pin = None
        model = inst_model.get(dev)
        if model and model in ports and pos - 1 < len(ports[model]):
            port = ports[model][pos - 1]
            if port.startswith("P") and port[1:] in pads_on[(ref, net)]:
                pin = port[1:]
        targets = [pin] if pin else pads_on[(ref, net)]
        for num in targets:
            inj_pin[(net, ref, num)] += i_am / len(targets)

    # 2. Where current enters each net, and where it comes from upstream.
    skipped = skipped_parts(cir_text)
    rail_v = {n: op_volts.get(token[n].lower(), rails.get(n, 0.0)) for n in nets if n not in ground_nets}
    gnd_net = next((g for g in sorted(ground_nets) if g in board_nets), None)
    net_of_pad = {(p.ref, p.num): p.net for p in cu.pads}
    nets_of_ref: dict[str, set[str]] = defaultdict(set)
    pad_total: dict[str, int] = defaultdict(int)
    for p in cu.pads:
        nets_of_ref[p.ref].add(p.net)
        pad_total[p.ref] += 1
    drivers: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for ref, info in parts.items():
        for num in getattr(info.model, "drives", None) or ():
            for n in nets:
                if num in pads_on.get((ref, n), []):
                    drivers[n].append((ref, num))

    def conns_on(n: str) -> list[str]:
        return sorted(r for r, why in skipped.items() if _is_connector(why) and pads_on.get((r, n)))

    entry_src: dict[str, list[tuple[str, str]]] = {}
    upstream: dict[str, tuple[str, str, str]] = {}  # net -> (net above, part, its pad there)
    up_eff: dict[str, float] = {}  # net -> efficiency of the converter feeding it (absent: linear / series)
    conversions = dict(conversions or {})
    sources: dict[str, list[tuple[str, str]]] = defaultdict(list)  # power-output pins of parts with no model
    for ref, info in parts.items():
        if getattr(info.model, "drives", None):
            continue
        for num in info.power_out:
            n_out = net_of_pad.get((ref, num))
            if n_out in nets and n_out not in ground_nets:
                sources[n_out].append((ref, num))
    rail_entry_conns: set[str] = set()
    unresolved: list[str] = []
    for n in nets:
        rep = report["nets"].setdefault(n, {"state": "pass", "notes": []})
        if n in ground_nets:
            continue
        if n in entries:
            entry_src[n] = [(r, num) for r in entries[n] for num in pads_on.get((r, n), [])]
            rep["entry"] = f"declared: {', '.join(entries[n])}"
            rail_entry_conns.update(r for r in entries[n] if _is_connector(skipped.get(r, "")))
        elif drivers.get(n):
            entry_src[n] = drivers[n]
            rep["entry"] = "driven by " + ", ".join(sorted({r for r, _ in drivers[n]})) + " (generated model)"
            for ref, _num in drivers[n]:
                for pin, _refpin, _lo, _hi, label in getattr(parts[ref].model, "ranges", None) or ():
                    if label == "input voltage" and (ref, pin) in net_of_pad:
                        upstream[n] = (net_of_pad[(ref, pin)], ref, pin)
        elif sources.get(n):
            entry_src[n] = sources[n]
            srefs = sorted({r for r, _ in sources[n]})
            rep["entry"] = "power output of " + ", ".join(srefs)
            for r in srefs:
                if _is_connector(skipped.get(r, "")):
                    rail_entry_conns.add(r)
            if len(srefs) == 1:
                r = srefs[0]
                ins = sorted({net_of_pad[(r, num)] for num in parts[r].power_in if (r, num) in net_of_pad}
                             - set(ground_nets) - {n})
                if len(ins) == 1:
                    pin_in = next(num for num in parts[r].power_in if net_of_pad.get((r, num)) == ins[0])
                    upstream[n] = (ins[0], r, pin_in)
                    eff = conversions.get((ins[0], n))
                    if eff:
                        up_eff[n] = float(eff)
                    else:
                        rep["notes"].append(f"{r} has no model and no declared conversion efficiency from {ins[0]}: "
                                            f"its input current is taken equal to its output (linear regulator)")
                elif len(ins) > 1:
                    rep["notes"].append(f"{r} has power inputs on {', '.join(ins)}: its input current is not "
                                        "carried upstream")
        else:
            unresolved.append(n)
    _resolve_by_series_groups(
        nets=nets, unresolved=unresolved, ground_nets=ground_nets, parts=parts, nets_of_ref=nets_of_ref,
        pad_total=pad_total, pads_on=pads_on, conns_on=conns_on, entry_src=entry_src, upstream=upstream,
        rail_entry_conns=rail_entry_conns, report=report, declared=entries)
    for n in nets:
        if n not in ground_nets:
            continue
        rep = report["nets"][n]
        back = sorted(r for r in rail_entry_conns if pads_on.get((r, n)))
        if n in entries:
            entry_src[n] = [(r, num) for r in entries[n] for num in pads_on.get((r, n), [])]
            rep["entry"] = f"declared: {', '.join(entries[n])}"
        elif back:  # ground current returns to where the supply came in
            entry_src[n] = [(r, num) for r in back for num in pads_on[(r, n)]]
            rep["entry"] = f"return to {', '.join(back)} (where the supply enters)"
        elif len(conns_on(n)) == 1:
            c = conns_on(n)[0]
            entry_src[n] = [(c, num) for num in pads_on[(c, n)]]
            rep["entry"] = f"connector {c}"
        else:
            rep["state"] = "incomplete"
            conns = conns_on(n)
            rep["notes"].append("where current returns is unknown: " + (
                f"connectors {', '.join(conns)} (declare the entry)" if conns
                else "no connector or modelled regulator feeds it (declare_power_entry)"))

    # 3. Parts with no model: the declared budget's remainder, split evenly; the same current is
    # carried up through the regulator or series part that feeds the rail.
    def volts_of(n: str) -> float:
        if n in rail_v:
            return rail_v[n]
        return op_volts.get(spice_token(n, ground_names=gnames).lower(), rails.get(n, 0.0))

    def push_up(n: str, amps: float) -> None:
        seen: set[str] = set()
        while n in upstream and n not in seen:
            seen.add(n)
            n2, ref, pad = upstream[n]
            if n in up_eff:
                # A converter: input power = output power / efficiency.
                p_out = amps * volts_of(n)
                amps_in = p_out / (up_eff[n] * volts_of(n2)) if volts_of(n2) > 0 else amps
                power_w[ref] += p_out * (1.0 / up_eff[n] - 1.0)
                power_basis[ref] = "declared budget through a declared conversion efficiency"
            else:
                # Linear regulator or series part: the same current, (Vin - Vout) * I dissipated.
                amps_in = amps
                power_w[ref] += amps * max(0.0, volts_of(n2) - volts_of(n))
                power_basis[ref] = ("SPICE + declared budget passed through" if ref in parts and parts[ref].model
                                    else "declared budget passed through")
            inj_pin[(n2, ref, pad)] += amps_in
            amps = amps_in
            n = n2

    def depth(n: str) -> int:
        d, seen = 0, set()
        while n in upstream and n not in seen:
            seen.add(n)
            n = upstream[n][0]
            d += 1
        return d

    for n in sorted((x for x in nets if x not in ground_nets), key=lambda x: -depth(x)):
        rep = report["nets"][n]
        # A pin that feeds this rail, or takes current from it to make another rail, is not a load:
        # that current comes through push_up. Other pins of the same part on the rail are (an MCU
        # whose internal regulator feeds its own core).
        feed_pins = set(entry_src.get(n, [])) | {(ref, pad) for (n2, ref, pad) in upstream.values() if n2 == n}
        load_pads = {r: [num for num in pads_on.get((r, n), []) if (r, num) not in feed_pins]
                     for r, why in skipped.items() if not _is_connector(why)}
        unknown = sorted(r for r, pl in load_pads.items() if pl)
        if not unknown:
            continue
        src_n = set(entry_src.get(n, []))
        drawn = sum(a for (nn, r, num), a in inj_pin.items() if nn == n and a > 0 and (r, num) not in src_n)
        budget = budgets.get(n)
        if budget is None:
            rep["state"] = "incomplete"
            rep["notes"].append(f"no SPICE model and no declared current budget for {', '.join(unknown)}: "
                                "their draw is unknown and left out")
            continue
        rest = max(0.0, float(budget) - drawn)
        if drawn > float(budget) * 1.0001:
            rep["notes"].append(f"declared budget {budget:g} A is below the {drawn * 1000:.4g} mA the modelled parts "
                                "draw: the budget is inconsistent with the design")
        each = rest / len(unknown)
        rep["notes"].append(f"no SPICE model for {', '.join(unknown)}: the declared budget {budget:g} A minus "
                            f"{drawn * 1000:.3g} mA drawn by modelled parts is split evenly ({each * 1000:.3g} mA each)")
        for r in unknown:
            power_w[r] += each * rail_v.get(n, 0.0)
            power_basis[r] = "declared budget (no SPICE model); all of it dissipated in the part"
            for num in load_pads[r]:
                inj_pin[(n, r, num)] += each / len(load_pads[r])
            if gnd_net:
                gpads = pads_on.get((r, gnd_net), [])
                for num in gpads:
                    inj_pin[(gnd_net, r, num)] -= each / len(gpads)
        push_up(n, rest)

    # 4. Meshes and connectivity.
    solve_list: list[tuple[Mesh, list[int], dict[int, float]]] = []
    probe: list[tuple[int, int]] = []
    pad_node_of: dict[tuple[int, str, str], int] = {}
    mesh_no: dict[str, int] = {}
    for n in nets:
        rep = report["nets"][n]
        if n not in entry_src:
            continue
        src = entry_src[n]
        m = build_mesh(cu, n, pitch_mm=pitch_mm, temp_c=temp_c, via_plating_mm=via_plating_mm)
        ref_nodes = [i for key in src for i in m.pad_nodes.get(key, [])]
        comp = components(m)
        live = {comp[i] for i in ref_nodes}
        keep = {i for i in range(len(comp)) if comp[i] in live}
        m.res = [r for r in m.res if r[0] in keep]
        inj: dict[int, float] = {}
        src_set = set(src)
        for (nn, r, num), amps in inj_pin.items():
            if nn != n or (r, num) in src_set:
                continue
            nodes = [i for i in m.pad_nodes.get((r, num), []) if i in keep]
            if not nodes:
                if abs(amps) > 1e-9:
                    rep["state"] = "incomplete"
                    rep["notes"].append(f"{r} pad {num} draws {amps * 1000:.3g} mA but no copper joins it to the entry")
                continue
            inj[nodes[0]] = inj.get(nodes[0], 0.0) - amps
        mi = len(solve_list)
        mesh_no[n] = mi
        solve_list.append((m, ref_nodes, inj))
        for (r, num), nodes in m.pad_nodes.items():
            live_nodes = [i for i in nodes if i in keep]
            if live_nodes:
                pad_node_of[(mi, r, num)] = live_nodes[0]
                probe.append((mi, live_nodes[0]))
        rep["current_a"] = round(abs(sum(inj.values())), 6)
        rep["mesh"] = {"nodes": len(keep), "resistors": len(m.res)}

    volts = solve_meshes(solve_list, probe, work) if solve_list else {}

    def v_at(n: str, ref: str, num: str) -> float | None:
        mi = mesh_no.get(n)
        if mi is None:
            return None
        node = pad_node_of.get((mi, ref, num))
        if node is None:
            return None
        if node in set(solve_list[mi][1]):
            return 0.0
        return volts.get((mi, node))

    # 5. Drop per net, then each part's supply against its datasheet range.
    for n, mi in mesh_no.items():
        rep = report["nets"][n]
        worst = None
        for (m2, r, num), _node in pad_node_of.items():
            if m2 != mi:
                continue
            v = v_at(n, r, num)
            if v is not None and (worst is None or abs(v) > abs(worst[0])):
                worst = (v, r, num)
        if worst:
            key = "worst_rise_mv" if n in ground_nets else "worst_drop_mv"
            rep[key] = round(abs(worst[0]) * 1000, 3)
            rep["worst_at"] = f"{worst[1]} pad {worst[2]}"
    for ref, info in sorted(parts.items()):
        gm = info.model
        for pin, refpin, vmin, vmax, label in getattr(gm, "ranges", None) or ():
            n_a, n_b = net_of_pad.get((ref, pin)), net_of_pad.get((ref, refpin))
            if n_a not in mesh_no or (n_b not in mesh_no and n_b not in ground_nets):
                continue
            va, vb = v_at(n_a, ref, pin), (v_at(n_b, ref, refpin) if n_b in mesh_no else 0.0)
            if va is None or vb is None:
                continue
            nominal = rail_v.get(n_a, 0.0) - rail_v.get(n_b, 0.0)
            seen = nominal + va - vb
            row = {"ref": ref, "check": label, "nominal_v": round(nominal, 4), "at_pins_v": round(seen, 4),
                   "drop_mv": round((nominal - seen) * 1000, 3),
                   "min_v": None if vmin is None else round(float(vmin), 4),
                   "max_v": None if vmax is None else round(float(vmax), 4)}
            row["ok"] = not (vmin is not None and seen < vmin)
            report["parts"].append(row)
            if not row["ok"]:
                report["state"] = "fail"
    report["power_w"] = {r: round(w, 6) for r, w in sorted(power_w.items()) if abs(w) > 1e-9}
    report["power_basis"] = {r: power_basis.get(r, "SPICE operating point") for r in report["power_w"]}
    if report["state"] != "fail" and any(r["state"] != "pass" for r in report["nets"].values()):
        report["state"] = "incomplete"
    return report


def report_markdown(rep: dict) -> str:
    lines = ["# Power integrity: DC voltage drop (L4-ANA-008) and board temperature", "", f"State: **{rep.get('state')}**", ""]
    if rep.get("reason"):
        lines += [rep["reason"], ""]
    lines += ["| Net | Entry | Current | Worst drop / rise | At | State |", "|---|---|---|---|---|---|"]
    for n, r in rep.get("nets", {}).items():
        d = r.get("worst_drop_mv", r.get("worst_rise_mv"))
        cur = r.get("current_a")
        lines.append(f"| {n} | {r.get('entry', '-')} | {'-' if cur is None else f'{cur * 1000:.3g} mA'} | "
                     f"{'-' if d is None else f'{d:.3g} mV'} | {r.get('worst_at', '-')} | {r['state']} |")
    if rep.get("parts"):
        lines += ["", "| Part | Check | Nominal | At pins | Drop | Datasheet min | OK |", "|---|---|---|---|---|---|---|"]
        for p in rep["parts"]:
            lines.append(f"| {p['ref']} | {p['check']} | {p['nominal_v']:.4g} V | {p['at_pins_v']:.4g} V | "
                         f"{p['drop_mv']:.3g} mV | {'-' if p['min_v'] is None else p['min_v']} | {'yes' if p['ok'] else 'NO'} |")
    th = rep.get("thermal")
    if th:
        hot = th.get("hottest") or {}
        lines += ["", "## Board temperature", "",
                  f"Total dissipation {th['total_w'] * 1000:.4g} mW; hottest {hot.get('temp_c', '-')} C "
                  f"at ({hot.get('x_mm', '-')}, {hot.get('y_mm', '-')}) mm on {hot.get('layer', '-')}.", "",
                  "| Part | Power | Power from | Board under part | Tj estimate | Tj (theta_JA only) | Tj max |",
                  "|---|---|---|---|---|---|---|"]
        for r in sorted(th.get("parts", []), key=lambda r: -r["power_w"]):
            lines.append(f"| {r['ref']} | {r['power_w'] * 1000:.4g} mW | {r.get('power_basis', '-')} | "
                         f"{r['board_temp_c']} C | {r.get('tj_est_c', '-')} | {r.get('tj_theta_ja_c', '-')} | "
                         f"{r.get('tj_max_c', '-')} |")
        lines += ["", "Thermal assumptions:", *[f"- {a}" for a in th.get("assumptions", [])]]
    notes = [f"- {n}: {x}" for n, r in rep.get("nets", {}).items() for x in r.get("notes", [])]
    if notes:
        lines += ["", "Notes:", *notes]
    lines += ["", "Assumptions:", *[f"- {a}" for a in rep.get("assumptions", [])], ""]
    return "\n".join(lines)
