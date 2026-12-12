"""The board's layer stackup: one source for the board file, impedance and signal checks.

Order of precedence: a stackup declared on the board (``Board.declare_stackup``), the stackup
block of a ``.kicad_pcb``, then a stated default for the layer count. Every consumer reports
which one it used (``Stackup.source``).

Defaults are generic 1.6 mm FR4 boards, not any fab's:
* 2 layers: KiCad's own default (35 um copper, 1.51 mm core, eps_r 4.5, tan d 0.02).
* 4 layers: 35 um outer / 35 um inner copper, 0.2 mm prepreg (eps_r 4.4) under each outer layer,
  1.065 mm core (eps_r 4.6); a common 7628-prepreg build. A fab's own stackup should replace it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass(frozen=True)
class StackLayer:
    name: str
    kind: str  # "copper" | "dielectric"
    thickness_mm: float
    er: float | None = None
    loss_tangent: float | None = None
    material: str = ""


@dataclass
class Stackup:
    layers: list[StackLayer] = field(default_factory=list)
    source: str = ""

    @property
    def copper(self) -> list[str]:
        return [x.name for x in self.layers if x.kind == "copper"]

    @property
    def thickness_mm(self) -> float:
        return sum(x.thickness_mm for x in self.layers)

    def copper_mm(self, layer: str) -> float:
        for x in self.layers:
            if x.name == layer:
                return x.thickness_mm
        return 0.035

    def _between(self, a: str, b: str) -> tuple[float, float]:
        """Dielectric thickness and thickness-weighted eps_r between copper layers *a* and *b*."""
        names = [x.name for x in self.layers]
        i, j = sorted((names.index(a), names.index(b)))
        diel = [x for x in self.layers[i + 1:j] if x.kind == "dielectric"]
        copper = [x for x in self.layers[i + 1:j] if x.kind == "copper"]
        h = sum(x.thickness_mm for x in diel) + sum(x.thickness_mm for x in copper)
        er = sum((x.er or 4.5) * x.thickness_mm for x in diel) / max(sum(x.thickness_mm for x in diel), 1e-12)
        return h, er

    def geometry(self, layer: str, planes: set[str] | None = None) -> dict:
        """How a track on *layer* sees its reference: microstrip over the nearest plane, or
        stripline between the nearest planes above and below. *planes*: copper layers that are
        solid reference planes (default: every other copper layer)."""
        cu = self.copper
        if layer not in cu:
            raise ValueError(f"{layer} is not a copper layer of this stackup ({', '.join(cu)})")
        k = cu.index(layer)
        refs = [c for c in cu if c != layer and (planes is None or c in planes)]
        above = [c for c in refs if cu.index(c) < k]
        below = [c for c in refs if cu.index(c) > k]
        t = self.copper_mm(layer)
        if above and below:
            ha, era = self._between(above[-1], layer)
            hb, erb = self._between(layer, below[0])
            return {"kind": "stripline", "h_above_mm": ha, "h_below_mm": hb,
                    "er": (era * ha + erb * hb) / (ha + hb), "t_mm": t, "refs": [above[-1], below[0]]}
        ref = (above[-1:] or below[:1])
        if not ref:
            return {"kind": "none", "t_mm": t, "refs": []}
        h, er = self._between(layer, ref[0])
        return {"kind": "microstrip", "h_mm": h, "er": er, "t_mm": t, "refs": ref}

    def to_kicad(self) -> str:
        rows = ["    (stackup"]
        for x in self.layers:
            if x.kind == "copper":
                rows.append(f'      (layer "{x.name}" (type "copper") (thickness {x.thickness_mm:g}))')
            else:
                rows.append(f'      (layer "{x.name}" (type "{x.material or "core"}") (thickness {x.thickness_mm:g}) '
                            f'(material "FR4") (epsilon_r {x.er or 4.5:g}) (loss_tangent {x.loss_tangent or 0.02:g}))')
        rows.append("    )")
        return "\n".join(rows)


def default_stackup(n_copper: int) -> Stackup:
    if n_copper <= 2:
        return Stackup([StackLayer("F.Cu", "copper", 0.035),
                        StackLayer("dielectric 1", "dielectric", 1.51, 4.5, 0.02, "core"),
                        StackLayer("B.Cu", "copper", 0.035)],
                       source="default 2-layer 1.6 mm FR4 (KiCad's default stackup); not from a fab")
    if n_copper == 4:
        return Stackup([StackLayer("F.Cu", "copper", 0.035),
                        StackLayer("dielectric 1", "dielectric", 0.2, 4.4, 0.02, "prepreg"),
                        StackLayer("In1.Cu", "copper", 0.035),
                        StackLayer("dielectric 2", "dielectric", 1.065, 4.6, 0.02, "core"),
                        StackLayer("In2.Cu", "copper", 0.035),
                        StackLayer("dielectric 3", "dielectric", 0.2, 4.4, 0.02, "prepreg"),
                        StackLayer("B.Cu", "copper", 0.035)],
                       source="default 4-layer 1.6 mm FR4 (0.2 mm 7628 prepreg, 1.065 mm core); not from a fab")
    # Even layer counts above 4: evenly spaced, stated as such.
    n = max(2, n_copper)
    names = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]
    d = (1.6 - 0.035 * n) / (n - 1)
    layers: list[StackLayer] = []
    for i, nm in enumerate(names):
        layers.append(StackLayer(nm, "copper", 0.035))
        if i < n - 1:
            layers.append(StackLayer(f"dielectric {i + 1}", "dielectric", round(d, 4), 4.5, 0.02,
                                     "prepreg" if i % 2 == 0 else "core"))
    return Stackup(layers, source=f"default {n}-layer 1.6 mm FR4, evenly spaced dielectrics; not from a fab")


def parse_kicad_stackup(pcb_text: str) -> Stackup | None:
    """The ``(stackup ...)`` block of a .kicad_pcb, or None when the file has none."""
    i = pcb_text.find("(stackup")
    if i < 0:
        return None
    depth, j = 0, i
    while j < len(pcb_text):
        if pcb_text[j] == "(":
            depth += 1
        elif pcb_text[j] == ")":
            depth -= 1
            if depth == 0:
                break
        j += 1
    block = pcb_text[i:j + 1]
    layers: list[StackLayer] = []
    for m in re.finditer(r'\(layer\s+"([^"]+)"((?:[^()]|\((?:[^()]|\([^()]*\))*\))*)\)', block):
        name, body = m.group(1), m.group(2)
        typ = re.search(r'\(type\s+"([^"]+)"\)', body)
        th = re.search(r"\(thickness\s+([\d.eE+-]+)", body)
        if not typ or not th:
            continue
        t = typ.group(1).lower()
        if t == "copper":
            layers.append(StackLayer(name, "copper", float(th.group(1))))
        elif t in ("core", "prepreg") or name.lower().startswith("dielectric"):
            er = re.search(r"\(epsilon_r\s+([\d.eE+-]+)", body)
            lt = re.search(r"\(loss_tangent\s+([\d.eE+-]+)", body)
            layers.append(StackLayer(name, "dielectric", float(th.group(1)), float(er.group(1)) if er else 4.5,
                                     float(lt.group(1)) if lt else 0.02, t))
    if not any(x.kind == "copper" for x in layers):
        return None
    return Stackup(layers, source="stackup block of the board file")


def board_stackup(board) -> Stackup:
    """The stackup a Board will be built with: declared, else the default for its layer count."""
    st = getattr(board, "_stackup", None)
    if isinstance(st, Stackup):
        return st
    return default_stackup(int(getattr(board, "layers", 2) or 2))


def pcb_stackup(pcb_text: str, n_copper: int) -> Stackup:
    return parse_kicad_stackup(pcb_text) or default_stackup(n_copper)


KICAD_DEFAULT_CU_MM = 0.035
KICAD_DEFAULT_MASK_MM = 0.01  # per side


def kicad_default_stackup(n_copper: int, board_mm: float) -> Stackup:
    """The stackup KiCad assumes for a board file without a ``(stackup ...)`` block: 35 um
    copper on every layer, the board thickness less 10 um of solder mask per side, and the rest
    split evenly between the dielectrics. Measured against KiCad 10 DRC: a 1.6 mm 2-layer board's
    via spans 1.58 mm, a 1.0 mm board's 0.98 mm, a 1.6 mm 4-layer board's F.Cu-In1.Cu 0.5325 mm."""
    n = max(2, n_copper)
    names = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, n - 1)] + ["B.Cu"]
    d = (board_mm - 2 * KICAD_DEFAULT_MASK_MM - n * KICAD_DEFAULT_CU_MM) / (n - 1)
    layers: list[StackLayer] = []
    for i, nm in enumerate(names):
        layers.append(StackLayer(nm, "copper", KICAD_DEFAULT_CU_MM))
        if i < n - 1:
            layers.append(StackLayer(f"dielectric {i + 1}", "dielectric", d, 4.5, 0.02, "core"))
    return Stackup(layers, source=f"KiCad's default for a {board_mm:g} mm {n}-layer board without a stackup block")


def copper_heights(stackup: Stackup) -> dict[str, float]:
    """Depth of each copper layer as KiCad's length calculation measures a via's span: the outer
    layers at their outer surfaces, inner layers at their middles. A via between two layers
    counts the difference (KiCad 10 DRC: F.Cu-In1.Cu on 35 um / 0.2 mm / 35 um is 0.2525 mm,
    F.Cu-B.Cu the full copper-and-dielectric thickness)."""
    idx = [i for i, x in enumerate(stackup.layers) if x.kind == "copper"]
    out: dict[str, float] = {}
    pos = 0.0
    for i, x in enumerate(stackup.layers):
        if x.kind == "copper":
            if i == idx[0]:
                out[x.name] = pos
            elif i == idx[-1]:
                out[x.name] = pos + x.thickness_mm
            else:
                out[x.name] = pos + x.thickness_mm / 2
        pos += x.thickness_mm
    return out
