"""Assembler BOM / placement export driven by profiles (``openhac/assembler_profiles``).

A profile is JSON: BOM and CPL column mappings, layer names, rotation offsets, and which
fields every placed line must carry. ``jlc`` keeps its dedicated exporter; every other
profile (bundled ``generic`` or a user's own file passed by path) uses the engine here, so
supporting another assembler means writing a JSON file, not code.

Column sources
    BOM: designators, quantity, value, manufacturer, mpn, footprint, supplier_sku, dnp
    CPL: ref, x, y, layer, rotation, footprint, value
"""

from __future__ import annotations

import csv
import json
import logging
from importlib.resources import files
from pathlib import Path

from openhac.core.exceptions import OpenHaCError
from openhac.util.sort_keys import natural_key

logger = logging.getLogger("openhac.assembly_export")


class AssemblyExportError(OpenHaCError):
    """An assembler profile is missing or the design lacks data the assembler requires."""


def bundled_assembler_profiles() -> list[str]:
    root = files("openhac.assembler_profiles")
    return sorted(p.name[:-5] for p in root.iterdir() if p.name.endswith(".json"))


def load_assembler_profile(name_or_path: str) -> dict:
    """Bundled profile by name (``jlc``, ``generic``) or a user JSON file by path."""
    key = str(name_or_path or "").strip()
    if not key:
        raise AssemblyExportError("no assembler profile given")
    path = Path(key)
    if path.suffix == ".json" and path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    alias = {"jlcpcb": "jlc"}.get(key.lower(), key.lower())
    res = files("openhac.assembler_profiles") / f"{alias}.json"
    if not res.is_file():
        raise AssemblyExportError(
            f"unknown assembler {key!r}; bundled: {', '.join(bundled_assembler_profiles())}, "
            "or pass the path to your own profile JSON"
        )
    return json.loads(res.read_text(encoding="utf-8"))


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _bom_value(rows: list[dict[str, str]], source: str) -> str:
    first = rows[0]
    if source == "designators":
        return ",".join(sorted((str(r.get("Reference") or "") for r in rows), key=natural_key))
    if source == "quantity":
        return str(len(rows))
    mapping = {
        "value": "Value", "manufacturer": "Manufacturer", "mpn": "MPN", "footprint": "Footprint",
        "supplier_sku": "Supplier_SKU", "dnp": "DNP",
    }
    if source not in mapping:
        raise AssemblyExportError(f"unknown BOM column source {source!r}")
    return str(first.get(mapping[source]) or "").strip()


def assembly_bom_rows(bom_rows: list[dict[str, str]], profile: dict, *, strict: bool = True) -> list[dict[str, str]]:
    spec = profile.get("bom") or {}
    columns = [tuple(c) for c in spec.get("columns") or []]
    if not columns:
        raise AssemblyExportError(f"assembler profile {profile.get('name')!r} defines no BOM columns")
    placed = [r for r in bom_rows if str(r.get("DNP") or "").strip().lower() not in ("yes", "true", "1")]
    keys = [k.lower() for k in spec.get("group_by") or []]
    groups: dict[tuple, list[dict[str, str]]] = {}
    for row in placed:
        key = tuple(_bom_value([row], k) for k in keys) if keys else (row.get("Reference"),)
        groups.setdefault(key, []).append(row)
    out = [{header: _bom_value(rows, source) for header, source in columns} for rows in groups.values()]
    required = list(spec.get("required") or [])
    missing = [r for r in out for h in required if not str(r.get(h) or "").strip()]
    if missing and strict:
        refs = sorted({r.get("Designator", "?") for r in missing})
        raise AssemblyExportError(
            f"{profile.get('name')}: lines missing required {required}: {', '.join(refs)} "
            "(the exporter does not invent part numbers)"
        )
    return sorted(out, key=lambda r: natural_key(str(next(iter(r.values()), ""))))


def assembly_cpl_rows(pos_files: list[tuple[Path, str]], profile: dict, fp_by_ref: dict[str, str]) -> list[dict[str, str]]:
    spec = profile.get("cpl") or {}
    columns = [tuple(c) for c in spec.get("columns") or []]
    layers = {**{"top": "Top", "bottom": "Bottom"}, **(spec.get("layers") or {})}
    offsets = {str(k): float(v) for k, v in (profile.get("rotation_offsets_deg") or {}).items()}
    out = []
    for path, default_side in pos_files:
        for row in _read_csv(path):
            ref = str(row.get("Ref") or row.get("Designator") or row.get("Reference") or "").strip()
            if not ref:
                continue
            fp = str(row.get("Package") or row.get("Footprint") or fp_by_ref.get(ref) or "").strip()
            side = str(row.get("Side") or row.get("Layer") or default_side).strip().lower()
            side = "bottom" if side.startswith(("b", "back")) else "top"
            rot = float(row.get("Rot") or row.get("Rotation") or 0.0)
            off = offsets.get(fp, offsets.get(fp.split(":", 1)[-1], 0.0))
            vals = {
                "ref": ref, "x": str(row.get("PosX") or row.get("Mid X") or "").strip(),
                "y": str(row.get("PosY") or row.get("Mid Y") or "").strip(), "layer": layers[side],
                "rotation": f"{(rot + off) % 360:g}", "footprint": fp, "value": str(row.get("Val") or ""),
            }
            out.append({header: vals[source] for header, source in columns})
    return out


def export_assembly_pack(
    source: str | Path,
    output_dir: str | Path,
    *,
    assembler: str,
    strict: bool = True,
    bom_csv: str | Path | None = None,
) -> dict[str, Path]:
    """Write the assembler's BOM (+ placement file when KiCad pos CSVs exist)."""
    profile = load_assembler_profile(assembler)
    if profile.get("exporter") == "jlc":
        from openhac.compiler.export_jlc import export_jlc_pack

        return export_jlc_pack(source, output_dir, strict=strict, bom_csv=bom_csv)

    src, out = Path(source), Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    pcb = src if src.suffix.lower() == ".kicad_pcb" else None
    bom_path = Path(bom_csv) if bom_csv else (src if src.suffix.lower() == ".csv" else src.with_suffix(".csv"))
    if not bom_path.is_file():
        raise AssemblyExportError(f"no OpenHaC BOM CSV at {bom_path}")
    name = str(profile.get("name") or "assembly")
    bom_rows = _read_csv(bom_path)
    rows = assembly_bom_rows(bom_rows, profile, strict=strict)
    written: dict[str, Path] = {}
    bom_out = out / f"{bom_path.stem}_{name}_bom.csv"
    with bom_out.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=[c[0] for c in profile["bom"]["columns"]], lineterminator="\n")
        w.writeheader()
        w.writerows(rows)
    written["bom"] = bom_out

    stem = (pcb or bom_path).stem
    search = [(pcb or bom_path).parent, out]
    pos_files = []
    for d in search:
        for suffix, side in (("-pos_front.csv", "top"), ("-pos_back.csv", "bottom")):
            p = d / f"{stem}{suffix}"
            if p.is_file() and (p, side) not in pos_files:
                pos_files.append((p, side))
    if pos_files and profile.get("cpl"):
        fp_by_ref = {r.get("Reference", ""): r.get("Footprint", "") for r in bom_rows}
        cpl = assembly_cpl_rows(pos_files, profile, fp_by_ref)
        cpl_out = out / f"{stem}_{name}_cpl.csv"
        with cpl_out.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=[c[0] for c in profile["cpl"]["columns"]], lineterminator="\n")
            w.writeheader()
            w.writerows(cpl)
        written["cpl"] = cpl_out
    logger.info("Assembly pack (%s): %s", name, {k: str(v) for k, v in written.items()})
    return written
