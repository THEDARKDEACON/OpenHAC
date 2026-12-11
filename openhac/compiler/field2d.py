"""Quasi-static 2D field solver for PCB transmission-line cross-sections.

Solves Laplace's equation (div eps grad V = 0) on a graded rectilinear grid by finite volumes,
once with the real dielectrics (capacitance matrix C) and once in vacuum (C0); the inductance
matrix is L = mu0 eps0 C0^-1 (exact for TEM, a good approximation for quasi-TEM microstrip).
From C and L come impedances (single, odd, even, differential), effective permittivity,
delay, and the near- and far-end crosstalk coefficients of any pair of lines.

Geometry in mm, results per metre. The outer box is Neumann (no flux through it): keep it a
few dielectric heights away from the lines; ``auto_box`` does. Validated against exact
results (Cohn's stripline and coupled-stripline formulas, a homogeneous line's L*C) and
Hammerstad-Jensen microstrip in ``tests/test_field2d.py``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

EPS0 = 8.8541878128e-12
MU0 = 4e-7 * math.pi
C_LIGHT = 1.0 / math.sqrt(EPS0 * MU0)


@dataclass(frozen=True)
class Box:
    x0: float
    y0: float
    x1: float
    y1: float


@dataclass
class CrossSection:
    """Conductors and dielectric slabs. ``signals``: rectangles, one per line (index order is the
    matrix order). ``grounds``: rectangles held at 0 V (planes, coplanar pours). ``slabs``:
    (y0, y1, eps_r) layers spanning the full width; anything not covered is air."""

    signals: list[Box] = field(default_factory=list)
    grounds: list[Box] = field(default_factory=list)
    slabs: list[tuple[float, float, float]] = field(default_factory=list)
    domain: Box | None = None

    def eps_at(self, x: float, y: float, vacuum: bool = False) -> float:
        if vacuum:
            return 1.0
        for y0, y1, er in self.slabs:
            if y0 <= y <= y1:
                return er
        return 1.0


@dataclass
class LineParams:
    C: list[list[float]]  # F/m, Maxwell capacitance matrix
    L: list[list[float]]  # H/m
    C0: list[list[float]]

    def z0(self, i: int = 0) -> float:
        """Impedance of line *i* with the others held at 0 V (isolated-line value when alone)."""
        return math.sqrt(self.L[i][i] / self.C[i][i])

    def eps_eff(self, i: int = 0) -> float:
        return self.C[i][i] / self.C0[i][i]

    def delay_s_per_m(self, i: int = 0) -> float:
        return math.sqrt(self.L[i][i] * self.C[i][i])

    def z_odd(self, i: int = 0, j: int = 1) -> float:
        return math.sqrt((self.L[i][i] - self.L[i][j]) / (self.C[i][i] - self.C[i][j]))

    def z_even(self, i: int = 0, j: int = 1) -> float:
        return math.sqrt((self.L[i][i] + self.L[i][j]) / (self.C[i][i] + self.C[i][j]))

    def z_diff(self, i: int = 0, j: int = 1) -> float:
        return 2.0 * self.z_odd(i, j)

    def next_coefficient(self, aggressor: int, victim: int) -> float:
        """Saturated backward (near-end) crosstalk: Kb = (Lm/L + Cm/C) / 4 (coupled lines longer
        than half the edge's spatial extent reach it)."""
        a, v = aggressor, victim
        lm = self.L[a][v] / math.sqrt(self.L[a][a] * self.L[v][v])
        cm = -self.C[a][v] / math.sqrt(self.C[a][a] * self.C[v][v])
        return (lm + cm) / 4.0

    def fext_coefficient_s_per_m(self, aggressor: int, victim: int) -> float:
        """Forward (far-end) crosstalk per metre: V_fext = Kf * length * dV/dt,
        Kf = (Cm/C - Lm/L) * sqrt(LC) / 2 (zero in a homogeneous dielectric)."""
        a, v = aggressor, victim
        lm = self.L[a][v] / math.sqrt(self.L[a][a] * self.L[v][v])
        cm = -self.C[a][v] / math.sqrt(self.C[a][a] * self.C[v][v])
        return (cm - lm) * self.delay_s_per_m(a) / 2.0


def _graded(lines: list[float], fine: float, coarse: float, ratio: float = 1.35) -> list[float]:
    """Grid lines through every key coordinate, fine at them and growing geometrically between."""
    keys = sorted(set(round(v, 9) for v in lines))
    out = [keys[0]]
    for a, b in zip(keys, keys[1:]):
        gap = b - a
        if gap <= fine * 1.01:
            out.append(b)
            continue
        # Grow from both ends towards the middle.
        left, right = [a], [b]
        step = fine
        while True:
            if left[-1] + step >= right[-1] - step:
                break
            left.append(left[-1] + step)
            right.append(right[-1] - step)
            step = min(step * ratio, coarse)
        out.extend(sorted(set(round(v, 9) for v in left[1:] + right)))
    return sorted(set(out))


def auto_box(cs: CrossSection, margin: float | None = None) -> Box:
    xs = [v for b in cs.signals + cs.grounds for v in (b.x0, b.x1)]
    ys = [v for b in cs.signals + cs.grounds for v in (b.y0, b.y1)] + [v for s in cs.slabs for v in s[:2]]
    span = max(max(xs) - min(xs), max(ys) - min(ys), 1e-3)
    m = margin if margin is not None else 4.0 * span
    return Box(min(xs) - m, min(ys) - 0.0, max(xs) + m, max(ys) + m)


def solve(cs: CrossSection, *, fine: float | None = None, coarse: float | None = None) -> LineParams:
    """C, L (and vacuum C0) per metre for the signal conductors of *cs*."""
    import numpy as np
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import splu

    dom = cs.domain or auto_box(cs)
    feats = [min(b.x1 - b.x0, b.y1 - b.y0) for b in cs.signals] or [0.1]
    fine = fine or max(min(feats) / 8.0, 1e-4)
    span = max(dom.x1 - dom.x0, dom.y1 - dom.y0)
    coarse = coarse or span / 40.0
    xk = [dom.x0, dom.x1] + [v for b in cs.signals + cs.grounds for v in (b.x0, b.x1)]
    yk = [dom.y0, dom.y1] + [v for b in cs.signals + cs.grounds for v in (b.y0, b.y1)] + \
         [v for s in cs.slabs for v in s[:2]]
    xs = [x for x in _graded(xk, fine, coarse) if dom.x0 <= x <= dom.x1]
    ys = [y for y in _graded(yk, fine, coarse) if dom.y0 <= y <= dom.y1]
    nx, ny = len(xs), len(ys)
    dx = np.diff(xs)
    dy = np.diff(ys)

    def owner(x: float, y: float) -> int:
        """-1 free, 0 ground, k+1 signal k."""
        for k, b in enumerate(cs.signals):
            if b.x0 - 1e-12 <= x <= b.x1 + 1e-12 and b.y0 - 1e-12 <= y <= b.y1 + 1e-12:
                return k + 1
        for b in cs.grounds:
            if b.x0 - 1e-12 <= x <= b.x1 + 1e-12 and b.y0 - 1e-12 <= y <= b.y1 + 1e-12:
                return 0
        return -1

    own = np.array([[owner(xs[i], ys[j]) for j in range(ny)] for i in range(nx)])
    xc = (np.array(xs[:-1]) + np.array(xs[1:])) / 2
    yc = (np.array(ys[:-1]) + np.array(ys[1:])) / 2
    nsig = len(cs.signals)

    def capacitance(vacuum: bool) -> np.ndarray:
        eps = np.array([[cs.eps_at(xc[i], yc[j], vacuum) for j in range(ny - 1)] for i in range(nx - 1)])
        # Edge conductances: horizontal edge (i,j)-(i+1,j), vertical edge (i,j)-(i,j+1).
        gx = np.zeros((nx - 1, ny))
        for j in range(ny):
            below = eps[:, j - 1] * dy[j - 1] / 2 if j > 0 else 0.0
            above = eps[:, j] * dy[j] / 2 if j < ny - 1 else 0.0
            gx[:, j] = (below + above) / dx
        gy = np.zeros((nx, ny - 1))
        for i in range(nx):
            left = eps[i - 1, :] * dx[i - 1] / 2 if i > 0 else 0.0
            right = eps[i, :] * dx[i] / 2 if i < nx - 1 else 0.0
            gy[i, :] = (left + right) / dy
        free = own < 0
        idx = -np.ones((nx, ny), dtype=np.int64)
        idx[free] = np.arange(int(free.sum()))
        n = int(free.sum())
        rows, cols, vals = [], [], []
        diag = np.zeros(n)
        # Coupling from fixed nodes, per signal: b[:, k]
        bmat = np.zeros((n, nsig))

        def add(i1, j1, i2, j2, g):
            a, b = idx[i1, j1], idx[i2, j2]
            if a >= 0:
                diag[a] += g
                if b >= 0:
                    rows.append(a)
                    cols.append(b)
                    vals.append(-g)
                elif own[i2, j2] > 0:
                    bmat[a, own[i2, j2] - 1] += g
            if b >= 0:
                diag[b] += g
                if a >= 0:
                    rows.append(b)
                    cols.append(a)
                    vals.append(-g)
                elif own[i1, j1] > 0:
                    bmat[b, own[i1, j1] - 1] += g

        for i in range(nx - 1):
            for j in range(ny):
                add(i, j, i + 1, j, gx[i, j])
        for i in range(nx):
            for j in range(ny - 1):
                add(i, j, i, j + 1, gy[i, j])
        rows += list(range(n))
        cols += list(range(n))
        vals += list(diag)
        A = coo_matrix((vals, (rows, cols)), shape=(n, n)).tocsc()
        lu = splu(A)
        V = lu.solve(bmat)  # free-node voltages, one column per driven signal
        Cm = np.zeros((nsig, nsig))
        for k in range(nsig):
            full = np.zeros((nx, ny))
            full[free] = V[:, k]
            for q in range(nsig):
                full[own == q + 1] = 1.0 if q == k else 0.0
            # Charge on each signal: flux out of its nodes across edges to non-members.
            for q in range(nsig):
                m = own == q + 1
                qsum = 0.0
                d = full[:-1, :] - full[1:, :]
                e = m[:-1, :] & ~m[1:, :]
                qsum += float((gx * d * e).sum())
                e = m[1:, :] & ~m[:-1, :]
                qsum += float((gx * -d * e).sum())
                d = full[:, :-1] - full[:, 1:]
                e = m[:, :-1] & ~m[:, 1:]
                qsum += float((gy * d * e).sum())
                e = m[:, 1:] & ~m[:, :-1]
                qsum += float((gy * -d * e).sum())
                Cm[q, k] = qsum * EPS0
        return (Cm + Cm.T) / 2

    import numpy as _np

    C = capacitance(False)
    C0 = capacitance(True)
    L = MU0 * EPS0 * _np.linalg.inv(C0)
    return LineParams(C=C.tolist(), L=L.tolist(), C0=C0.tolist())


# --------------------------------------------------------------------------------------
# Common PCB cross-sections
# --------------------------------------------------------------------------------------


def microstrip(w: float, h: float, t: float, er: float, *, gap: float | None = None, n: int = 1,
               coplanar_gap: float | None = None, mask: tuple[float, float] | None = None) -> CrossSection:
    """*n* lines (1 or 2) of width *w*, thickness *t*, on a dielectric of height *h* over a plane;
    *gap* between lines; optional coplanar ground pour *coplanar_gap* away on each side;
    optional solder mask (thickness, eps_r) over the top."""
    sig = []
    x = 0.0
    for k in range(n):
        sig.append(Box(x, h, x + w, h + t))
        x += w + (gap or 0.0)
    width = x - (gap or 0.0)
    span = max(width, h) * 6 + 10 * h
    grounds = [Box(-span, -t, width + span, 0.0)]
    if coplanar_gap is not None:
        grounds += [Box(-span, h, -coplanar_gap, h + t), Box(width + coplanar_gap, h, width + span, h + t)]
    slabs = [(0.0, h, er)]
    if mask:
        slabs.append((h, h + t + mask[0], mask[1]))
    dom = Box(-span, -t, width + span, h + t + max(span / 2, 6 * h))
    return CrossSection(signals=sig, grounds=grounds, slabs=slabs, domain=dom)


def stripline(w: float, b: float, t: float, er: float, *, gap: float | None = None, n: int = 1) -> CrossSection:
    """*n* lines centred between two planes *b* apart (plane inner faces at y=0 and y=b)."""
    sig = []
    x = 0.0
    y0 = (b - t) / 2
    for k in range(n):
        sig.append(Box(x, y0, x + w, y0 + t))
        x += w + (gap or 0.0)
    width = x - (gap or 0.0)
    span = max(width, b) * 6
    grounds = [Box(-span, -0.035, width + span, 0.0), Box(-span, b, width + span, b + 0.035)]
    return CrossSection(signals=sig, grounds=grounds, slabs=[(0.0, b, er)],
                        domain=Box(-span, -0.035, width + span, b + 0.035))
