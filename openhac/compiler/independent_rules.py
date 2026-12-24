"""Re-check the delivered copper against rules derived again from the design and the fab (L4-VER-002).

KiCad's DRC in the compile reads the project's own rule files, which the layout step wrote. When
those rules are wrong, DRC agrees with the wrong copper: a rules file that lost its net classes
passed a 3 A rail drawn at 0.15 mm, a current or voltage the rules were not written for passed
whatever copper was there, and loosened clearances passed copper under the fab's minimum. These
three checks were in the code (``check_routed_ampacity``, ``verify_domain_clearances``) and never
called.

Here the rules are built again, apart from the layout code, from three sources only:

* the fab's published minimums (``Board.fab_profile``, else the most permissive bundled profile
  that builds the board's layer count: the board must be makeable somewhere);
* each net's declared or derived current: track width from IPC-2221 (external formula, 10 C rise,
  the layer's copper thickness from the board's stackup), the criterion the net classes use;
* each net's working voltage: spacing from IPC-2221B Table 6-1 (B2 on outer layers, B1 inside),
  with reinforced IEC 60664-1 creepage on outer layers from 60 V (``spacing_mm_for_voltage``).

KiCad's DRC engine then runs once on a copy of the board with only these rules (a project file
whose one net class asks for the fab minimum, and a rules file with the rules above). Only copper
violations count: clearance, track width, annular ring, hole size and clearance, copper to edge.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

logger = logging.getLogger("openhac.independent_rules")

RULE = "L4-VER-002"
TEMP_RISE_C = 10.0
COPPER_TYPES = ("clearance", "track_width", "annular_width", "hole_clearance", "copper_edge_clearance",
                "drill_out_of_range", "hole_size", "via_diameter")


def fab_minimums(board: Any, n_layers: int) -> dict[str, Any]:
    """The fab profile the board is judged against and its minimums."""
    from openhac.compiler.fab_verify import bundled_fab_profiles, load_fab_profile

    name = getattr(board, "fab_profile", None)
    if name:
        prof = load_fab_profile(str(name))
        why = f"declared fab profile {prof.get('name', name)}"
    else:
        cands = []
        for p in bundled_fab_profiles():
            d = load_fab_profile(p)
            if n_layers in (d.get("layers") or [n_layers]):
                cands.append(d)
        if not cands:
            raise ValueError(f"no bundled fab profile builds {n_layers} layers")
        # Most permissive: the board has to be makeable by at least one of them.
        prof = min(cands, key=lambda d: (d.get("min_trace_clearance_mm", 1), d.get("min_trace_width_mm", 1)))
        why = f"no fab profile declared; the most permissive bundled profile for {n_layers} layers ({prof['name']})"
    return {
        "profile": prof.get("name"), "why": why,
        "clearance_mm": float(prof.get("min_trace_clearance_mm", 0.127)),
        "track_mm": float(prof.get("min_trace_width_mm", 0.127)),
        "hole_mm": float(prof.get("min_hole_mm", prof.get("min_via_drill_mm", 0.3))),
        "annular_mm": float(prof.get("min_annular_ring_mm", 0.1)),
        "edge_mm": float(prof.get("min_edge_clearance_mm", 0.2)),
    }


def _q(name: str) -> str:
    return str(name).replace("\\", "\\\\").replace("'", "\\'")


def build_rules(board: Any, *, layers: list[str], cu_mm: dict[str, float], fab: dict[str, Any]) -> tuple[str, dict]:
    """The independent ``.kicad_dru`` text, and a summary of what each rule asks."""
    from openhac.compiler.hv_checks import net_working_voltages
    from openhac.compiler.pcb_physics import collect_net_currents_a
    from openhac.core.physics import ipc2221_width_mm
    from openhac.core.safety_tables import clearance_mm_ipc2221, spacing_mm_for_voltage

    lines = ["(version 1)", f"# {RULE}: rules derived again from the design and the fab, not from the layout",
             f'(rule "fab_minimum" (constraint clearance (min {fab["clearance_mm"]}mm))'
             f' (constraint track_width (min {fab["track_mm"]}mm))'
             f' (constraint hole_size (min {fab["hole_mm"]}mm))'
             f' (constraint annular_width (min {fab["annular_mm"]}mm))'
             f' (constraint edge_clearance (min {fab["edge_mm"]}mm)))']
    summary: dict[str, Any] = {"fab": fab, "width": {}, "spacing": {}}
    for net, amps in sorted(collect_net_currents_a(board).items()):
        for lay in layers:
            oz = (cu_mm.get(lay) or 0.035) / 0.035
            need = round(ipc2221_width_mm(float(amps), temp_rise_c=TEMP_RISE_C, thickness_oz=oz, min_width_mm=0.0), 4)
            if need <= fab["track_mm"]:
                continue
            summary["width"].setdefault(net, {})[lay] = {"amps": amps, "min_mm": need}
            lines.append(f'(rule "width_{_q(net)}_{lay}" (layer "{lay}") (condition "A.NetName == \'{_q(net)}\'")'
                         f" (constraint track_width (min {need}mm)))")
    spacing = []
    for net, volts in net_working_voltages(board).items():
        outer, inner = spacing_mm_for_voltage(volts), clearance_mm_ipc2221(volts, location="internal")
        spacing.append((outer, inner, net, volts))
    for outer, inner, net, volts in sorted(spacing):  # KiCad applies the last matching rule: largest last
        for where, need in (("outer", outer), ("inner", inner)):
            if need <= fab["clearance_mm"] or (where == "inner" and len(layers) <= 2):
                continue
            summary["spacing"].setdefault(net, {})[where] = {"volts": volts, "min_mm": need}
            lines.append(f'(rule "spacing_{_q(net)}_{where}" (layer {where})'
                         f' (condition "A.NetName == \'{_q(net)}\' && B.NetName != \'{_q(net)}\'")'
                         f" (constraint clearance (min {need}mm)))")
    return "\n".join(lines) + "\n", summary


def _layers_and_copper(pcb_text: str) -> tuple[list[str], dict[str, float]]:
    from openhac.compiler.power_mesh import KICAD_DEFAULT_CU_MM, stackup_copper_mm
    from openhac.util.sexpr import child, parse

    root = parse(pcb_text)
    layers = []
    lay_node = child(root, "layers")
    for entry in (lay_node or [])[1:]:
        if isinstance(entry, list) and len(entry) >= 3 and str(entry[1]).endswith(".Cu"):
            layers.append(str(entry[1]))
    declared = stackup_copper_mm(pcb_text)
    return layers, {lay: declared.get(lay, KICAD_DEFAULT_CU_MM) for lay in layers}


def check_independent_rules(pcb_path: str | Path, board: Any, report_path: str | Path | None = None) -> dict:
    """Run KiCad's DRC on a copy of *pcb_path* under the independent rules. Returns
    ``{"checked", "violations": [{type, description, items}], "rules": summary}``."""
    kicad = shutil.which("kicad-cli")
    if not kicad:
        return {"checked": False, "why": "kicad-cli not found"}
    pcb = Path(pcb_path)
    text = pcb.read_text(encoding="utf-8", errors="replace")
    layers, cu = _layers_and_copper(text)
    fab = fab_minimums(board, len(layers))
    dru, summary = build_rules(board, layers=layers, cu_mm=cu, fab=fab)
    with tempfile.TemporaryDirectory(prefix="openhac_indep_") as tmp:
        work = Path(tmp)
        copy = work / pcb.name
        shutil.copy2(pcb, copy)
        pro = {"board": {"design_settings": {"rules": {
            "min_clearance": fab["clearance_mm"], "min_track_width": fab["track_mm"],
            "min_through_hole_diameter": fab["hole_mm"], "min_via_annular_width": fab["annular_mm"],
            "min_copper_edge_clearance": fab["edge_mm"], "min_hole_clearance": 0.0, "min_hole_to_hole": 0.0,
            "min_via_diameter": 0.0, "min_microvia_diameter": 0.0, "min_microvia_drill": 0.0}}},
            "net_settings": {"classes": [{"name": "Default", "clearance": fab["clearance_mm"],
                                          "track_width": fab["track_mm"], "via_diameter": 0.0, "via_drill": 0.0,
                                          "diff_pair_gap": fab["clearance_mm"], "diff_pair_width": fab["track_mm"],
                                          "priority": 2147483647}],
                             "netclass_assignments": {}, "netclass_patterns": []}}
        copy.with_suffix(".kicad_pro").write_text(json.dumps(pro, indent=2), encoding="utf-8")
        copy.with_suffix(".kicad_dru").write_text(dru, encoding="utf-8")
        out = work / "drc.json"
        r = subprocess.run([kicad, "pcb", "drc", "--format", "json", "--severity-error", "-o", str(out), str(copy)],
                           capture_output=True, text=True)
        if not out.is_file():
            return {"checked": False, "why": f"kicad-cli pcb drc failed: {(r.stderr or r.stdout)[-400:]}",
                    "rules": summary}
        data = json.loads(out.read_text(encoding="utf-8"))
    viol = []
    for v in data.get("violations", []) or []:
        if v.get("type") in COPPER_TYPES:
            viol.append({"type": v.get("type"), "description": v.get("description", ""),
                         "items": [i.get("description", "") for i in v.get("items", []) or []]})
    rep = {"schema": "openhac.independent_drc.v1", "rule": RULE, "checked": True, "violations": viol,
           "by_type": {t: sum(1 for v in viol if v["type"] == t) for t in sorted({v["type"] for v in viol})},
           "rules": summary, "dru": dru}
    if report_path:
        Path(report_path).write_text(json.dumps(rep, indent=2) + "\n", encoding="utf-8")
    return rep


def describe(rep: dict, limit: int = 12) -> str:
    lines = [f"{RULE}: the delivered copper breaks rules derived from the design and the fab "
             f"({rep['rules']['fab']['why']}):"]
    for v in rep["violations"][:limit]:
        lines.append(f"  • {v['type']}: {v['description']} [{'; '.join(v['items'][:2])}]")
    if len(rep["violations"]) > limit:
        lines.append(f"  … {len(rep['violations']) - limit} more")
    return "\n".join(lines)


__all__ = ["RULE", "build_rules", "check_independent_rules", "describe", "fab_minimums"]
