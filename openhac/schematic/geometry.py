"""Real symbol geometry (body outline, pins) for schematic placement.

Placement used to size each symbol from its pin count. This reads the library symbol the
schematic will actually use: body graphics extents and every pin's connection point and
outward direction. Coordinates are symbol-local (KiCad library: Y up); ``world_*`` helpers
convert to sheet coordinates (Y down) for an instance at ``(x, y, rot)``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from openhac.util.sexpr import child, children, parse, walk, xy

Box = tuple[float, float, float, float]

# KiCad pin "rot" is the direction from the connection point toward the body; the
# outward direction (where a wire leaves the pin) is the opposite.
_DIR = {0: (1.0, 0.0), 90: (0.0, 1.0), 180: (-1.0, 0.0), 270: (0.0, -1.0)}


@dataclass(frozen=True)
class PinGeom:
    number: str
    name: str
    x: float
    y: float
    rot: int  # library pin angle
    length: float

    @property
    def outward(self) -> tuple[float, float]:
        dx, dy = _DIR.get(self.rot % 360, (1.0, 0.0))
        return (-dx, -dy)


@dataclass(frozen=True)
class SymbolGeom:
    body: Box  # local, Y up
    pins: tuple[PinGeom, ...] = field(default_factory=tuple)

    def pin(self, number: str) -> PinGeom | None:
        return next((p for p in self.pins if p.number == str(number)), None)


def _box(points) -> Box | None:
    pts = list(points)
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def geometry_from_symbol_text(text: str) -> SymbolGeom | None:
    tree = parse(text)
    pts: list[tuple[float, float]] = []
    for kind in ("rectangle", "polyline", "arc", "circle", "bezier"):
        for g in walk(tree, kind):
            if kind == "rectangle":
                pts += [xy(child(g, "start"))[:2], xy(child(g, "end"))[:2]]
            elif kind == "circle":
                cx, cy = xy(child(g, "center"))[:2]
                r = float((child(g, "radius") or [0, 0])[1])
                pts += [(cx - r, cy - r), (cx + r, cy + r)]
            elif kind == "arc":
                pts += [xy(child(g, k))[:2] for k in ("start", "mid", "end") if child(g, k) is not None]
            else:
                p = child(g, "pts")
                pts += [xy(q)[:2] for q in children(p, "xy")] if p is not None else []
    pins = []
    for p in walk(tree, "pin"):
        at = xy(child(p, "at"))
        if len(at) < 2:
            continue
        num = child(p, "number")
        name = child(p, "name")
        length = child(p, "length")
        plen = float(length[1]) if length is not None else 0.0
        rot = int(round(at[2])) if len(at) > 2 else 0
        pg = PinGeom(str(num[1]) if num else "", str(name[1]) if name else "", at[0], at[1], rot, plen)
        pins.append(pg)
        # The pin line from the connection point to the body belongs to the outline too.
        dx, dy = _DIR.get(rot % 360, (1.0, 0.0))
        pts.append((at[0] + dx * plen, at[1] + dy * plen))
    body = _box(pts) or _box((p.x, p.y) for p in pins) or (-1.27, -1.27, 1.27, 1.27)
    return SymbolGeom(body=body, pins=tuple(pins))


@lru_cache(maxsize=1024)
def _geometry_from_lib(path: str, name: str, mtime: int) -> SymbolGeom | None:  # noqa: ARG001
    from openhac.compiler.kicad_sym_pinpos import resolve_symbol_tree_for_pins

    text = Path(path).read_text(encoding="utf-8", errors="replace")
    tree = resolve_symbol_tree_for_pins(text, name)
    return geometry_from_symbol_text(tree) if tree else None


def symbol_geometry(lib_id: str, explicit_libs: dict[str, str | Path] | None = None) -> SymbolGeom | None:
    """Geometry of ``Library:Name`` from the installed / generated symbol libraries."""
    from openhac.compiler.kicad_sym_pinpos import find_symbol_library_file, parse_kicad_symbol_id

    parsed = parse_kicad_symbol_id(lib_id)
    if not parsed:
        return None
    lib, name = parsed
    path = Path(explicit_libs[lib]) if explicit_libs and lib in explicit_libs else find_symbol_library_file(lib)
    if path is None or not Path(path).is_file():
        return None
    return _geometry_from_lib(str(path), name, Path(path).stat().st_mtime_ns)


def to_world(local: tuple[float, float], at: tuple[float, float], rot: float) -> tuple[float, float]:
    """Symbol-local point → sheet point for an instance at *at* rotated by *rot* degrees."""
    r = math.radians(rot)
    x, y = local
    xr = x * math.cos(r) - y * math.sin(r)
    yr = x * math.sin(r) + y * math.cos(r)
    return (at[0] + xr, at[1] - yr)


def world_dir(local_dir: tuple[float, float], rot: float) -> tuple[float, float]:
    r = math.radians(rot)
    x, y = local_dir
    xr = x * math.cos(r) - y * math.sin(r)
    yr = x * math.sin(r) + y * math.cos(r)
    return (round(xr), round(-yr))


def world_box(local: Box, at: tuple[float, float], rot: float) -> Box:
    x0, y0, x1, y1 = local
    pts = [to_world(p, at, rot) for p in ((x0, y0), (x1, y0), (x0, y1), (x1, y1))]
    return _box(pts)  # type: ignore[return-value]
