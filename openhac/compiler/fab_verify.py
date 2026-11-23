"""Check that a compiled board can actually be ordered: from a given fab, assembled by a given
assembler, from the files OpenHaC hands over.

Compiling cleanly (0 DRC) is not the same as being manufacturable at a particular fab. This
module measures the copper that was produced and the files that were written, and reports
per fab profile and per assembler profile:

* **fab capability** - the board's copper against the profile's minimums: layer count, track
  width, clearance rules, via drill and annular ring, plated hole size and ring, copper to
  board edge; and the route is complete (an unrouted board is not orderable);
* **fab files** - Gerbers for every copper layer, mask, silkscreen and the outline, an
  Excellon drill file when there are holes, a Gerber job file whose layer count matches,
  each Gerber well formed;
* **assembly files** - the assembler's BOM lists every fitted part exactly once and carries
  the part identifier that assembler needs (LCSC code, MPN, ...); the placement file lists
  every SMD part, inside the board outline, with a valid layer and rotation.

Geometry is read from the ``.kicad_pcb`` text (no pcbnew needed). Results are data, not
exceptions, so a benchmark can record them and a CLI can print them.
"""

from __future__ import annotations

import csv
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from openhac.util.sexpr import child, children, parse, xy

# ---------------------------------------------------------------------------------------
# Board geometry
# ---------------------------------------------------------------------------------------


@dataclass
class BoardGeometry:
    copper_layers: list[str] = field(default_factory=list)
    outline: tuple[float, float, float, float] | None = None  # x0, y0, x1, y1 (Edge.Cuts bbox)
    min_track_mm: float | None = None
    min_via_drill_mm: float | None = None
    min_via_ring_mm: float | None = None
    min_pth_drill_mm: float | None = None
    min_pth_ring_mm: float | None = None
    min_pth_where: str = ""  # footprint whose plated hole is the smallest
    min_copper_edge_mm: float | None = None
    holes: int = 0
    footprints: dict[str, dict[str, Any]] = field(default_factory=dict)  # ref -> {smd, x, y, side}


def _num(node, i: int = 1) -> float | None:
    try:
        return float(node[i])
    except (TypeError, ValueError, IndexError):
        return None


def _rot(px: float, py: float, deg: float) -> tuple[float, float]:
    r = math.radians(deg)
    return px * math.cos(r) + py * math.sin(r), -px * math.sin(r) + py * math.cos(r)


def _min(cur: float | None, v: float | None) -> float | None:
    if v is None:
        return cur
    return v if cur is None else min(cur, v)


def board_geometry(pcb_path: str | Path) -> BoardGeometry:
    root = parse(Path(pcb_path).read_text(encoding="utf-8", errors="replace"))
    g = BoardGeometry()
    layers = child(root, "layers")
    if layers is not None:
        for entry in layers[1:]:
            if isinstance(entry, list) and len(entry) > 1 and str(entry[1]).endswith(".Cu"):
                g.copper_layers.append(str(entry[1]))
    pts: list[tuple[float, float]] = []
    for kind in ("gr_line", "gr_rect", "gr_arc", "gr_poly", "gr_circle"):
        for item in children(root, kind):
            lay = child(item, "layer")
            if lay is not None and lay[1] == "Edge.Cuts":
                for k in ("start", "end", "mid"):
                    if child(item, k) is not None:
                        px_, py_ = xy(child(item, k))[:2]
                        pts.append((px_, py_))
                p = child(item, "pts")
                if p is not None:
                    for q in children(p, "xy"):
                        qx, qy = xy(q)[:2]
                        pts.append((qx, qy))
    if pts:
        g.outline = (min(p[0] for p in pts), min(p[1] for p in pts), max(p[0] for p in pts), max(p[1] for p in pts))

    def edge_gap(x: float, y: float, r: float) -> float | None:
        if g.outline is None:
            return None
        x0, y0, x1, y1 = g.outline
        return min(x - x0, x1 - x, y - y0, y1 - y) - r

    for kind in ("segment", "arc"):
        for s in children(root, kind):
            w = _num(child(s, "width"))
            g.min_track_mm = _min(g.min_track_mm, w)
            for k in ("start", "end"):
                if child(s, k) is not None and w is not None:
                    x, y = xy(child(s, k))[:2]
                    g.min_copper_edge_mm = _min(g.min_copper_edge_mm, edge_gap(x, y, w / 2))
    for v in children(root, "via"):
        size, drill = _num(child(v, "size")), _num(child(v, "drill"))
        g.holes += 1
        g.min_via_drill_mm = _min(g.min_via_drill_mm, drill)
        if size is not None and drill is not None:
            g.min_via_ring_mm = _min(g.min_via_ring_mm, (size - drill) / 2)
        if size is not None:
            x, y = xy(child(v, "at"))[:2]
            g.min_copper_edge_mm = _min(g.min_copper_edge_mm, edge_gap(x, y, size / 2))
    for z in children(root, "zone"):
        g.min_track_mm = _min(g.min_track_mm, _num(child(z, "min_thickness")))

    for fp in children(root, "footprint"):
        at = child(fp, "at")
        fx, fy = xy(at)[:2]
        frot = _num(at, 3) or 0.0
        layer = child(fp, "layer")
        side = "bottom" if layer is not None and str(layer[1]).startswith("B.") else "top"
        attr = child(fp, "attr")
        ref = ""
        for prop in children(fp, "property"):
            if len(prop) > 2 and prop[1] == "Reference":
                ref = str(prop[2])
        if not ref:
            for t in children(fp, "fp_text"):
                if len(t) > 2 and t[1] == "reference":
                    ref = str(t[2])
        flags = {str(a) for a in (attr[1:] if attr is not None else [])}
        if ref:
            g.footprints[ref] = {"smd": "smd" in flags, "x": fx, "y": fy, "side": side,
                                 "virtual": bool({"exclude_from_bom", "board_only"} & flags)}
        for pad in children(fp, "pad"):
            kind = str(pad[2]) if len(pad) > 2 else ""
            pat = child(pad, "at")
            psize = child(pad, "size")
            sw, sh = (_num(psize, 1) or 0.0), (_num(psize, 2) or 0.0)
            dnode = child(pad, "drill")
            d = None
            if dnode is not None:
                d = next((float(t) for t in dnode[1:] if isinstance(t, (int, float)) or re.fullmatch(r"[\d.]+", str(t))), None)
            if kind == "thru_hole" and d:
                g.holes += 1
                if g.min_pth_drill_mm is None or d < g.min_pth_drill_mm:
                    g.min_pth_where = f"{ref} ({fp[1]})" if len(fp) > 1 else ref
                g.min_pth_drill_mm = _min(g.min_pth_drill_mm, d)
                g.min_pth_ring_mm = _min(g.min_pth_ring_mm, (min(sw, sh) - d) / 2)
            elif kind == "np_thru_hole":
                g.holes += 1
            if kind in ("smd", "thru_hole") and pat is not None:
                px, py = xy(pat)[:2]
                rx, ry = _rot(px, py, frot)
                g.min_copper_edge_mm = _min(g.min_copper_edge_mm, edge_gap(fx + rx, fy + ry, max(sw, sh) / 2))
    return g


def board_rule_minimums(pro_path: str | Path) -> dict[str, float]:
    """Smallest clearance / track / via rules the project allows (board rules and net classes)."""
    try:
        data = json.loads(Path(pro_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    rules = ((data.get("board") or {}).get("design_settings") or {}).get("rules") or {}
    classes = (data.get("net_settings") or {}).get("classes") or []
    out: dict[str, float] = {}

    def lo(key: str, *vals: Any) -> None:
        nums = [float(v) for v in vals if isinstance(v, (int, float))]
        if nums:
            out[key] = min(nums)

    lo("clearance_mm", *[c.get("clearance") for c in classes])
    lo("rule_min_clearance_mm", rules.get("min_clearance"))
    lo("rule_min_track_mm", rules.get("min_track_width"))
    return out


# ---------------------------------------------------------------------------------------
# Fab capability
# ---------------------------------------------------------------------------------------


def load_fab_profile(name: str) -> dict:
    from openhac.compiler.rule_check import _load_fab_profile_data

    data = dict(_load_fab_profile_data(name))
    data.setdefault("name", Path(name).stem if name.endswith(".json") else name)
    return data


def bundled_fab_profiles() -> list[str]:
    from importlib.resources import files

    return sorted(p.name[:-5] for p in files("openhac.fab_profiles").iterdir() if p.name.endswith(".json"))


@dataclass
class Check:
    status: str  # "ok" | "fail" | "n/a"
    issues: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"status": self.status, "issues": list(self.issues)}


_TOL = 1e-4


def check_fab_capability(geo: BoardGeometry, rules: dict[str, float], profile: dict, *,
                         unconnected: int | None = None) -> Check:
    n_layers = len(geo.copper_layers)
    supported = profile.get("layers")
    if supported and n_layers not in supported:
        return Check("n/a", [f"{n_layers}-layer board; profile builds {sorted(supported)} layers"])
    issues = []

    def need(label: str, measured: float | None, key: str, where: str = "") -> None:
        lim = profile.get(key)
        if measured is not None and lim is not None and measured + _TOL < float(lim):
            issues.append(f"{label} {measured:.3f} mm < {float(lim):.3f} mm" + (f" in {where}" if where else ""))

    need("track width", geo.min_track_mm, "min_trace_width_mm")
    # The router keeps net-class clearance; KiCad's board-wide minimum is only a DRC floor.
    need("clearance", rules.get("clearance_mm", rules.get("rule_min_clearance_mm")), "min_trace_clearance_mm")
    need("via drill", geo.min_via_drill_mm, "min_via_drill_mm")
    need("via annular ring", geo.min_via_ring_mm, "min_annular_ring_mm")
    need("plated hole", geo.min_pth_drill_mm, "min_hole_mm", geo.min_pth_where)
    need("plated-hole annular ring", geo.min_pth_ring_mm, "min_annular_ring_mm")
    need("copper to board edge", geo.min_copper_edge_mm, "min_edge_clearance_mm")
    if geo.outline is None:
        issues.append("no board outline on Edge.Cuts")
    if unconnected:
        issues.append(f"{unconnected} connections unrouted")
    return Check("fail" if issues else "ok", issues)


# ---------------------------------------------------------------------------------------
# Fab files
# ---------------------------------------------------------------------------------------

FAB_GERBER_LAYERS = ("F.Mask", "B.Mask", "F.Silkscreen", "B.Silkscreen", "F.Paste", "B.Paste", "Edge.Cuts")


def gerber_layer_list(geo: BoardGeometry) -> list[str]:
    """Layers a fab needs: every copper layer, mask, silkscreen, paste and the outline."""
    return [*geo.copper_layers, *FAB_GERBER_LAYERS]


def _gerber_for(files: list[Path], layer: str) -> Path | None:
    tag = layer.replace(".", "_")
    return next((f for f in files if f.stem.endswith(f"-{tag}")), None)


def check_fab_files(out_dir: str | Path, geo: BoardGeometry) -> Check:
    out = Path(out_dir)
    files = [f for f in out.iterdir() if f.is_file()]
    issues = []
    for layer in [*geo.copper_layers, "F.Mask", "B.Mask", "F.Silkscreen", "B.Silkscreen", "Edge.Cuts"]:
        f = _gerber_for(files, layer)
        if f is None:
            issues.append(f"missing Gerber for {layer}")
            continue
        text = f.read_text(errors="replace")
        if "%FS" not in text or "M02*" not in text:
            issues.append(f"{f.name} is not a complete Gerber (no format spec or end-of-file)")
    if geo.holes and not any(f.suffix.lower() in (".drl", ".xln", ".exc") for f in files):
        issues.append(f"{geo.holes} holes but no Excellon drill file")
    job = next((f for f in files if f.suffix == ".gbrjob"), None)
    if job is None:
        issues.append("no Gerber job file (.gbrjob)")
    else:
        try:
            n = int(json.loads(job.read_text())["GeneralSpecs"]["LayerNumber"])
            if n != len(geo.copper_layers):
                issues.append(f"Gerber job says {n} copper layers, board has {len(geo.copper_layers)}")
        except (KeyError, ValueError, TypeError):
            issues.append("Gerber job file has no layer count")
    return Check("fail" if issues else "ok", issues)


# ---------------------------------------------------------------------------------------
# Assembly files
# ---------------------------------------------------------------------------------------


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _split_designators(s: str) -> list[str]:
    return [d for d in re.split(r"[,\s]+", s or "") if d]


def check_assembly(pcb_path: str | Path, out_dir: str | Path, assembler: str, geo: BoardGeometry,
                   *, bom_csv: str | Path | None = None, pos_dir: str | Path | None = None) -> Check:
    """Write the assembler's BOM/CPL (non-strict, so gaps are reported, not raised) and audit them."""
    from openhac.compiler.assembly_export import export_assembly_pack, load_assembler_profile

    pcb = Path(pcb_path)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    for side in ("front", "back"):  # the packs read KiCad pos files from their output folder
        src = Path(pos_dir or pcb.parent) / f"{pcb.stem}-pos_{side}.csv"
        if src.is_file() and not (out / src.name).is_file():
            (out / src.name).write_bytes(src.read_bytes())
    profile = load_assembler_profile(assembler)
    bom_src = Path(bom_csv) if bom_csv else pcb.with_suffix(".csv")
    try:
        written = export_assembly_pack(pcb, out, assembler=assembler, strict=False,
                                       bom_csv=bom_src if bom_src.is_file() else None)
    except Exception as e:  # noqa: BLE001 - reported as a finding, not a crash
        return Check("fail", [f"export failed: {e}"])
    issues = []
    fitted = set()
    if bom_src.is_file():
        for r in _read_csv(bom_src):
            if str(r.get("DNP", "")).strip().lower() not in ("yes", "true", "1"):
                fitted.add(r.get("Reference", ""))
    fitted.discard("")
    bom = written.get("bom")
    if bom is None or not bom.is_file():
        issues.append("no BOM written")
    else:
        rows = _read_csv(bom)
        des_col = next((c for c in (rows[0].keys() if rows else []) if c.lower().startswith("designator")), None)
        listed: list[str] = []
        for r in rows:
            listed += _split_designators(r.get(des_col or "", ""))
        dup = sorted({d for d in listed if listed.count(d) > 1})
        if dup:
            issues.append(f"BOM lists {', '.join(dup)} more than once")
        missing = sorted(fitted - set(listed))
        if missing:
            issues.append(f"BOM misses fitted parts: {', '.join(missing)}")
        required = [c for c in (profile.get("bom") or {}).get("required", [])]
        if profile.get("required_part_id") == "lcsc":
            required = [c for c in (rows[0].keys() if rows else []) if "lcsc" in c.lower()] or ["LCSC Part #"]
        for col in required:
            lacking = [r for r in rows if not str(r.get(col, "")).strip()]
            if lacking:
                n = sum(len(_split_designators(r.get(des_col or "", ""))) for r in lacking)
                issues.append(f"{n} parts have no {col} (the assembler cannot source them)")
    cpl = written.get("cpl")
    smd = {r for r, f in geo.footprints.items() if f["smd"] and not f["virtual"]} & (fitted or set(geo.footprints))
    if smd and (cpl is None or not cpl.is_file()):
        issues.append("no placement (CPL) file written")
    elif cpl is not None:
        rows = _read_csv(cpl)
        cols = list(rows[0].keys()) if rows else []
        des_col = next((c for c in cols if c.lower().startswith("designator") or c.lower() == "ref"), cols[0] if cols else "")
        x_col = next((c for c in cols if "x" in c.lower().split()), None)
        y_col = next((c for c in cols if "y" in c.lower().split()), None)
        rot_col = next((c for c in cols if c.lower().startswith("rot")), None)
        layer_col = next((c for c in cols if c.lower() == "layer"), None)
        placed = {r.get(des_col, "") for r in rows}
        miss = sorted(smd - placed)
        if miss:
            issues.append(f"placement file misses SMD parts: {', '.join(miss)}")
        allowed_layers = {v.lower() for v in ((profile.get("cpl") or {}).get("layers") or {}).values()} \
            or {"top", "bottom", "t", "b"}
        out_of_board, bad = [], []
        for r in rows:
            try:
                x, y = float(r.get(x_col or "", "nan")), float(r.get(y_col or "", "nan"))
                rot = float(str(r.get(rot_col or "", "0")).rstrip("°"))
            except ValueError:
                bad.append(r.get(des_col, "?"))
                continue
            if not (0.0 <= rot < 360.0) or (layer_col and str(r.get(layer_col, "")).lower() not in allowed_layers):
                bad.append(r.get(des_col, "?"))
            if geo.outline is not None:
                x0, y0, x1, y1 = geo.outline
                # KiCad position files use Y up: board y maps to -y.
                if not (x0 - 0.01 <= x <= x1 + 0.01 and y0 - 0.01 <= -y <= y1 + 0.01):
                    out_of_board.append(r.get(des_col, "?"))
        if out_of_board:
            issues.append(f"placement outside the board outline: {', '.join(out_of_board)}")
        if bad:
            issues.append(f"bad layer or rotation in placement file: {', '.join(bad)}")
    return Check("fail" if issues else "ok", issues)


# ---------------------------------------------------------------------------------------
# One call for everything
# ---------------------------------------------------------------------------------------


def bundled_assembler_profiles() -> list[str]:
    from openhac.compiler.assembly_export import bundled_assembler_profiles as _b

    return list(_b())


def verify_board_outputs(pcb_path: str | Path, out_dir: str | Path, *, fab_profiles: list[str] | None = None,
                         assemblers: list[str] | None = None, unconnected: int | None = None) -> dict:
    """Export fab files once, then check them and the board against every fab / assembler."""
    from openhac.compiler.export_fab import export_fabrication_bundle

    pcb = Path(pcb_path)
    out = Path(out_dir)
    geo = board_geometry(pcb)
    rules = board_rule_minimums(pcb.with_suffix(".kicad_pro"))
    report: dict[str, Any] = {
        "geometry": {k: v for k, v in geo.__dict__.items() if k != "footprints"},
        "rules": rules, "fab": {}, "assembly": {},
    }
    try:
        export_fabrication_bundle(pcb, out, include_pos=True, gerber_layers=gerber_layer_list(geo))
        report["files"] = check_fab_files(out, geo).as_dict()
    except Exception as e:  # noqa: BLE001
        report["files"] = Check("fail", [f"export failed: {e}"]).as_dict()
    for name in fab_profiles or bundled_fab_profiles():
        report["fab"][name] = check_fab_capability(geo, rules, load_fab_profile(name), unconnected=unconnected).as_dict()
    for name in assemblers or bundled_assembler_profiles():
        report["assembly"][name] = check_assembly(pcb, out / f"assembly-{name}", name, geo, pos_dir=out).as_dict()
    return report
