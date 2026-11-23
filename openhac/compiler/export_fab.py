"""
Fabrication export via KiCad CLI (Gerbers, drill, optional pick-and-place).

Requires ``kicad-cli`` on PATH (same as autorouter DSN export).
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import zipfile
from pathlib import Path

from openhac.core.base import FabExportError

logger = logging.getLogger("openhac.export_fab")

_DETERMINISTIC_ZIP_DT = (1980, 1, 1, 0, 0, 0)


def _zip_dir_deterministic(src_dir: Path, zip_path: Path) -> None:
    """Write a deterministic zip of all files under *src_dir*.

    Determinism here means:
    - Files are added in sorted path order.
    - Zip entry timestamps are fixed (so bytes are stable across runs).
    """
    src_dir = src_dir.resolve()
    zip_path = zip_path.resolve()
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    files: list[Path] = []
    for root, _, fns in os.walk(src_dir):
        for fn in fns:
            files.append((Path(root) / fn).resolve())
    files = sorted(dict.fromkeys(files), key=lambda p: str(p.relative_to(src_dir)))

    with zipfile.ZipFile(zip_path, "w") as zf:
        for fp in files:
            rel = str(fp.relative_to(src_dir))
            info = zipfile.ZipInfo(rel)
            info.date_time = _DETERMINISTIC_ZIP_DT
            info.compress_type = zipfile.ZIP_DEFLATED
            # Preserve UNIX permissions so extracted artifacts remain readable in CI.
            try:
                mode = fp.stat().st_mode
                info.external_attr = (mode & 0xFFFF) << 16
            except OSError:
                pass
            zf.writestr(info, fp.read_bytes())


def _which_kicad_cli() -> str | None:
    return shutil.which("kicad-cli")


def _kicad_cli_has_export_subcommand(kicad_cli: str, subcommand: str) -> bool | None:
    """Return True/False when help text is conclusive; None if help could not be probed."""
    try:
        r = subprocess.run(
            [kicad_cli, "pcb", "export", "--help"],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except Exception:
        return None
    text = f"{r.stdout or ''}\n{r.stderr or ''}".lower()
    if not text.strip():
        return None
    return subcommand.lower() in text


def _try_optional_pcb_export(
    kicad_cli: str,
    pcb: Path,
    out: Path,
    subcommand: str,
    dest: Path,
    extra: list[str] | None = None,
) -> Path | None:
    """Best-effort ``kicad-cli pcb export <subcommand>`` (FAB-064).

    Missing subcommands are logged and skipped — never a hard failure.
    """
    has = _kicad_cli_has_export_subcommand(kicad_cli, subcommand)
    if has is False:
        logger.info(
            "FAB-064: skipping kicad-cli pcb export %s (subcommand not available)",
            subcommand,
        )
        return None
    cmd = [
        kicad_cli,
        "pcb",
        "export",
        subcommand,
        "-o",
        str(dest),
        *(extra or []),
        str(pcb),
    ]
    logger.info("Running kicad-cli pcb export %s → %s", subcommand, dest)
    try:
        r = subprocess.run(cmd, capture_output=True, text=True)
    except Exception as e:
        logger.info("FAB-064: skipping pcb export %s (%s)", subcommand, e)
        return None
    if r.returncode != 0:
        detail = (r.stderr or r.stdout or "").strip()
        # Unknown/unsupported subcommand → soft skip.
        low = detail.lower()
        if (
            has is not True
            and (
                "unknown" in low
                or "unrecognized" in low
                or "invalid" in low
                or "not found" in low
                or "no such" in low
            )
        ):
            logger.info(
                "FAB-064: skipping kicad-cli pcb export %s (unsupported): %s",
                subcommand,
                detail.splitlines()[0] if detail else f"exit {r.returncode}",
            )
            return None
        logger.warning(
            "FAB-064: kicad-cli pcb export %s failed (exit %s); continuing without it.\n%s",
            subcommand,
            r.returncode,
            detail,
        )
        return None
    return dest


def _export_pos_csv_side(kicad_cli: str, pcb: Path, side: str, dest: Path) -> None:
    cmd = [
        kicad_cli,
        "pcb",
        "export",
        "pos",
        "-o",
        str(dest),
        "--side",
        side,
        "--format",
        "csv",
        "--units",
        "mm",
        str(pcb),
    ]
    logger.info("Running kicad-cli pos (%s) → %s", side, dest)
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise FabExportError(
            f"kicad-cli pcb export pos ({side}) failed (exit {r.returncode}):\n{r.stderr or r.stdout}"
        )


def export_assembly_csv(
    pcb_path: str | os.PathLike[str],
    output_dir: str | os.PathLike[str],
) -> None:
    """Export front and back pick-and-place CSV files via ``kicad-cli`` (MFG-002)."""
    pcb = Path(pcb_path)
    out = Path(output_dir)
    if not pcb.is_file():
        raise FabExportError(f"PCB file not found: {pcb}")
    kicad_cli = _which_kicad_cli()
    if not kicad_cli:
        raise FabExportError(
            "kicad-cli not found on PATH. Install KiCad and ensure its bin directory is on PATH."
        )
    out.mkdir(parents=True, exist_ok=True)
    pos_front = out / f"{pcb.stem}-pos_front.csv"
    pos_back = out / f"{pcb.stem}-pos_back.csv"
    for side, dest in (("front", pos_front), ("back", pos_back)):
        _export_pos_csv_side(kicad_cli, pcb, side, dest)


def export_fabrication_bundle(
    pcb_path: str | os.PathLike[str],
    output_dir: str | os.PathLike[str],
    *,
    include_pos: bool = True,
    include_ipc2581: bool = False,
    gerber_use_board_settings: bool = False,
    zip_path: str | os.PathLike[str] | None = None,
    assembler: str | None = None,
    gerber_layers: list[str] | None = None,
) -> Path | None:
    """Export Gerbers, Excellon drill, and optionally CSV position files into *output_dir*.

    Args:
        pcb_path: Path to ``.kicad_pcb``.
        output_dir: Directory to create (if missing) and write outputs into.
        include_pos: If True, run ``pos`` export (both sides, CSV, mm).
        include_ipc2581: If True, run ``ipc2581`` export (MFG-001 extension).
        gerber_use_board_settings: If True, pass ``--board-plot-params`` to ``gerbers``.
        zip_path: If set, write a zip archive of *output_dir* (after exports complete).
        gerber_layers: Plot only these layers (e.g. copper, mask, silk, paste, Edge.Cuts) instead
            of kicad-cli's default of every enabled layer (User_*, Margin, Fab, Courtyard ...).

    Returns:
        Path to the zip file if ``zip_path`` was set, else ``None``.
    """
    pcb = Path(pcb_path)
    out = Path(output_dir)
    if not pcb.is_file():
        raise FabExportError(f"PCB file not found: {pcb}")
    goal = (os.environ.get("OPENHAC_COMPILE_GOAL") or "").strip().lower()
    raw_omit = (os.environ.get("OPENHAC_OMITTED_FOOTPRINT_REFS") or "").strip()
    if raw_omit and goal in ("fabrication", "fab"):
        refs = [x.strip() for x in raw_omit.split(",") if x.strip()]
        if refs:
            raise FabExportError(
                "FAB-003: refusing fab export with omitted footprints: " + ", ".join(refs)
            )
    kicad_cli = _which_kicad_cli()
    if not kicad_cli:
        raise FabExportError(
            "kicad-cli not found on PATH. Install KiCad and ensure its bin directory is on PATH."
        )

    out.mkdir(parents=True, exist_ok=True)

    gerber_cmd = [
        kicad_cli,
        "pcb",
        "export",
        "gerbers",
        "-o",
        str(out),
        str(pcb),
    ]
    if gerber_use_board_settings:
        gerber_cmd.insert(-1, "--board-plot-params")
    else:
        if not gerber_layers:
            # What a fab needs: copper, mask, silkscreen, paste, outline. kicad-cli's default
            # also plots User_*, Margin, Fab, Courtyard and Adhesive, which fab tools may misread.
            from openhac.compiler.fab_verify import board_geometry, gerber_layer_list

            gerber_layers = gerber_layer_list(board_geometry(pcb))
        gerber_cmd[-1:-1] = ["--layers", ",".join(gerber_layers)]

    drill_cmd = [
        kicad_cli,
        "pcb",
        "export",
        "drill",
        "-o",
        str(out),
        "--format",
        "excellon",
        "--excellon-units",
        "mm",
        str(pcb),
    ]

    for cmd, label in ((gerber_cmd, "gerbers"), (drill_cmd, "drill")):
        logger.info("Running kicad-cli %s → %s", label, out)
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise FabExportError(
                f"kicad-cli pcb export {label} failed (exit {r.returncode}):\n{r.stderr or r.stdout}"
            )

    if include_ipc2581:
        ipc_out = out / f"{pcb.stem}.ipc2581"
        ipc_cmd = [
            kicad_cli,
            "pcb",
            "export",
            "ipc2581",
            "-o",
            str(ipc_out),
            str(pcb),
        ]
        logger.info("Running kicad-cli ipc2581 → %s", ipc_out)
        r = subprocess.run(ipc_cmd, capture_output=True, text=True)
        if r.returncode != 0:
            raise FabExportError(
                f"kicad-cli pcb export ipc2581 failed (exit {r.returncode}):\n{r.stderr or r.stdout}"
            )

    # FAB-064: optional IPC-D-356 / ODB++ when the installed kicad-cli supports them.
    _try_optional_pcb_export(kicad_cli, pcb, out, "ipcd356", out / f"{pcb.stem}.d356")
    _try_optional_pcb_export(kicad_cli, pcb, out, "odb", out / f"{pcb.stem}-odb")

    # FAB-067: fab/assembly PDF plots + notes page (best-effort).
    pdf_dir = out / "drawings"
    pdf_dir.mkdir(parents=True, exist_ok=True)
    # kicad-cli needs explicit layers for a PDF (it used to fail here on every board).
    _try_optional_pcb_export(
        kicad_cli, pcb, pdf_dir, "pdf", pdf_dir / f"{pcb.stem}-fab.pdf",
        extra=["--layers", "F.Fab,B.Fab,Edge.Cuts", "--mode-single"],
    )
    notes = out / f"{pcb.stem}-fab-notes.md"
    if not notes.is_file():
        notes.write_text(
            f"# Fab notes: {pcb.stem}\n\n"
            "- Finish / stackup: see board stackup handoff JSON.\n"
            "- Impedance table: see design-report Impedance section.\n"
            "- IPC class: as declared on Board / fab profile.\n"
            "- Gerber byte-identity is not guaranteed across kicad-cli versions "
            "(FAB-069); zip timestamps are deterministic.\n",
            encoding="utf-8",
        )

    if include_pos:
        pos_front = out / f"{pcb.stem}-pos_front.csv"
        pos_back = out / f"{pcb.stem}-pos_back.csv"
        for side, dest in (("front", pos_front), ("back", pos_back)):
            _export_pos_csv_side(kicad_cli, pcb, side, dest)

    if assembler:
        # Any bundled or user assembler profile (an unknown name now fails instead of
        # silently writing nothing).
        from openhac.compiler.assembly_export import export_assembly_pack

        bom_sib = pcb.with_suffix(".csv")
        export_assembly_pack(pcb, out, assembler=str(assembler), strict=True,
                             bom_csv=bom_sib if bom_sib.is_file() else None)

    zip_written: Path | None = None
    if zip_path is not None:
        zp = Path(zip_path)
        _zip_dir_deterministic(out, zp)
        logger.info("Wrote fabrication zip: %s", zp)
        zip_written = zp
    return zip_written
