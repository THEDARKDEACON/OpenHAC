"""Board metrics from a ``.kicad_pcb`` file and ``kicad-cli`` reports (no pcbnew needed)."""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from openhac.util.sexpr import child, children, parse, xy


def pcb_file_metrics(pcb_path: str | Path) -> dict:
    root = parse(Path(pcb_path).read_text(encoding="utf-8", errors="replace"))
    segs = list(children(root, "segment"))
    length = 0.0
    for s in segs:
        (x0, y0), (x1, y1) = xy(child(s, "start"))[:2], xy(child(s, "end"))[:2]
        length += math.hypot(x1 - x0, y1 - y0)
    edge_pts: list[tuple[float, float]] = []
    for kind in ("gr_line", "gr_rect", "gr_arc", "gr_poly", "gr_circle"):
        for g in children(root, kind):
            layer = child(g, "layer")
            if layer and layer[1] == "Edge.Cuts":
                for k in ("start", "end", "mid", "center"):
                    if child(g, k) is not None:
                        edge_pts.append(xy(child(g, k))[:2])
                pts = child(g, "pts")
                if pts is not None:
                    edge_pts += [xy(p)[:2] for p in children(pts, "xy")]
    area = 0.0
    w = h = 0.0
    if edge_pts:
        xs, ys = [p[0] for p in edge_pts], [p[1] for p in edge_pts]
        w, h = max(xs) - min(xs), max(ys) - min(ys)
        area = w * h
    return {
        "footprints": sum(1 for _ in children(root, "footprint")),
        "track_segments": len(segs),
        "track_length_mm": round(length, 1),
        "vias": sum(1 for _ in children(root, "via")),
        "zones": sum(1 for _ in children(root, "zone")),
        "board_w_mm": round(w, 2),
        "board_h_mm": round(h, 2),
        "board_area_mm2": round(area, 1),
    }


def _kicad_cli() -> str | None:
    return shutil.which("kicad-cli")


def pcb_drc_metrics(pcb_path: str | Path) -> dict:
    """KiCad DRC: error/warning counts, unconnected items, and the most common violation types."""
    cli = _kicad_cli()
    if not cli:
        return {"drc_ran": False}
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "drc.json"
        subprocess.run([cli, "pcb", "drc", "--format", "json", "-o", str(rep), str(pcb_path)],
                       capture_output=True, text=True, timeout=600)
        if not rep.is_file():
            return {"drc_ran": False}
        data = json.loads(rep.read_text())
    viol = data.get("violations", [])
    sev = Counter(v.get("severity", "error") for v in viol)
    types = Counter(v.get("type", "?") for v in viol)
    return {
        "drc_ran": True,
        "drc_errors": sev.get("error", 0),
        "drc_warnings": sev.get("warning", 0),
        "unconnected": len(data.get("unconnected_items", [])),
        "drc_top_types": dict(types.most_common(5)),
        "drc_error_types": dict(Counter(v.get("type", "?") for v in viol if v.get("severity", "error") == "error")),
    }


def sch_erc_metrics(sch_path: str | Path) -> dict:
    cli = _kicad_cli()
    if not cli:
        return {"erc_ran": False}
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "erc.json"
        subprocess.run([cli, "sch", "erc", "--format", "json", "-o", str(rep), str(sch_path)],
                       capture_output=True, text=True, timeout=600)
        if not rep.is_file():
            return {"erc_ran": False}
        data = json.loads(rep.read_text())
    viol = [v for s in data.get("sheets", []) for v in s.get("violations", [])]
    sev = Counter(v.get("severity", "error") for v in viol)
    return {"erc_ran": True, "erc_errors": sev.get("error", 0), "erc_warnings": sev.get("warning", 0)}
