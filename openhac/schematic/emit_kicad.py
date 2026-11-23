"""Single KiCad schematic emitter (SSO-004, SSO-031)."""

from __future__ import annotations

from typing import Any

import logging
from datetime import datetime
from pathlib import Path

from openhac.schematic.collect import collect_parts_and_nets
from openhac.schematic.ir import SchematicIR
from openhac.schematic.layout import build_ir
from openhac.schematic.resolve import make_pin_resolver, resolve_part_symbol
from openhac.schematic.synth import (
    embed_used_lib_symbols,
    shared_bus_pin_type_overrides,
    synthesize_power_symbol,
    write_generated_symbol_library,
)
from openhac.schematic.kicad_links import root_schematic_uuid, sheet_instance_uuid
from openhac.schematic.util import (
    det_uuid,
    fmt_mm,
    kicad_string_escape,
    truthy_env,
)

logger = logging.getLogger("openhac.schematic")

_PWR_FLAG_EMBED = """    (symbol "power:PWR_FLAG" (power) (pin_names (offset 0)) (in_bom no) (on_board yes)
      (property "Reference" "#FLG" (at 0 1.27 0) (effects (font (size 1.27 1.27)) (hide yes)))
      (property "Value" "PWR_FLAG" (at 0 3.556 0) (effects (font (size 1.27 1.27))))
      (symbol "PWR_FLAG_0_1"
        (polyline (pts (xy 0 0) (xy 0 1.27)) (stroke (width 0)))
        (polyline (pts (xy -1.27 1.27) (xy 0 2.54) (xy 1.27 1.27) (xy -1.27 1.27)) (stroke (width 0)) (fill (type none)))
      )
      (symbol "PWR_FLAG_1_1"
        (pin power_out line (at 0 0 90) (length 0)
          (name "pwr" (effects (font (size 1.27 1.27))))
          (number "1" (effects (font (size 1.27 1.27))))
        )
      )
    )
"""


def _power_symbol_pin_offset(lib_id: str) -> tuple[float, float]:
    """Library-local pin 1 offset so the power pin lands on the net (SSO-021)."""
    from openhac.compiler.kicad_sym_pinpos import (
        find_symbol_library_file,
        load_symbol_pin_positions,
        parse_kicad_symbol_id,
    )

    parsed = parse_kicad_symbol_id(lib_id)
    if not parsed:
        return 0.0, 0.0
    lib, name = parsed
    path = find_symbol_library_file(lib)
    if path is None:
        return 0.0, 0.0
    pmap = load_symbol_pin_positions(path, name) or {}
    if not pmap:
        return 0.0, 0.0
    rec = pmap.get("1") or next(iter(pmap.values()), None)
    if rec is None:
        return 0.0, 0.0
    return float(rec[0]), float(rec[1])


def _title_block(
    f,
    title: str,
    rev: str,
    company: str = "",
    comments: list[str] | None = None,
) -> None:
    if truthy_env("OPENHAC_DETERMINISTIC") or truthy_env("OPENHAC_DETERMINISTIC_SCHEMATIC"):
        date_str = "1970-01-01"
    else:
        date_str = datetime.now().strftime("%Y-%m-%d")
    f.write("  (title_block\n")
    f.write(f'    (title "{kicad_string_escape(title)}")\n')
    f.write(f'    (date "{date_str}")\n')
    f.write(f'    (rev "{kicad_string_escape(rev)}")\n')
    f.write(f'    (company "{kicad_string_escape(company)}")\n')
    # DOC-002: engineering notes (Ta, rails, assumptions) in title-block comments.
    for i, c in enumerate(comments or [], start=1):
        f.write(f'    (comment {i} "{kicad_string_escape(str(c))}")\n')
    f.write("  )\n")


def _header(f, file_uuid: str, ir: SchematicIR, extra_power_syms: str) -> None:
    fmt_date = getattr(ir, "kicad_format_date", 20231120) or 20231120
    f.write(f"(kicad_sch (version {fmt_date}) (generator openhac)\n")
    f.write(f'  (uuid "{file_uuid}")\n')
    paper = str(getattr(ir, "paper", None) or "A4")
    f.write(f'  (paper "{kicad_string_escape(paper)}")\n')
    f.write("  (lib_symbols\n")
    from openhac.compiler.kicad_sym_pinpos import find_symbol_library_file

    if find_symbol_library_file("power") is None:
        f.write(_PWR_FLAG_EMBED)
    if extra_power_syms:
        f.write(extra_power_syms)
    if ir.embedded_lib_symbols:
        f.write(ir.embedded_lib_symbols)
        if not str(ir.embedded_lib_symbols).endswith("\n"):
            f.write("\n")
    f.write("  )\n")


def _emit_kicad9_instances(f, *, project_name: str, sheet_uuid: str, ref: str, unit: int) -> None:
    """KiCad 9 annotation lives on the symbol, path = /{sheet uuid} (not /{symbol uuid})."""
    proj = kicad_string_escape(project_name or "board")
    f.write("    (instances\n")
    f.write(f'      (project "{proj}"\n')
    f.write(f'        (path "/{sheet_uuid}" (reference "{kicad_string_escape(ref)}") (unit {int(unit or 1)}))\n')
    f.write("      )\n    )\n")


_FLIP_JUSTIFY = {"left": "right", "right": "left"}


def horizontal_field(sym_rot: float, justify: str) -> tuple[int, str]:
    """(field angle, justify) that KiCad draws horizontally with *justify* on screen.

    KiCad composes a field's angle with its symbol's rotation (a field at angle 0 on a
    symbol rotated 90/270 is drawn vertical) and mirrors left/right justification when the
    combined angle is 180 or 270. Measured against kicad-cli 10 SVG output.
    """
    rot = int(round(sym_rot)) % 360
    angle = 90 if rot in (90, 270) else 0
    if rot in (90, 180):
        justify = _FLIP_JUSTIFY.get(justify, justify)
    return angle, justify


def _emit_instance(f, inst, *, file_uuid: str = "", project_name: str = "") -> None:
    unit = int(getattr(inst, "unit", 1) or 1)
    f.write(
        f'  (symbol (lib_id "{kicad_string_escape(inst.lib_id)}") '
        f'(at {fmt_mm(inst.x)} {fmt_mm(inst.y)} {fmt_mm(inst.rot)}) (unit {unit})\n'
    )
    f.write("    (in_bom yes) (on_board yes) (fields_autoplaced yes)\n")
    f.write(f'    (uuid "{inst.uuid}")\n')
    for prop, text, at, fallback_dy in (
        ("Reference", inst.ref, getattr(inst, "ref_at", None), -5.08),
        ("Value", inst.value, getattr(inst, "value_at", None), 5.08),
    ):
        px, py, just = at if at else (inst.x, inst.y + fallback_dy, "center")
        angle, just = horizontal_field(inst.rot or 0, just)
        jtxt = f" (justify {just})" if just in ("left", "right") else ""
        f.write(
            f'    (property "{prop}" "{kicad_string_escape(text)}" '
            f'(at {fmt_mm(px)} {fmt_mm(py)} {angle})\n'
        )
        f.write(f"      (effects (font (size 1.27 1.27) (thickness 0.15)){jtxt})\n    )\n")
    f.write(
        f'    (property "Footprint" "{kicad_string_escape(inst.footprint)}" '
        f'(at {fmt_mm(inst.x)} {fmt_mm(inst.y + 7.62)} 0) '
        f'(effects (font (size 1.27 1.27)) (hide yes)))\n'
    )
    ds = str(getattr(inst, "datasheet", "") or "")
    f.write(
        f'    (property "Datasheet" "{kicad_string_escape(ds)}" '
        f'(at {fmt_mm(inst.x)} {fmt_mm(inst.y)} 0) '
        f'(effects (font (size 1.27 1.27)) (hide yes)))\n'
    )
    mpn = str(getattr(inst, "mpn", "") or "")
    if mpn:
        f.write(
            f'    (property "MPN" "{kicad_string_escape(mpn)}" '
            f'(at {fmt_mm(inst.x)} {fmt_mm(inst.y)} 0) '
            f'(effects (font (size 1.27 1.27)) (hide yes)))\n'
        )
    mfr = str(getattr(inst, "manufacturer", "") or "")
    if mfr:
        f.write(
            f'    (property "Manufacturer" "{kicad_string_escape(mfr)}" '
            f'(at {fmt_mm(inst.x)} {fmt_mm(inst.y)} 0) '
            f'(effects (font (size 1.27 1.27)) (hide yes)))\n'
        )
    for num in getattr(inst, "pin_nums", None) or []:
        if not str(num).strip():
            continue
        uid = det_uuid(f"pin:{inst.uuid}:{num}")
        f.write(f'    (pin "{kicad_string_escape(str(num))}"\n')
        f.write(f'      (uuid "{uid}")\n    )\n')
    if file_uuid:
        _emit_kicad9_instances(f, project_name=project_name, sheet_uuid=file_uuid, ref=inst.ref, unit=unit)
    f.write("  )\n")


def _emit_wire(f, x1, y1, x2, y2) -> None:
    if ((x1 - x2) ** 2 + (y1 - y2) ** 2) ** 0.5 < 0.5:
        return
    uid = det_uuid(f"wire:{x1:.4f},{y1:.4f}:{x2:.4f},{y2:.4f}")
    f.write(f'  (wire (pts (xy {fmt_mm(x1)} {fmt_mm(y1)}) (xy {fmt_mm(x2)} {fmt_mm(y2)}))\n')
    f.write('    (stroke (width 0) (type default))\n')
    f.write(f'    (uuid "{uid}")\n  )\n')


def _emit_bus(f, x1, y1, x2, y2) -> None:
    if abs(x1 - x2) < 0.001 and abs(y1 - y2) < 0.001:
        return
    uid = det_uuid(f"bus:{x1:.4f},{y1:.4f}:{x2:.4f},{y2:.4f}")
    f.write(f'  (bus (pts (xy {fmt_mm(x1)} {fmt_mm(y1)}) (xy {fmt_mm(x2)} {fmt_mm(y2)}))\n')
    f.write('    (stroke (width 0) (type default))\n')
    f.write(f'    (uuid "{uid}")\n  )\n')


def _emit_bus_entry(f, x, y, dx=2.54, dy=2.54) -> None:
    uid = det_uuid(f"bentry:{x:.4f},{y:.4f}:{dx:.3f}:{dy:.3f}")
    f.write(
        f'  (bus_entry (at {fmt_mm(x)} {fmt_mm(y)}) (size {fmt_mm(dx)} {fmt_mm(dy)})\n'
    )
    f.write('    (stroke (width 0) (type default))\n')
    f.write(f'    (uuid "{uid}")\n  )\n')


def _emit_label(f, name: str, x: float, y: float, kind: str, shape: str = "passive", rot: int = 0) -> None:
    uid = det_uuid(f"label:{kind}:{name}:{x:.4f}:{y:.4f}")
    esc = kicad_string_escape(name)
    rot = int(rot or 0) % 360
    if kind == "hierarchical":
        f.write(f'  (hierarchical_label "{esc}" (shape {shape}) (at {fmt_mm(x)} {fmt_mm(y)} {rot})\n')
    elif kind == "global":
        f.write(f'  (global_label "{esc}" (shape {shape}) (at {fmt_mm(x)} {fmt_mm(y)} {rot})\n')
    else:
        f.write(f'  (label "{esc}" (at {fmt_mm(x)} {fmt_mm(y)} {rot})\n')
    # Text runs away from the connection point (0/90: right/up, 180/270: left/down).
    just = "left" if rot in (0, 90) else "right"
    f.write(f'    (effects (font (size 1.27 1.27)) (justify {just}))\n')
    f.write(f'    (uuid "{uid}")\n  )\n')


def _emit_power_port(f, port, *, file_uuid: str = "", project_name: str = "") -> None:
    uid = det_uuid(f"pwr:{port.net}:{port.x:.4f}:{port.y:.4f}:{port.is_pwr_flag}")
    dx, dy = _power_symbol_pin_offset(port.lib_id)
    # Sheet Y is flipped vs symbol-local: world_y = inst_y - dy ⇒ inst_y = world_y + dy.
    sx, sy = port.x - dx, port.y + dy
    lib = port.lib_id
    rot = int(getattr(port, "rot", 0) or 0)
    f.write(f'  (symbol (lib_id "{kicad_string_escape(lib)}") (at {fmt_mm(sx)} {fmt_mm(sy)} {rot}) (unit 1)\n')
    f.write("    (in_bom no) (on_board yes) (fields_autoplaced yes)\n")
    f.write(f'    (uuid "{uid}")\n')
    tag = uid.replace("-", "")[:8]
    ref = f"#FLG{tag}" if port.is_pwr_flag else f"#PWR{tag}"
    f.write(
        f'    (property "Reference" "{ref}" (at {fmt_mm(sx)} {fmt_mm(sy + 1.27)} 0) '
        f'(effects (font (size 1.27 1.27)) (hide yes)))\n'
    )
    val = "PWR_FLAG" if port.is_pwr_flag else port.net
    # Value text just past the symbol's tip, in the direction the symbol points.
    ddx, ddy = getattr(port, "direction", (0, 1 if port.is_gnd else -1))
    if ddx == 0:
        vx, vy, want = sx, sy + ddy * 3.81, "center"
    else:
        vx, vy, want = sx + ddx * 3.3, sy, ("left" if ddx > 0 else "right")
    angle, want = horizontal_field(rot, want)
    just = f" (justify {want})" if want in ("left", "right") else ""
    f.write(
        f'    (property "Value" "{kicad_string_escape(val)}" '
        f'(at {fmt_mm(vx)} {fmt_mm(vy)} {angle}) '
        f'(effects (font (size 1.27 1.27)){just}))\n'
    )
    if file_uuid:
        _emit_kicad9_instances(f, project_name=project_name, sheet_uuid=file_uuid, ref=ref, unit=1)
    f.write("  )\n")


def _emit_junction(f, x, y) -> None:
    uid = det_uuid(f"junction:{x:.4f},{y:.4f}")
    f.write(f'  (junction (at {fmt_mm(x)} {fmt_mm(y)}) (diameter 0) (color 0 0 0 0) (uuid "{uid}"))\n')


def _emit_nc(f, x, y) -> None:
    uid = det_uuid(f"noconn:{x:.4f},{y:.4f}")
    f.write(f'  (no_connect (at {fmt_mm(x)} {fmt_mm(y)}) (uuid "{uid}"))\n')


def _write_sheet_body(
    f,
    ir: SchematicIR,
    *,
    file_uuid: str,
    extra_power: str,
    sheet_paths=None,
    sym_paths=None,
    project_name: str = "",
) -> None:
    _header(f, file_uuid, ir, extra_power)
    for inst in ir.instances:
        _emit_instance(f, inst, file_uuid=file_uuid, project_name=project_name)
    for w in ir.wires:
        _emit_wire(f, w.x1, w.y1, w.x2, w.y2)
    for b in getattr(ir, "buses", None) or []:
        _emit_bus(f, b.x1, b.y1, b.x2, b.y2)
    for e in getattr(ir, "bus_entries", None) or []:
        _emit_bus_entry(f, e.x, e.y, e.dx, e.dy)
    for lb in ir.labels:
        _emit_label(f, lb.name, lb.x, lb.y, lb.kind, getattr(lb, "shape", "passive"), getattr(lb, "rot", 0))
    for p in ir.power_ports:
        _emit_power_port(f, p, file_uuid=file_uuid, project_name=project_name)
    for nc in ir.no_connects:
        _emit_nc(f, nc.x, nc.y)
    for j in getattr(ir, "junctions", None) or []:
        _emit_junction(f, j.x, j.y)
    for sh in ir.sheets:
        f.write(f'  (sheet (at {fmt_mm(sh.x)} {fmt_mm(sh.y)}) (size {fmt_mm(sh.w)} {fmt_mm(sh.h)})\n')
        f.write(
            f'    (property "Sheetname" "{kicad_string_escape(sh.name)}" '
            f'(at {fmt_mm(sh.x)} {fmt_mm(sh.y - 2)} 0) '
            f'(effects (font (size 1.27 1.27)) (justify left bottom)))\n'
        )
        f.write(
            f'    (property "Sheetfile" "{kicad_string_escape(sh.filename)}" '
            f'(at {fmt_mm(sh.x)} {fmt_mm(sh.y + sh.h + 2)} 0) '
            f'(effects (font (size 1.27 1.27)) (justify left top) (hide yes)))\n'
        )
        f.write(f'    (uuid "{sh.uuid}")\n')
        for i, pin in enumerate(sh.pins):
            rot = int(getattr(pin, "rot", 180))  # 0 is a real angle (right edge); "or 180" turned it into 180
            justify = "right" if rot == 180 else "left"
            f.write(
                f'    (pin "{kicad_string_escape(pin.name)}" {pin.pin_type} '
                f'(at {fmt_mm(pin.x)} {fmt_mm(pin.y)} {rot})\n'
            )
            f.write(f'      (effects (font (size 1.27 1.27)) (justify {justify}))\n')
            f.write(f'      (uuid "{det_uuid(f"hpin:{sh.name}:{pin.name}:{i}")}")\n    )\n')
        f.write("  )\n")
    notes = list(getattr(ir, "title_comments", None) or [])
    if not notes:
        ta = getattr(ir, "ambient_c", None)
        if ta is not None:
            notes.append(f"Ambient Ta={ta} C (OpenHaC DOC-002)")
    _title_block(f, ir.title, ir.rev, ir.company, comments=notes)
    f.write("  (sheet_instances\n    (path \"/\" (page \"1\"))\n")
    for pth, page in (sheet_paths or []):
        f.write(f'    (path "{kicad_string_escape(pth)}" (page "{kicad_string_escape(str(page))}"))\n')
    f.write("  )\n")
    f.write("  (symbol_instances\n")
    for row in (sym_paths or []):
        if len(row) >= 5:
            path, ref, val, fp, unit = row[0], row[1], row[2], row[3], row[4]
        else:
            path, ref, val, fp, unit = row[0], row[1], row[2], row[3], 1
        f.write(
            f'    (path "{kicad_string_escape(path)}" (reference "{kicad_string_escape(ref)}") '
            f'(unit {int(unit or 1)}) (value "{kicad_string_escape(val)}") '
            f'(footprint "{kicad_string_escape(fp)}"))\n'
        )
    f.write("  )\n")
    for chunk in getattr(ir, "overlay_sexp", None) or []:
        s = str(chunk).rstrip()
        if s:
            if not s.startswith("  "):
                f.write("  ")
            f.write(s)
            f.write("\n")
    f.write(")\n")


def _write_openhac_power_lib(sch_path: Path, ir: SchematicIR, extra_power: str, gen_path: str | None) -> str | None:
    """Ensure OpenHaC.kicad_sym exists so project tables can resolve synthesized rails."""
    if not extra_power:
        return gen_path
    dest = Path(gen_path) if gen_path else sch_path.with_suffix(".openhac-generated.kicad_sym")
    dest.parent.mkdir(parents=True, exist_ok=True)
    existing = dest.read_text(encoding="utf-8") if dest.is_file() else ""
    bodies = []
    seen: set[str] = set()
    for p in ir.power_ports:
        if p.is_pwr_flag or not str(p.lib_id).startswith("OpenHaC:"):
            continue
        short = str(p.lib_id).split(":", 1)[1]
        if short in seen:
            continue
        seen.add(short)
        chunk = synthesize_power_symbol(p.lib_id, p.pin_name or p.net, is_gnd=p.is_gnd)
        chunk = chunk.replace(f'(symbol "{p.lib_id}"', f'(symbol "{short}"', 1)
        chunk = "\n".join(ln[4:] if ln.startswith("    ") else ln for ln in chunk.splitlines())
        bodies.append(chunk.rstrip() + "\n")
    if not bodies:
        return gen_path
    if existing.strip().startswith("(kicad_symbol_lib"):
        merged = existing.rstrip()
        if merged.endswith(")"):
            merged = merged[:-1]
        dest.write_text(merged + "".join(bodies) + ")\n", encoding="utf-8")
    else:
        fmt_date = getattr(ir, "kicad_format_date", 20231120) or 20231120
        dest.write_text(
            f"(kicad_symbol_lib (version {fmt_date}) (generator openhac)\n"
            + "".join(bodies)
            + ")\n",
            encoding="utf-8",
        )
    return str(dest)


def _synth_power_embed(ir: SchematicIR) -> str:
    seen: set[str] = set()
    chunks = []
    for p in ir.power_ports:
        if p.is_pwr_flag:
            continue
        if p.lib_id in seen:
            continue
        seen.add(p.lib_id)
        # Embed synthesized rails (power:<net>) always so pin name == net even if
        # KiCad's power:+3V3 exists — we still instance the library id when matched.
        from openhac.compiler.kicad_sym_pinpos import find_symbol_library_file, parse_kicad_symbol_id
        parsed = parse_kicad_symbol_id(p.lib_id)
        if parsed and parsed[0] == "power" and find_symbol_library_file("power") is not None:
            continue  # system power lib — never embed a conflicting copy
        chunks.append(synthesize_power_symbol(p.lib_id, p.pin_name or p.net, is_gnd=p.is_gnd))
    return "".join(chunks)


def generate_schematic(
    output_path: str,
    board,
    *,
    symbol_resolver=None,
    pinpos_report_path: str | None = None,
    generated_symbol_lib_path: str | None = None,
    embedded_lib_symbols: str | None = None,
    signoff: bool = False,
    circuit=None,
    project_name: str | None = None,
    hierarchical: bool | None = None,
    circuit_ir: Any = None,
) -> SchematicIR:
    logger.info("Generating schematic (SSO) -> %s", output_path)
    if circuit is not None and list(getattr(circuit, "parts", []) or []):
        from openhac.schematic.util import iter_pins
        parts = list(circuit.parts)
        nets = list(getattr(circuit, "nets", []) or [])
        if not nets:
            seen: dict[int, object] = {}
            for part in parts:
                for pin in iter_pins(part):
                    n = getattr(pin, "net", None)
                    if n is not None:
                        seen[id(n)] = n
            nets = list(seen.values())
    else:
        parts, nets = collect_parts_and_nets(board)
    if signoff:
        for p in parts:
            resolve_part_symbol(p, signoff=True)

    embed = embedded_lib_symbols
    gen_path = generated_symbol_lib_path
    if gen_path is None and parts:
        outp = Path(output_path)
        gen_path = str(outp.with_suffix(".openhac-generated.kicad_sym"))
        gp, embed_auto = write_generated_symbol_library(gen_path, parts, nickname="OpenHaC", signoff=signoff, board=board)
        gen_path = gp
        if embed is None:
            embed = embed_auto

    resolver = symbol_resolver or make_pin_resolver(generated_sym_path=gen_path)
    ir = build_ir(
        parts, nets, board,
        resolver=resolver,
        signoff=signoff,
        embedded_lib_symbols=embed or "",
        generated_sym_path=gen_path,
        hierarchical=hierarchical,
        circuit_ir=circuit_ir,
    )
    # Title block: the project, not the tool ("OpenHaC" when the board had no project name).
    if str(project_name or "").strip() and ir.title in ("", "OpenHaC"):
        ir.title = str(project_name).strip()
        for sheet_name, child in (ir.child_sheets or {}).items():
            child.title = f"{ir.title} - {sheet_name}"
    overlay = getattr(board, "_kicad_artwork_overlay", None)
    if overlay is not None:
        from openhac.compiler.kicad_artwork import merge_schematic_overlay, raise_if_overlay_conflicts

        conflicts = merge_schematic_overlay(ir, overlay, nets)
        live = getattr(board, "_live_kicad_artwork", None) or {}
        fail_closed = bool(getattr(board, "_keep_kicad_artwork", False)) or (
            isinstance(live, dict) and bool(live.get("keep"))
        ) or truthy_env("OPENHAC_KEEP_KICAD_ARTWORK")
        if fail_closed:
            raise_if_overlay_conflicts(conflicts)
        elif conflicts:
            logger.warning(
                "LIVE-006: dropping %s overlay wire(s) that short graph nets "
                "(pass --keep-kicad-artwork to fail closed)",
                len(conflicts),
            )
            for msg in conflicts:
                logger.warning("%s", msg)
    extra_power = _synth_power_embed(ir)
    lib_ids = [inst.lib_id for inst in ir.instances]
    lib_ids.extend(p.lib_id for p in ir.power_ports)
    type_ov = shared_bus_pin_type_overrides(parts, nets)
    cached = embed_used_lib_symbols(lib_ids, pin_type_overrides=type_ov)
    if cached:
        ir.embedded_lib_symbols = (ir.embedded_lib_symbols or "") + cached
    gen_written = _write_openhac_power_lib(Path(output_path), ir, extra_power, gen_path)
    if gen_written:
        ir.generated_sym_path = gen_written

    root = Path(output_path)
    root.parent.mkdir(parents=True, exist_ok=True)
    file_uuid = root_schematic_uuid()
    project_name = str(project_name or "").strip() or "board"

    if ir.child_sheets:
        stem = root.stem
        sheet_paths = []
        for i, sh in enumerate(ir.sheets):
            sh.filename = f"{stem}.{sh.name}.kicad_sch"
            sheet_paths.append((f"/{sh.uuid}", str(i + 2)))
        global_sym = []
        for inst in ir.instances:
            sh = next((s for s in ir.sheets if s.name == inst.sheet), None)
            path = f"/{sh.uuid}/{inst.uuid}" if sh else f"/{inst.uuid}"
            global_sym.append((path, inst.ref, inst.value, inst.footprint, inst.unit))
        with open(root, "w", encoding="utf-8") as f:
            for child in ir.child_sheets.values():
                child_ids = [inst.lib_id for inst in child.instances]
                child_ids.extend(p.lib_id for p in child.power_ports)
                child.embedded_lib_symbols = embed_used_lib_symbols(
                    child_ids, pin_type_overrides=type_ov,
                ) or ""
            root_instances = [inst for inst in ir.instances if not inst.sheet or inst.sheet == "root"]
            root_ir = SchematicIR(
                title=ir.title, rev=ir.rev, company=ir.company,
                embedded_lib_symbols=ir.embedded_lib_symbols,
                kicad_format_date=ir.kicad_format_date,
                kicad_major_version=ir.kicad_major_version,
            )
            root_ir.sheets = ir.sheets
            root_ir.wires = list(ir.root_wires) + [w for w in ir.wires if not w.sheet or w.sheet == "root"]
            root_ir.labels = list(ir.root_labels) + [lb for lb in ir.labels if not lb.sheet or lb.sheet == "root"]
            root_ir.power_ports = [p for p in ir.power_ports if not p.sheet or p.sheet == "root"]
            root_ir.no_connects = [nc for nc in ir.no_connects if not nc.sheet or nc.sheet == "root"]
            root_ir.junctions = [j for j in ir.junctions if not j.sheet or j.sheet == "root"]
            root_ir.buses = [b for b in ir.buses if not b.sheet or b.sheet == "root"]
            root_ir.bus_entries = [e for e in ir.bus_entries if not e.sheet or e.sheet == "root"]
            root_ir.instances = root_instances
            if root_instances:
                root_ids = [inst.lib_id for inst in root_instances]
                root_ids.extend(p.lib_id for p in root_ir.power_ports)
                root_cached = embed_used_lib_symbols(root_ids, pin_type_overrides=type_ov)
                if root_cached:
                    root_ir.embedded_lib_symbols = (root_ir.embedded_lib_symbols or "") + root_cached
            from openhac.schematic.layout import _paper_for_ir
            root_ir.paper = _paper_for_ir(root_ir)
            _write_sheet_body(
                f,
                root_ir,
                file_uuid=file_uuid,
                extra_power=extra_power,
                sheet_paths=sheet_paths,
                sym_paths=global_sym,
                project_name=project_name,
            )
        for name, child in ir.child_sheets.items():
            child_path = root.parent / f"{stem}.{name}.kicad_sch"
            seen_h: set[str] = set()
            kept = []
            for lb in child.labels:
                if lb.kind == "hierarchical":
                    if lb.name in seen_h:
                        continue
                    seen_h.add(lb.name)
                kept.append(lb)
            child.labels = kept
            sym_paths = [(f"/{inst.uuid}", inst.ref, inst.value, inst.footprint, inst.unit) for inst in child.instances]
            with open(child_path, "w", encoding="utf-8") as cf:
                _write_sheet_body(
                    cf,
                    child,
                    file_uuid=sheet_instance_uuid(name),
                    extra_power=extra_power,
                    sym_paths=sym_paths,
                    project_name=project_name,
                )
    else:
        sym_paths = [(f"/{inst.uuid}", inst.ref, inst.value, inst.footprint, inst.unit) for inst in ir.instances]
        with open(root, "w", encoding="utf-8") as f:
            _write_sheet_body(
                f,
                ir,
                file_uuid=file_uuid,
                extra_power=extra_power,
                sym_paths=sym_paths,
                project_name=project_name,
            )

    if pinpos_report_path:
        import json
        try:
            n_pins = sum(1 for _ in ir.pin_xy)
            stub = truthy_env("OPENHAC_SCHEMATIC_STUB_ONLY")
            report = {
                "schema": "openhac.sch_pinpos_report.v1",
                "resolved_pin_count": 0 if stub else n_pins,
                "stub_pin_count": n_pins if stub else 0,
                "by_symbol": {},
            }
            Path(pinpos_report_path).write_text(json.dumps(report, indent=2), encoding="utf-8")
        except Exception as e:
            logger.warning("Could not write pinpos report: %s", e)

    return ir
