"""
pcb_postprocess.py

Best-effort pcbnew post-processing after footprint placement.

These helpers intentionally have a very small surface area so they can be unit-tested
with a stub pcbnew module in CI (where KiCad may not be installed).
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any

from openhac.compiler.pcb_placement import resolve_pretty_directory

logger = logging.getLogger("openhac.pcb_postprocess")


def _layer_id(pcb, pcbnew_mod, layer_name: str) -> int | None:
    """Return KiCad internal layer ID for a name like 'F.Cu'."""
    try:
        return int(pcb.GetLayerID(str(layer_name)))
    except Exception as e:
        logger.debug("GetLayerID(%s) failed: %s", layer_name, e)
    try:
        return int(pcbnew_mod.LayerName(str(layer_name)))
    except Exception as e:
        logger.debug("LayerName(%s) failed: %s", layer_name, e)
        return None


def _to_vec(pcbnew_mod, x_mm: float, y_mm: float):
    x = int(pcbnew_mod.FromMM(float(x_mm)))
    y = int(pcbnew_mod.FromMM(float(y_mm)))
    try:
        return pcbnew_mod.VECTOR2I(x, y)
    except AttributeError:
        return pcbnew_mod.wxPoint(x, y)


def _netinfo_for_name(pcb, net_name: str):
    """Return a pcbnew NETINFO_ITEM for *net_name*, or None."""
    try:
        nets = pcb.GetNetsByName()
    except Exception:
        return None
    try:
        return nets[str(net_name)]
    except Exception:
        # Best-effort: create the net on the PCB so zones can attach even
        # before a full netlist import has populated nets.
        try:
            cls = getattr(type(pcb), "NETINFO_ITEM", None) or getattr(__import__("pcbnew"), "NETINFO_ITEM", None)
        except Exception:
            cls = None
        try:
            if cls is None:
                import pcbnew as _pcbnew  # type: ignore

                cls = getattr(_pcbnew, "NETINFO_ITEM", None)
        except Exception:
            cls = None
        if cls is None:
            return None
        try:
            ni = cls(pcb, str(net_name))
        except Exception:
            try:
                ni = cls(str(net_name))
            except Exception:
                return None
        try:
            pcb.Add(ni)
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)
        try:
            nets = pcb.GetNetsByName()
            return nets[str(net_name)]
        except Exception:
            return ni


def sync_duplicate_pad_nets(pcb, pcbnew_mod) -> int:
    """Assign every pad that shares a pad number the same net (ABC-005 RF thermals).

    Stock RF module footprints often have many PTH pads with the same number
    (thermal vias). Netlist import only nets one of them, leaving siblings as
    ``<no net>`` which then short against the netted pad / copper pour.
    """
    fixed = 0
    try:
        fps = list(pcb.GetFootprints())
    except Exception:
        return 0
    for fp in fps:
        by_num: dict[str, list] = {}
        try:
            pads = list(fp.Pads())
        except Exception:
            continue
        for pad in pads:
            try:
                num = str(pad.GetNumber())
            except Exception:
                continue
            by_num.setdefault(num, []).append(pad)
        for num, group in by_num.items():
            if len(group) < 2:
                continue
            net_code = 0
            net_obj = None
            for pad in group:
                try:
                    nc = int(pad.GetNetCode())
                except Exception:
                    nc = 0
                if nc:
                    net_code = nc
                    try:
                        net_obj = pad.GetNet()
                    except Exception:
                        net_obj = None
                    break
            if not net_code:
                continue
            for pad in group:
                try:
                    if int(pad.GetNetCode()) == net_code:
                        continue
                except Exception:
                    pass
                try:
                    if net_obj is not None and hasattr(pad, "SetNet"):
                        pad.SetNet(net_obj)
                    else:
                        pad.SetNetCode(net_code)
                    fixed += 1
                except Exception:
                    continue
    if fixed:
        logger.info("ABC-005: synced net on %s duplicate-number pad(s) (thermal via handoff).", fixed)
    return fixed


def thermal_spoke_mm(zone, pcbnew_mod, floor_mm: float = 0.3) -> float:
    """Thermal spoke width that survives the zone fill: at least the zone's minimum width."""
    try:
        min_mm = float(pcbnew_mod.ToMM(int(zone.GetMinThickness())))
    except Exception:  # noqa: BLE001
        min_mm = 0.25
    return round(max(floor_mm, min_mm * 1.2), 3)


_STARVED_PAD = re.compile(r"[Pp]ad\s+(\S+)\s+\[[^\]]*\]\s+of\s+(\S+)")


def starved_thermal_pads(drc: dict) -> list[tuple[str, str]]:
    """``(ref, pad)`` of every pad KiCad reports with too few thermal spokes."""
    out: list[tuple[str, str]] = []
    for v in drc.get("violations") or []:
        if v.get("type") != "starved_thermal":
            continue
        for item in v.get("items") or []:
            m = _STARVED_PAD.search(str(item.get("description") or ""))
            if m and (m.group(2), m.group(1)) not in out:
                out.append((m.group(2), m.group(1)))
    return out


def remove_dead_end_tracks(pcb: Any, pcbnew: Any) -> int:
    """Delete track pieces that lead nowhere, and vias left with nothing on them once those go.

    A router that gives up on one path can leave the start of it behind. The stub joins nothing, so
    taking it away cannot open a connection; it repeats because a stub may be several pieces long.
    Locked copper is the designer's and stays. Returns the number of items deleted."""
    removed = 0
    ends: set[tuple[int, int]] = set()
    while True:
        pcb.BuildConnectivity()
        conn = pcb.GetConnectivity()
        dead = []
        for t in pcb.GetTracks():
            if t.IsLocked():
                continue
            if t.Type() == pcbnew.PCB_VIA_T and (t.GetPosition().x, t.GetPosition().y) not in ends:
                continue  # a lone via may be deliberate (stitching, heat); only ones a stub led to
            if conn.TestTrackEndpointDangling(t, False):
                dead.append(t)
        if not dead:
            return removed
        for t in dead:
            ends |= {(t.GetStart().x, t.GetStart().y), (t.GetEnd().x, t.GetEnd().y)}
            pcb.Delete(t)
        removed += len(dead)


def clean_dead_ends(pcb_path: Any) -> int:
    """:func:`remove_dead_end_tracks` on a board file, refilling the pours if anything went."""
    import pcbnew

    pcb = pcbnew.LoadBoard(str(pcb_path))
    n = remove_dead_end_tracks(pcb, pcbnew)
    if n:
        pcbnew.SaveBoard(str(pcb_path), pcb)
        from openhac.compiler.fab_design_settings import fill_copper_zones_file

        fill_copper_zones_file(str(pcb_path))
        logger.info("Removed %d dead-end track piece(s) the router left behind", n)
    return n


def relieve_starved_thermals(pcb_path) -> list[tuple[str, str]]:
    """Give pads whose thermal relief is starved a solid zone connection, then refill.

    Spokes that survive the fill (see :func:`thermal_spoke_mm`) leave a few crowded pads with
    one spoke where KiCad requires two. A designer fixes exactly those pads, not the whole
    pour: thermal relief stays the default (it keeps small parts from tombstoning in reflow),
    and only the pads KiCad's DRC names get a solid connection. Returns the pads changed.
    """
    import json
    import subprocess
    import tempfile
    from pathlib import Path

    from openhac.compiler.board_metrics import _kicad_cli

    cli = _kicad_cli()
    if not cli:
        return []
    with tempfile.TemporaryDirectory() as td:
        rep = Path(td) / "drc.json"
        subprocess.run([cli, "pcb", "drc", "--format", "json", "-o", str(rep), str(pcb_path)],
                       capture_output=True, text=True, timeout=600)
        if not rep.is_file():
            return []
        pads = starved_thermal_pads(json.loads(rep.read_text()))
    if not pads:
        return []
    import pcbnew

    board = pcbnew.LoadBoard(str(pcb_path))
    want = set(pads)
    changed: list[tuple[str, str]] = []
    for fp in board.GetFootprints():
        for pad in fp.Pads():
            key = (str(fp.GetReference()), str(pad.GetNumber()))
            if key in want and key not in changed:
                pad.SetLocalZoneConnection(pcbnew.ZONE_CONNECTION_FULL)
                changed.append(key)
    if changed:
        pcbnew.SaveBoard(str(pcb_path), board)
        from openhac.compiler.fab_design_settings import fill_copper_zones_file

        fill_copper_zones_file(str(pcb_path))
        logger.info("Thermal relief starved on %d pad(s); solid zone connection there: %s",
                    len(changed), ", ".join(f"{r}.{n}" for r, n in changed))
    return changed


def is_inner_copper(layer: str) -> bool:
    return str(layer or "F.Cu").strip() not in ("F.Cu", "B.Cu")


def apply_copper_pour_intents(pcb, board, pcbnew_mod, *, layers: str = "all") -> int:
    """Emit pcbnew copper zones for any declared copper pour intents (PCB-009 stretch).

    *layers*: ``"all"``, ``"inner"`` (planes on inner layers) or ``"outer"`` (F.Cu / B.Cu).
    Outer pours wait until after autoroute (ABC-002: FreeRouting skips nets that already have
    a zone, and an outer pour does not always reach every pad). An inner plane is the
    connection itself: it must exist before routing so the router reaches it with vias
    instead of routing the whole net as traces (ADR 0001).

    Returns number of zones added.
    """
    intents = [
        r for r in list(getattr(board, "_copper_pour_intents", None) or [])
        if layers == "all" or (is_inner_copper(str(r.get("layer") or "F.Cu")) == (layers == "inner"))
    ]
    if not intents:
        return 0

    added = 0
    w_mm, h_mm = getattr(board, "size_mm", (0, 0))
    if not w_mm or not h_mm:
        return 0

    zone_cls = getattr(pcbnew_mod, "ZONE", None) or getattr(pcbnew_mod, "ZONE_CONTAINER", None)
    if zone_cls is None:
        logger.warning("pcbnew has no ZONE class; skipping copper pour emission.")
        return 0

    for rec in intents:
        net_name = str(rec.get("net") or "").strip()
        layer = str(rec.get("layer") or "F.Cu").strip() or "F.Cu"
        if not net_name:
            continue

        ni = _netinfo_for_name(pcb, net_name)
        if ni is None:
            logger.warning("Copper pour intent net %r not present on PCB; skipping zone.", net_name)
            continue
        lid = _layer_id(pcb, pcbnew_mod, layer)
        if lid is None:
            logger.warning("Copper pour intent layer %r not recognized; skipping zone.", layer)
            continue

        z = zone_cls(pcb)
        try:
            z.SetNet(ni)
        except Exception:
            try:
                z.SetNetCode(int(ni.GetNetCode()))
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)
        try:
            z.SetLayer(lid)
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)

        # Simple "board outline" rectangle zone. This does not do keepouts or stitching.
        # KiCad 9 expects a SHAPE_LINE_CHAIN for AddPolygon().
        pts = [
            _to_vec(pcbnew_mod, 0.5, 0.5),
            _to_vec(pcbnew_mod, float(w_mm) - 0.5, 0.5),
            _to_vec(pcbnew_mod, float(w_mm) - 0.5, float(h_mm) - 0.5),
            _to_vec(pcbnew_mod, 0.5, float(h_mm) - 0.5),
        ]
        try:
            chain = pcbnew_mod.SHAPE_LINE_CHAIN()
            for p in pts:
                chain.Append(p)
            chain.SetClosed(True)
            z.AddPolygon(chain)
        except Exception:
            logger.warning("Failed to define zone polygon for net %r on %s.", net_name, layer)
            continue

        try:
            # ABC-003: thermal relief spokes for pad-to-zone connections (default).
            # Solid pour when OPENHAC_POUR_PAD_CONNECTION=solid — helps FAB-021
            # GetUnconnectedCount see plane nets as connected after fill.
            pad_mode = (os.environ.get("OPENHAC_POUR_PAD_CONNECTION") or "thermal").strip().lower()
            if hasattr(z, "SetPadConnection"):
                if pad_mode in ("solid", "full", "none"):
                    pad_conn = getattr(pcbnew_mod, "ZONE_CONNECTION_FULL", None)
                    if pad_conn is None:
                        pad_conn = getattr(pcbnew_mod, "PAD_ZONE_CONN_FULL", None)
                else:
                    pad_conn = getattr(pcbnew_mod, "ZONE_CONNECTION_THERMAL", None)
                    if pad_conn is None:
                        pad_conn = getattr(pcbnew_mod, "PAD_ZONE_CONN_THERMAL", None)
                if pad_conn is not None:
                    z.SetPadConnection(pad_conn)
            if pad_mode not in ("solid", "full", "none"):
                if hasattr(z, "SetThermalReliefGap"):
                    z.SetThermalReliefGap(int(pcbnew_mod.FromMM(0.2)))
                if hasattr(z, "SetThermalReliefSpokeWidth"):
                    # Spokes thinner than the zone's minimum width are deleted by the filler,
                    # which left every thermal-relief pad (all through-hole pins on a plane)
                    # unconnected: 0.2 mm spokes under a 0.25 mm minimum.
                    z.SetThermalReliefSpokeWidth(int(pcbnew_mod.FromMM(thermal_spoke_mm(z, pcbnew_mod))))
        except Exception as e:
            logger.debug("ABC-003 thermal relief defaults skipped: %s", e)

        try:
            pcb.Add(z)
        except Exception as e:
            logger.warning("Failed to add zone object for net %r on %s: %s", net_name, layer, e)
            continue

        added += 1

    if added:
        logger.info("Added %s copper zone(s) from pour intents.", added)
        try:
            from openhac.compiler.fab_design_settings import fill_copper_zones

            fill_copper_zones(pcb, pcbnew_mod)
        except Exception as e:
            logger.debug("ABC-002 zone fill after pours: %s", e)
    return added


def apply_high_current_polygons(pcb, board, pcbnew_mod) -> int:
    """Enterprise Phase D: Post-Route Copper Reinforcement (PWR-026).

    For nets whose current exceeds ``OPENHAC_HIGH_CURRENT_ZONE_MIN_A`` (default 5 A)
    — or whose IPC-2221 required width exceeds 2 mm — create a copper zone covering
    the pad bbox on F.Cu/B.Cu. Currents come from ``collect_net_currents_a`` /
    ElectricalContext, not only ``_high_current_nets``.
    """
    from openhac.compiler.pcb_physics import collect_net_currents_a
    from openhac.core.physics import ipc2221_width_mm

    try:
        min_a = float(os.environ.get("OPENHAC_HIGH_CURRENT_ZONE_MIN_A", "5") or 5)
    except Exception:
        min_a = 5.0
    collected = collect_net_currents_a(board)
    # Merge legacy _high_current_nets
    for name, info in (getattr(board, "_high_current_nets", None) or {}).items():
        amps = float((info or {}).get("current_a") or info or 0.0) if isinstance(info, dict) else float(info or 0.0)
        if amps > 0:
            collected[str(name)] = max(collected.get(str(name), 0.0), amps)
    nets = {}
    for name, amps in collected.items():
        if amps <= 0:
            continue
        need_w = ipc2221_width_mm(amps)
        if amps > min_a or need_w > 2.0:
            nets[name] = {"current_a": amps}
    if not nets:
        return 0

    added = 0
    zone_cls = getattr(pcbnew_mod, "ZONE", None) or getattr(pcbnew_mod, "ZONE_CONTAINER", None)
    if zone_cls is None:
        return 0

    for net_name, info in nets.items():
        ni = _netinfo_for_name(pcb, net_name)
        if ni is None:
            continue
            
        # Find all pads for this net to determine the zone's bounding box
        pads = []
        for fp in pcb.GetFootprints():
            for pad in fp.Pads():
                if int(pad.GetNetCode()) == int(ni.GetNetCode()):
                    pads.append(pad)
        
        if len(pads) < 2:
            continue
            
        # Calculate bounding box of pads
        min_x = min(p.GetPosition().x for p in pads)
        max_x = max(p.GetPosition().x for p in pads)
        min_y = min(p.GetPosition().y for p in pads)
        max_y = max(p.GetPosition().y for p in pads)
        
        # Inflate by 1mm for safety
        margin = int(pcbnew_mod.FromMM(1.0))
        min_x, max_x = min_x - margin, max_x + margin
        min_y, max_y = min_y - margin, max_y + margin
        
        for layer in ["F.Cu", "B.Cu"]:
            lid = _layer_id(pcb, pcbnew_mod, layer)
            if lid is None: continue
            
            z = zone_cls(pcb)
            try:
                z.SetNet(ni)
                z.SetLayer(lid)
            except Exception:
                continue
                
            def _pt(x, y):
                try: return pcbnew_mod.VECTOR2I(int(x), int(y))
                except AttributeError: return pcbnew_mod.wxPoint(int(x), int(y))
                
            pts = [
                _pt(min_x, min_y),
                _pt(max_x, min_y),
                _pt(max_x, max_y),
                _pt(min_x, max_y),
            ]
            chain = None
            try:
                chain = pcbnew_mod.SHAPE_LINE_CHAIN()
                for p in pts: chain.Append(p)
                chain.SetClosed(True)
                z.AddPolygon(chain)
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)
            
            try:
                pcb.Add(z)
                added += 1
            except Exception:
                if chain is not None:
                    try:
                        pcb.AddArea(z, lid, ni.GetNetCode(), chain, True)
                        added += 1
                    except Exception as e:
                        logger.debug("Failed to add high-current zone for %s: %s", net_name, e)
                        continue
                else:
                    continue
                
    if added:
        logger.info("Added %d high-current copper zone(s) for nets: %s", added, list(nets.keys()))
    return added


@dataclass(frozen=True)
class MountingHoleFootprintChoice:
    lib_name: str
    fp_name: str


def _choose_mounting_hole_fp(pretty_dir: str, diameter_mm: float) -> str:
    """Choose a mounting hole footprint name from a pretty directory."""
    d = float(diameter_mm)
    # Common exact names shipped in KiCad's MountingHole.pretty.
    candidates = [
        f"MountingHole_{d:.1f}mm",
        f"MountingHole_{d:.2f}mm",
        f"MountingHole_{d:.1f}mm_M{int(round(d))}",
        "MountingHole_3.2mm_M3",
        "MountingHole_2.2mm_M2_DIN965",
        "MountingHole_2.2mm_M2_ISO14580",
        "MountingHole_2.1mm",
    ]
    try:
        files = set(os.listdir(pretty_dir))
    except Exception:
        files = set()

    for base in candidates:
        if f"{base}.kicad_mod" in files:
            return base
    # As a last resort, just return the fallback (load may still fail; caller will handle).
    return "MountingHole_3.2mm_M3"


def _pads_bbox(fp):
    """Union of the footprint's pad boxes (pcbnew BOX2I), or None."""
    box = None
    try:
        for pad in fp.Pads():
            bb = pad.GetBoundingBox()
            if box is None:
                box = bb
            else:
                box.Merge(bb)
    except Exception:
        return None
    return box


def _warn_hole_off_board(fp, edges_bb, rec) -> None:
    if edges_bb is None:
        return
    try:
        bb = _pads_bbox(fp) or fp.GetBoundingBox(False, False)
        inside = (bb.GetLeft() >= edges_bb.GetLeft() and bb.GetTop() >= edges_bb.GetTop()
                  and bb.GetRight() <= edges_bb.GetRight() and bb.GetBottom() <= edges_bb.GetBottom())
    except Exception:
        return
    if not inside:
        logger.warning("Mounting hole at (%.2f, %.2f) mm crosses the declared board edge.",
                       float(rec.get("x_mm", 0)), float(rec.get("y_mm", 0)))


def apply_mounting_hole_intents(pcb, board, pcbnew_mod) -> int:
    """Emit mounting hole footprints for declared mounting hole intents (PCB-010 stretch).

    Returns number of footprints added.
    """
    from openhac.compiler.global_place import fixed_outline_mm

    intents = list(getattr(board, "_mounting_hole_intents", None) or [])
    if not intents:
        return 0

    pretty_dir = resolve_pretty_directory("MountingHole")
    if not pretty_dir:
        logger.warning("MountingHole.pretty not found in footprint search paths; skipping mounting holes.")
        return 0

    added = 0
    # Use board outline bbox for clamping/insetting (avoid courtyard pushing outside edges).
    edges_bb = None
    try:
        edges_bb = pcb.GetBoardEdgesBoundingBox()
    except Exception:
        edges_bb = None
    try:
        margin_iu = int(pcbnew_mod.FromMM(0.25))
    except Exception:
        margin_iu = 0
    for i, rec in enumerate(intents, start=1):
        try:
            x_mm = float(rec.get("x_mm"))
            y_mm = float(rec.get("y_mm"))
            d_mm = float(rec.get("diameter_mm"))
        except Exception:
            continue

        fp_name = _choose_mounting_hole_fp(pretty_dir, d_mm)
        try:
            fp = pcbnew_mod.FootprintLoad(pretty_dir, fp_name)
        except Exception:
            fp = None
        if fp is None:
            logger.warning("Failed to load mounting hole footprint %r from %s.", fp_name, pretty_dir)
            continue

        try:
            pcb.Add(fp)
        except Exception:
            continue

        try:
            fp.SetReference(f"H{i}")
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)
        # KiCad saves footprints in UUID order and that order reaches the DSN: a random UUID per
        # hole changed FreeRouting's result between compiles of the same design.
        from openhac.compiler.pcb_placement import _set_deterministic_uuid

        _set_deterministic_uuid(fp, pcbnew_mod, f"H{i}")
        try:
            fp.SetValue(fp_name)
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)
        try:
            fp.SetPosition(_to_vec(pcbnew_mod, x_mm, y_mm))
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)

        # A declared hole is mechanical: on a declared outline it stays exactly where the
        # design put it (shield / enclosure screws line up with it). On a shrink-wrapped
        # outline, bring its pad (not its label text) inside the edge.
        if fixed_outline_mm(board) is not None:
            _warn_hole_off_board(fp, edges_bb, rec)
        elif edges_bb is not None:
            try:
                fbb = _pads_bbox(fp) or fp.GetBoundingBox(False, False)
                left = int(getattr(fbb, "GetLeft")())
                top = int(getattr(fbb, "GetTop")())
                right = int(getattr(fbb, "GetRight")())
                bottom = int(getattr(fbb, "GetBottom")())

                eleft = int(getattr(edges_bb, "GetLeft")()) + margin_iu
                etop = int(getattr(edges_bb, "GetTop")()) + margin_iu
                eright = int(getattr(edges_bb, "GetRight")()) - margin_iu
                ebottom = int(getattr(edges_bb, "GetBottom")()) - margin_iu

                dx = 0
                dy = 0
                if left < eleft:
                    dx = eleft - left
                elif right > eright:
                    dx = eright - right
                if top < etop:
                    dy = etop - top
                elif bottom > ebottom:
                    dy = ebottom - bottom
                if dx or dy:
                    try:
                        pos = fp.GetPosition()
                        fp.SetPosition(pcbnew_mod.VECTOR2I(int(pos.x) + int(dx), int(pos.y) + int(dy)))
                    except Exception:
                        try:
                            pos = fp.GetPosition()
                            fp.SetPosition(pcbnew_mod.wxPoint(int(pos.x) + int(dx), int(pos.y) + int(dy)))
                        except Exception as e:
                            logger.debug("pcb_postprocess optional path failed: %s", e)
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)
        added += 1

    if added:
        logger.info("Added %s mounting hole footprint(s) from intents.", added)
    return added


def clamp_footprints_inside_edge_cuts(pcb, pcbnew_mod, *, margin_mm: float = 0.25) -> int:
    """Clamp all footprints' bounding boxes inside the Edge.Cuts bounding box (best-effort).

    This prevents "out of bounds" placements when solver coordinates or footprint bboxes
    drift outside the board outline. Intended for handoff/dev; fabrication should still
    be reviewed in KiCad.
    """
    try:
        edges_bb = pcb.GetBoardEdgesBoundingBox()
    except Exception:
        return 0
    if edges_bb is None:
        return 0
    try:
        margin_iu = int(pcbnew_mod.FromMM(float(margin_mm)))
    except Exception:
        margin_iu = 0

    try:
        e_left = int(edges_bb.GetLeft()) + margin_iu
        e_right = int(edges_bb.GetRight()) - margin_iu
        e_top = int(edges_bb.GetTop()) + margin_iu
        e_bottom = int(edges_bb.GetBottom()) - margin_iu
    except Exception:
        return 0

    moved = 0
    try:
        fps = list(pcb.GetFootprints())
    except Exception:
        try:
            fps = list(pcb.Footprints())
        except Exception:
            return 0

    for fp in fps:
        try:
            fbb = fp.GetBoundingBox()
            left = int(fbb.GetLeft())
            right = int(fbb.GetRight())
            top = int(fbb.GetTop())
            bottom = int(fbb.GetBottom())
        except Exception:
            continue

        dx = 0
        dy = 0
        if left < e_left:
            dx = e_left - left
        elif right > e_right:
            dx = e_right - right
        if top < e_top:
            dy = e_top - top
        elif bottom > e_bottom:
            dy = e_bottom - bottom
        if not dx and not dy:
            continue
        try:
            pos = fp.GetPosition()
            new_pos = pcbnew_mod.VECTOR2I(int(pos.x + dx), int(pos.y + dy))
            fp.SetPosition(new_pos)
            moved += 1
        except Exception:
            try:
                fp.Move(pcbnew_mod.VECTOR2I(int(dx), int(dy)))
                moved += 1
            except Exception:
                continue
    if moved:
        logger.info("Clamped %s footprint(s) inside Edge.Cuts bbox.", moved)
    return moved


def spread_footprints_no_overlap(
    pcb,
    pcbnew_mod,
    *,
    max_iters: int = 200,
    step_mm: float = 0.5,
    margin_mm: float = 0.25,
) -> int:
    """Best-effort de-overlap pass using footprint bounding boxes.

    Iteratively pushes overlapping footprints apart by a small step while keeping them
    inside Edge.Cuts. This is intended for handoff/dev visualization, not final placement.
    """
    try:
        edges_bb = pcb.GetBoardEdgesBoundingBox()
    except Exception:
        return 0
    if edges_bb is None:
        return 0
    try:
        margin_iu = int(pcbnew_mod.FromMM(float(margin_mm)))
        step_iu = int(pcbnew_mod.FromMM(float(step_mm)))
    except Exception:
        return 0

    try:
        e_left = int(edges_bb.GetLeft()) + margin_iu
        e_right = int(edges_bb.GetRight()) - margin_iu
        e_top = int(edges_bb.GetTop()) + margin_iu
        e_bottom = int(edges_bb.GetBottom()) - margin_iu
    except Exception:
        return 0

    try:
        fps = list(pcb.GetFootprints())
    except Exception:
        try:
            fps = list(pcb.Footprints())
        except Exception:
            return 0

    # Stable order (reference) for determinism.
    def _ref(fp) -> str:
        try:
            return str(fp.GetReference() or "")
        except Exception:
            return ""

    fps = sorted(fps, key=_ref)

    def _is_locked(fp) -> bool:
        try:
            return bool(fp.IsLocked())
        except Exception:
            return False

    def _bb(fp):
        # Courtyard-scale box: default GetBoundingBox() includes Value/Ref silk
        # (~15 mm for a 0603) and de-overlap then shoves parts across the board.
        try:
            from openhac.compiler.pcb_placement import _footprint_pack_bbox

            b = _footprint_pack_bbox(fp)
        except Exception:
            b = fp.GetBoundingBox()
        return (
            int(b.GetLeft()) - margin_iu,
            int(b.GetTop()) - margin_iu,
            int(b.GetRight()) + margin_iu,
            int(b.GetBottom()) + margin_iu,
        )

    def _overlap(a, b) -> bool:
        al, at, ar, ab = a
        bl, bt, br, bb = b
        return not (ar <= bl or br <= al or ab <= bt or bb <= at)

    moved_fps: set[str] = set()
    it = 0
    while it < int(max_iters):
        it += 1
        any_moved = False
        # Compute bboxes each pass (pcbnew bboxes change with moves).
        bbs = []
        for fp in fps:
            try:
                bbs.append(_bb(fp))
            except Exception:
                bbs.append(None)

        for i, fp in enumerate(fps):
            if _is_locked(fp):
                continue
            bb_i = bbs[i]
            if bb_i is None:
                continue
            # Find first overlap to resolve (greedy).
            hit_j = None
            bb_j = None
            for j in range(i + 1, len(fps)):
                if _is_locked(fps[j]):
                    continue
                b = bbs[j]
                if b is None:
                    continue
                if _overlap(bb_i, b):
                    hit_j = j
                    bb_j = b
                    break
            if hit_j is None or bb_j is None:
                continue

            # Push fp away from the other footprint’s bbox center.
            il, itop, ir, ibot = bb_i
            jl, jtop, jr, jbot = bb_j
            
            # Proportional repulsion: move by a fraction of the overlap to ensure convergence.
            overlap_x = min(ir, jr) - max(il, jl)
            overlap_y = min(ibot, jbot) - max(itop, jtop)
            
            # Minimum push per move is the caller's step (--deoverlap-step-mm); it was
            # previously hardcoded to 0.1 mm, so the flag had no effect.
            min_push_iu = max(step_iu, 1)
            
            icx = (il + ir) // 2
            icy = (itop + ibot) // 2
            jcx = (jl + jr) // 2
            jcy = (jtop + jbot) // 2
            
            dx = 0
            dy = 0
            if overlap_x > overlap_y:
                # Vertical overlap is smaller, push vertically
                push = max(overlap_y // 2 + 1, min_push_iu)
                dy = push if icy >= jcy else -push
            else:
                # Horizontal overlap is smaller, push horizontally
                push = max(overlap_x // 2 + 1, min_push_iu)
                dx = push if icx >= jcx else -push

            # Apply move.
            try:
                pos = fp.GetPosition()
                newx = int(pos.x + dx)
                newy = int(pos.y + dy)
                fp.SetPosition(type(pos)(newx, newy))
            except Exception:
                try:
                    fp.Move(type(fp.GetPosition())(dx, dy))
                except Exception:
                    continue

            # Clamp inside edges immediately.
            try:
                l2, t2, r2, b2 = _bb(fp)
            except Exception:
                continue
            cdx = 0
            cdy = 0
            if l2 < e_left:
                cdx = e_left - l2
            elif r2 > e_right:
                cdx = e_right - r2
            if t2 < e_top:
                cdy = e_top - t2
            elif b2 > e_bottom:
                cdy = e_bottom - b2
            if cdx or cdy:
                try:
                    pos = fp.GetPosition()
                    fp.SetPosition(type(pos)(int(pos.x + cdx), int(pos.y + cdy)))
                except Exception:
                    try:
                        fp.Move(type(fp.GetPosition())(cdx, cdy))
                    except Exception as e:
                        logger.debug("pcb_postprocess optional path failed: %s", e)

            moved_fps.add(_ref(fp))
            any_moved = True

        if not any_moved:
            break

    if moved_fps:
        logger.info("De-overlap moved %s footprint(s) (iters=%s).", len(moved_fps), it)
    return len(moved_fps)


def replace_rectangular_edge_cuts(pcb, pcbnew_mod, w_mm: float, h_mm: float) -> bool:
    """Replace Edge.Cuts with a rectangle (0,0)–(w_mm, h_mm)."""
    try:
        edge = pcb.GetLayerID("Edge.Cuts")
    except Exception:
        return False
    drawings = []
    for getter in ("GetDrawings", "Drawings"):
        try:
            drawings = list(getattr(pcb, getter)())
            break
        except Exception:
            continue
    for d in drawings:
        try:
            if int(d.GetLayer()) != int(edge):
                continue
        except Exception:
            continue
        for rm in ("Remove", "Delete"):
            try:
                getattr(pcb, rm)(d)
                break
            except Exception:
                continue
    w_mm = max(1.0, float(w_mm))
    h_mm = max(1.0, float(h_mm))
    pts = [
        _to_vec(pcbnew_mod, 0.0, 0.0),
        _to_vec(pcbnew_mod, w_mm, 0.0),
        _to_vec(pcbnew_mod, w_mm, h_mm),
        _to_vec(pcbnew_mod, 0.0, h_mm),
    ]
    shape_cls = getattr(pcbnew_mod, "PCB_SHAPE", None)
    if shape_cls is None:
        return False
    for i in range(4):
        try:
            seg = shape_cls(pcb)
            if hasattr(pcbnew_mod, "SHAPE_T_SEGMENT"):
                seg.SetShape(pcbnew_mod.SHAPE_T_SEGMENT)
            seg.SetStart(pts[i])
            seg.SetEnd(pts[(i + 1) % 4])
            seg.SetLayer(edge)
            seg.SetWidth(int(pcbnew_mod.FromMM(0.1)))
            pcb.Add(seg)
        except Exception:
            return False
    return True


def _is_mounting_hole_fp(fp) -> bool:
    try:
        name = str(fp.GetFPID().GetLibItemName())
    except Exception:
        return False
    return name.startswith("MountingHole")


def legalize_placed_footprints(
    pcb,
    pcbnew_mod,
    board=None,
    *,
    gap_mm: float = 0.5,
    margin_mm: float = 1.0,
    rounds: int = 400,
    frozen_refs: set[str] | None = None,
) -> dict:
    """Separate overlapping footprints with min-displacement, then shrink-wrap.

    Does not clamp to the current Edge.Cuts while overlapping, and does not
    grow a sparse outline to chase leftover nets. Returns a small stats dict.

    When the design declared its outline (``Board(size_mm=...)``) parts are kept inside it
    and off mounting holes; the outline only grows, with a warning, if they cannot fit.
    """
    from openhac.compiler.global_place import fixed_outline_mm, placement_obstacles
    from openhac.compiler.legalize import legalize_aabbs, legalize_aabbs_within, overlap_pairs
    from openhac.compiler.pcb_placement import _footprint_pack_bbox

    try:
        fps = list(pcb.GetFootprints())
    except Exception:
        try:
            fps = list(pcb.Footprints())
        except Exception:
            return {"moved": 0, "width_mm": 0.0, "height_mm": 0.0, "overlaps": -1}

    items: list[tuple[object, float, float, float, float]] = []
    for fp in fps:
        try:
            bb = _footprint_pack_bbox(fp)
            left = float(pcbnew_mod.ToMM(int(bb.GetLeft())))
            top = float(pcbnew_mod.ToMM(int(bb.GetTop())))
            if hasattr(bb, "GetWidth") and hasattr(bb, "GetHeight"):
                w = abs(float(pcbnew_mod.ToMM(int(bb.GetWidth()))))
                h = abs(float(pcbnew_mod.ToMM(int(bb.GetHeight()))))
            else:
                w = abs(float(pcbnew_mod.ToMM(int(bb.GetRight()) - int(bb.GetLeft()))))
                h = abs(float(pcbnew_mod.ToMM(int(bb.GetBottom()) - int(bb.GetTop()))))
        except Exception:
            continue
        if w < 0.05 or h < 0.05:
            continue
        if _is_mounting_hole_fp(fp):
            continue  # placed from its declared coordinates; an obstacle, not a part
        items.append((fp, left, top, max(w, 0.4), max(h, 0.4)))

    if len(items) < 2:
        return {"moved": 0, "width_mm": 0.0, "height_mm": 0.0, "overlaps": 0}

    # Stable keys: the legalizer orders packing by key, and id() (a memory address) made the
    # resulting board change from run to run.
    keys: dict[int, str] = {}
    for i, (fp, *_rest) in enumerate(items):
        try:
            ref = str(fp.GetReference())
        except Exception:
            ref = ""
        keys[id(fp)] = ref if ref and ref not in keys.values() else f"{ref}#{i}"
    frozen = {str(r) for r in (frozen_refs or ()) if str(r)}
    boxes_in = [(keys[id(fp)], x, y, w, h) for fp, x, y, w, h in items]
    fixed = fixed_outline_mm(board) if board is not None else None
    within = False
    if fixed is not None:
        fw, fh = fixed
        edge = max(0.5, float(getattr(board, "bbox_padding_mm", 0.5) or 0.5))  # the fit gate's margin
        # Pinned footprints (place_at, artwork overlay) do not move: obstacles like holes.
        pinned = [(x, y, x + w, y + h) for fp, x, y, w, h in items if keys[id(fp)] in frozen]
        pos, problems = legalize_aabbs_within(
            [b for b in boxes_in if b[0] not in frozen], gap=float(gap_mm), bounds=(edge, edge, fw - edge, fh - edge),
            obstacles=placement_obstacles(board) + pinned, rounds=int(rounds),
        )
        if problems == 0:
            within, bw, bh = True, float(fw), float(fh)
        else:
            logger.warning(
                "Outline %g x %g mm: parts do not fit (%d overlap/outside problem(s)); "
                "growing the board to fit. Enlarge size_mm, use more layers, or smaller parts.",
                fw, fh, problems,
            )
    if not within:
        pos, bw, bh = legalize_aabbs(
            boxes_in,
            gap=float(gap_mm),
            margin=float(margin_mm),
            rounds=int(rounds),
        )
    moved = 0
    for fp, x0, y0, _w, _h in items:
        if frozen:
            try:
                ref = str(fp.GetReference())
            except Exception:
                ref = ""
            if ref in frozen:
                continue
        xy = pos.get(keys[id(fp)])
        if xy is None:
            continue
        nx, ny = xy
        dx = float(nx) - float(x0)
        dy = float(ny) - float(y0)
        if abs(dx) < 1e-6 and abs(dy) < 1e-6:
            continue
        try:
            p = fp.GetPosition()
            newx = int(p.x + pcbnew_mod.FromMM(dx))
            newy = int(p.y + pcbnew_mod.FromMM(dy))
            fp.SetPosition(type(p)(newx, newy) if not isinstance(p, tuple) else (newx, newy))
        except Exception:
            try:
                fp.Move(_to_vec(pcbnew_mod, dx, dy))
            except Exception:
                continue
        moved += 1

    after: dict[str, tuple[float, float, float, float]] = {}
    for fp, x0, y0, w, h in items:
        xy = pos.get(keys[id(fp)], (x0, y0))
        after[keys[id(fp)]] = (xy[0], xy[1], w, h)
    n_ovl = overlap_pairs(after, float(gap_mm))

    # Fit gate uses pcbnew GetBoundingBox() (silk/fab), larger than pack courtyards.
    # Shift so the envelope clears the fit margin, then grow Edge.Cuts to match.
    # A declared outline that fits stays as declared.
    try:
        pad = max(0.5, float(margin_mm))
        min_l = min_t = float("inf")
        max_r = max_b = float("-inf")
        for fp in fps:
            try:
                bb = fp.GetBoundingBox()
                min_l = min(min_l, float(pcbnew_mod.ToMM(int(bb.GetLeft()))))
                min_t = min(min_t, float(pcbnew_mod.ToMM(int(bb.GetTop()))))
                max_r = max(max_r, float(pcbnew_mod.ToMM(int(bb.GetRight()))))
                max_b = max(max_b, float(pcbnew_mod.ToMM(int(bb.GetBottom()))))
            except Exception:
                continue
        if not within and max_r > float("-inf") and min_l < float("inf"):
            dx = pad - min_l if min_l < pad else 0.0
            dy = pad - min_t if min_t < pad else 0.0
            if abs(dx) > 1e-6 or abs(dy) > 1e-6:
                for fp in fps:
                    try:
                        p = fp.GetPosition()
                        nx = int(p.x + pcbnew_mod.FromMM(dx))
                        ny = int(p.y + pcbnew_mod.FromMM(dy))
                        fp.SetPosition(type(p)(nx, ny) if not isinstance(p, tuple) else (nx, ny))
                        moved += 1
                    except Exception:
                        try:
                            fp.Move(_to_vec(pcbnew_mod, dx, dy))
                            moved += 1
                        except Exception:
                            pass
                max_r += dx
                max_b += dy
            bw = max(float(bw), max_r + pad)
            bh = max(float(bh), max_b + pad)
    except Exception as e:
        logger.debug("legalize: GetBoundingBox outline expand skipped: %s", e)

    if board is not None:
        try:
            board.size_mm = (float(bw), float(bh))
        except Exception as e:
            logger.debug("legalize: could not write board.size_mm: %s", e)
    outline_ok = replace_rectangular_edge_cuts(pcb, pcbnew_mod, bw, bh)
    logger.info(
        "Footprint legalizer: moved %s, outline %gx%g mm%s (edge_cuts=%s), overlaps remaining=%s.",
        moved,
        bw,
        bh,
        " (fixed)" if within else "",
        "ok" if outline_ok else "skip",
        n_ovl,
    )
    return {"moved": moved, "width_mm": bw, "height_mm": bh, "overlaps": n_ovl, "within": within}


def apply_keepout_rect_intents(pcb, board, pcbnew_mod) -> int:
    """Emit pcbnew rule-area keepout rectangles (stretch).

    Returns number of keepout zones added.
    """
    intents = list(getattr(board, "_keepout_rect_intents", None) or [])
    if not intents:
        return 0

    zone_cls = getattr(pcbnew_mod, "ZONE", None) or getattr(pcbnew_mod, "ZONE_CONTAINER", None)
    if zone_cls is None:
        logger.warning("pcbnew has no ZONE class; skipping keepout emission.")
        return 0

    added = 0
    for rec in intents:
        try:
            x = float(rec.get("x_mm"))
            y = float(rec.get("y_mm"))
            w = float(rec.get("w_mm"))
            h = float(rec.get("h_mm"))
        except Exception:
            continue
        layers = rec.get("layers") or ["F.Cu", "B.Cu"]
        purpose = str(rec.get("purpose") or "copper_tracks_vias").strip().lower()
        for layer in layers:
            lid = _layer_id(pcb, pcbnew_mod, str(layer))
            if lid is None:
                continue
            z = zone_cls(pcb)
            try:
                z.SetLayer(lid)
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)
            # Mark as rule area / keepout.
            try:
                z.SetIsRuleArea(True)
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)
            # Defaults: keepout tracks+vias+pour.
            try:
                z.SetDoNotAllowTracks(True)
                z.SetDoNotAllowVias(True)
                z.SetDoNotAllowCopperPour(True)
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)
            if purpose == "placement":
                try:
                    z.SetDoNotAllowFootprints(True)
                except Exception as e:
                    logger.debug("pcb_postprocess optional path failed: %s", e)
            pts = [
                _to_vec(pcbnew_mod, x, y),
                _to_vec(pcbnew_mod, x + w, y),
                _to_vec(pcbnew_mod, x + w, y + h),
                _to_vec(pcbnew_mod, x, y + h),
            ]
            try:
                chain = pcbnew_mod.SHAPE_LINE_CHAIN()
                for p in pts:
                    chain.Append(p)
                chain.SetClosed(True)
                z.AddPolygon(chain)
            except Exception:
                continue
            try:
                pcb.Add(z)
            except Exception:
                continue
            added += 1

    if added:
        logger.info("Added %s keepout zone(s) from keepout intents.", added)
    return added


def _parse_fp_id(fp: str) -> tuple[str, str] | None:
    s = str(fp or "").strip()
    if ":" not in s:
        return None
    lib, name = s.split(":", 1)
    lib, name = lib.strip(), name.strip()
    if not lib or not name:
        return None
    return lib, name


def apply_net_tie_intents(pcb, board, pcbnew_mod) -> int:
    """Emit net-tie footprints and assign pad nets (stretch)."""
    intents = list(getattr(board, "_net_tie_intents", None) or [])
    if not intents:
        return 0

    added = 0
    fallback_i = 0
    for rec in intents:
        net_a = str(rec.get("net_a") or "").strip()
        net_b = str(rec.get("net_b") or "").strip()
        fp_id = _parse_fp_id(rec.get("footprint"))
        if not net_a or not net_b or fp_id is None:
            continue

        ni_a = _netinfo_for_name(pcb, net_a)
        ni_b = _netinfo_for_name(pcb, net_b)
        if ni_a is None or ni_b is None:
            continue

        pretty_dir = resolve_pretty_directory(fp_id[0])
        if not pretty_dir:
            continue
        try:
            fp = pcbnew_mod.FootprintLoad(pretty_dir, fp_id[1])
        except Exception:
            fp = None
        if fp is None:
            continue

        try:
            pcb.Add(fp)
        except Exception:
            continue

        # Position.
        x_mm = rec.get("x_mm")
        y_mm = rec.get("y_mm")
        try:
            if x_mm is not None and y_mm is not None:
                x = float(x_mm)
                y = float(y_mm)
            else:
                # Fallback: place near top-left grid so it is visible.
                col = fallback_i % 6
                row = fallback_i // 6
                x, y = 3.0 + col * 4.0, 3.0 + row * 4.0
                fallback_i += 1
            fp.SetPosition(_to_vec(pcbnew_mod, x, y))
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)

        # Reference / value.
        try:
            fp.SetReference(f"NT{added + 1}")
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)
        try:
            fp.SetValue("NET_TIE")
        except Exception as e:
            logger.debug("pcb_postprocess optional path failed: %s", e)

        # Assign pad 1 -> net_a, pad 2 -> net_b when possible.
        try:
            pads = list(fp.Pads())
        except Exception:
            pads = []
        for pad in pads:
            try:
                pn = str(pad.GetPadName() or pad.GetNumber())
            except Exception:
                pn = ""
            try:
                if pn == "1":
                    pad.SetNet(ni_a)
                elif pn == "2":
                    pad.SetNet(ni_b)
            except Exception as e:
                logger.debug("pcb_postprocess optional path failed: %s", e)

        added += 1

    if added:
        logger.info("Added %s net-tie footprint(s) from intents.", added)
    return added


def enable_copper_layers(pcb, pcbnew_mod, n_layers: int) -> int:
    """Honor ``Board.layers`` by enabling that many copper layers on the PCB.

    KiCad ``BOARD()`` defaults to 2 layers (F.Cu / B.Cu). A stackup comment
    without ``SetCopperLayerCount`` still exports a 2-layer Specctra DSN, so
    FreeRouting never sees In1/In2.
    """
    try:
        n = int(n_layers)
    except Exception:
        return 0
    n = max(2, min(n, 16))
    if n <= 2:
        return 2
    try:
        pcb.SetCopperLayerCount(n)
    except Exception as e:
        logger.warning("PCB-003: SetCopperLayerCount(%s) failed: %s", n, e)
        return 0
    logger.info("PCB-003: enabled %s copper layers (F.Cu + inner + B.Cu).", n)
    return n


def inject_kicad_stackup(pcb_path: str, layers: int, board=None) -> None:
    """Write the board's stackup (``openhac.compiler.stackup``: declared, else the stated
    default for the layer count) into the PCB, for every layer count, and make the board
    thickness agree with it. An existing stackup block is left alone."""
    from openhac.compiler.stackup import board_stackup, default_stackup

    try:
        n = int(layers)
    except Exception:
        return
    try:
        with open(pcb_path, "r", encoding="utf-8") as f:
            content = f.read()
    except Exception:
        return
    if "(stackup" in content or "(setup" not in content:
        return
    st = board_stackup(board) if board is not None else default_stackup(n)
    if len(st.copper) != max(2, n):
        logger.warning("PCB-003: declared stackup has %d copper layers, the board %d; using the default",
                       len(st.copper), n)
        st = default_stackup(n)
    content = content.replace("(setup", "(setup\n" + st.to_kicad(), 1)
    content = re.sub(r"(\(general\s*\(thickness )[\d.]+", lambda mm: f"{mm.group(1)}{st.thickness_mm:.4g}", content,
                     count=1)
    try:
        with open(pcb_path, "w", encoding="utf-8") as f:
            f.write(content)
        logger.info("PCB-003: wrote the %d-layer stackup (%s).", len(st.copper), st.source)
    except Exception as e:
        logger.debug("pcb_postprocess optional path failed: %s", e)

