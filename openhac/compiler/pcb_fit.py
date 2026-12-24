from __future__ import annotations

import logging
from dataclasses import dataclass

logger = logging.getLogger("openhac.pcb_fit")


@dataclass(frozen=True)
class _BBox:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def contains(self, other: "_BBox") -> bool:
        return (
            self.left <= other.left
            and self.top <= other.top
            and self.right >= other.right
            and self.bottom >= other.bottom
        )

    def overlaps(self, other: "_BBox") -> bool:
        if self.right <= other.left:
            return False
        if other.right <= self.left:
            return False
        if self.bottom <= other.top:
            return False
        if other.bottom <= self.top:
            return False
        return True


def _expand_bbox(bb: _BBox, d: int) -> _BBox:
    """Expand an axis-aligned bbox by *d* internal units on each side."""
    if d <= 0:
        return bb
    return _BBox(left=bb.left - d, top=bb.top - d, right=bb.right + d, bottom=bb.bottom + d)


def _bbox_from_any(bb) -> _BBox:
    """Extract bbox edges from KiCad-style BOX2I-ish objects or simple fakes."""
    # KiCad BOX2I often provides: GetX/GetY/GetWidth/GetHeight (top-left) or GetLeft/Right/Top/Bottom
    for attr_set in (
        ("GetLeft", "GetTop", "GetRight", "GetBottom"),
        ("GetX", "GetY", "GetWidth", "GetHeight"),
    ):
        if all(hasattr(bb, a) for a in attr_set):
            if attr_set[0] == "GetX":
                x = int(bb.GetX())
                y = int(bb.GetY())
                w = int(bb.GetWidth())
                h = int(bb.GetHeight())
                return _BBox(left=x, top=y, right=x + w, bottom=y + h)
            return _BBox(
                left=int(bb.GetLeft()),
                top=int(bb.GetTop()),
                right=int(bb.GetRight()),
                bottom=int(bb.GetBottom()),
            )
    # Some KiCad types expose Left/Right/Top/Bottom properties.
    if all(hasattr(bb, a) for a in ("Left", "Top", "Right", "Bottom")):
        return _BBox(left=int(bb.Left), top=int(bb.Top), right=int(bb.Right), bottom=int(bb.Bottom))
    raise TypeError(f"Unsupported bbox type: {type(bb)!r}")


def _body_bbox(fp) -> "_BBox | None":
    """Footprint extent without text; pads only for a mounting hole."""
    try:
        name = str(fp.GetFPID().GetLibItemName())
    except Exception:
        name = ""
    if name.startswith("MountingHole"):
        boxes = []
        try:
            for pad in fp.Pads():
                boxes.append(_bbox_from_any(pad.GetBoundingBox()))
        except Exception:
            boxes = []
        if not boxes:
            return None
        return _BBox(min(b.left for b in boxes), min(b.top for b in boxes),
                     max(b.right for b in boxes), max(b.bottom for b in boxes))
    for args in ((False, False), (False,)):
        try:
            return _bbox_from_any(fp.GetBoundingBox(*args))
        except Exception:
            continue
    return None


def _footprint_ref_bbox_pairs(pcb) -> list[tuple[str, _BBox]]:
    """Collect (reference, bbox) for each footprint; skips entries with no bbox."""
    fps = []
    try:
        fps = list(pcb.GetFootprints())
    except Exception:
        try:
            fps = list(pcb.Footprints())
        except Exception:
            return []
    out: list[tuple[str, _BBox]] = []
    for fp in fps:
        try:
            ref = str(fp.GetReference())
        except Exception:
            ref = "?"
        try:
            fbb = _bbox_from_any(fp.GetBoundingBox())
        except Exception:
            continue
        out.append((ref, fbb))
    return out


def _courtyard(fp, pcbnew_mod):
    """The footprint's courtyard outline on its own side, or None when it has none."""
    try:
        poly = fp.GetCourtyard(pcbnew_mod.B_CrtYd if fp.IsFlipped() else pcbnew_mod.F_CrtYd)
        return poly if poly.OutlineCount() else None
    except Exception:
        return None


def _overlapping_parts(fps, pcbnew_mod, clearance_mm: float) -> list[tuple[str, str]]:
    """Pairs of parts that overlap: their courtyards, as KiCad's own DRC compares them, or their
    bodies where a footprint has no courtyard. Labels do not count: ``silk_labels`` places them."""
    try:
        half = int(pcbnew_mod.FromMM(clearance_mm)) // 2
    except Exception:
        half = 0
    parts = []
    for fp in fps:
        try:
            body = _body_bbox(fp) or _bbox_from_any(fp.GetBoundingBox())
        except Exception:
            continue
        yard = _courtyard(fp, pcbnew_mod)
        box = _bbox_from_any(yard.BBox()) if yard is not None else body
        side = bool(fp.IsFlipped()) if hasattr(fp, "IsFlipped") else False
        parts.append((str(fp.GetReference()), side, _expand_bbox(box, half), yard))
    out = []
    for i, (ri, si, bi, yi) in enumerate(parts):
        for rj, sj, bj, yj in parts[i + 1:]:
            if si != sj or not bi.overlaps(bj):
                continue
            if yi is not None and yj is not None and half == 0:
                both = pcbnew_mod.SHAPE_POLY_SET(yi)
                both.BooleanIntersection(yj)
                if not both.OutlineCount():
                    continue
            out.append((ri, rj))
    return out


def count_footprint_bbox_overlap_pairs(
    pcb,
    pcbnew_mod,
    *,
    clearance_mm: float = 0.0,
) -> int:
    """Count unordered footprint pairs whose axis-aligned bboxes overlap.

    When *clearance_mm* > 0, each bbox is expanded by half the clearance (in internal
    units) before testing, approximating a minimum gap between outlines.
    """
    pairs = _footprint_ref_bbox_pairs(pcb)
    n = len(pairs)
    if n < 2:
        return 0
    try:
        clr_iu = int(pcbnew_mod.FromMM(float(clearance_mm)))
        half = int(clr_iu // 2)
    except Exception:
        half = 0
    cnt = 0
    for i in range(n):
        ri, bi = pairs[i]
        for j in range(i + 1, n):
            rj, bj = pairs[j]
            if _expand_bbox(bi, half).overlaps(_expand_bbox(bj, half)):
                cnt += 1
    return cnt


def pcb_fit_violations_from_pcbnew_board(
    pcb,
    board,
    *,
    pcbnew_mod,
    margin_mm: float = 0.0,
    check_keepouts: bool = True,
    check_fp_overlap: bool = False,
    fp_overlap_clearance_mm: float = 0.0,
) -> list[str]:
    """Return PCB fit violations from a loaded pcbnew board.

    This is a **best-effort** geometry check intended as a pipeline gate:
    - footprints must lie within the `Edge.Cuts` bounding box (bbox approximation)
    - footprints should not overlap declared keepout rectangles (bbox approximation)
    """
    violations: list[str] = []

    try:
        edges_bb = _bbox_from_any(pcb.GetBoardEdgesBoundingBox())
    except Exception as e:
        return [f"PCB fit: could not read board outline bounding box: {e}"]

    try:
        margin_iu = int(pcbnew_mod.FromMM(float(margin_mm)))
    except Exception:
        margin_iu = 0

    # Shrink allowable outline by margin (copper-to-edge style).
    allowed = _BBox(
        left=edges_bb.left + margin_iu,
        top=edges_bb.top + margin_iu,
        right=edges_bb.right - margin_iu,
        bottom=edges_bb.bottom - margin_iu,
    )

    keepouts: list[_BBox] = []
    if check_keepouts:
        for rec in (getattr(board, "_keepout_rect_intents", None) or []):
            if not isinstance(rec, dict):
                continue
            try:
                x = float(rec["x_mm"])
                y = float(rec["y_mm"])
                w = float(rec["w_mm"])
                h = float(rec["h_mm"])
            except Exception:
                continue
            try:
                x0 = int(pcbnew_mod.FromMM(x))
                y0 = int(pcbnew_mod.FromMM(y))
                x1 = int(pcbnew_mod.FromMM(x + w))
                y1 = int(pcbnew_mod.FromMM(y + h))
            except Exception:
                continue
            keepouts.append(_BBox(left=min(x0, x1), top=min(y0, y1), right=max(x0, x1), bottom=max(y0, y1)))

    fps = []
    try:
        fps = list(pcb.GetFootprints())
    except Exception:
        try:
            fps = list(pcb.Footprints())
        except Exception:
            fps = []

    for fp in fps:
        try:
            ref = str(fp.GetReference())
        except Exception:
            ref = "?"
        try:
            fbb = _bbox_from_any(fp.GetBoundingBox())
        except Exception as e:
            violations.append(f"PCB fit: footprint {ref} has no bounding box ({e}).")
            continue

        # On the board means the part itself: its body and pads, not the reference / value
        # labels (those are checked against other parts below, and by KiCad DRC against the
        # edge). A mounting hole is where it was declared; its pad is what must be on board
        # (a screw head may overhang the edge, as on an Arduino UNO).
        body = _body_bbox(fp) or fbb
        if not allowed.contains(body):
            violations.append(
                f"PCB fit: footprint {ref} is outside Edge.Cuts bbox "
                f"(fp=({fbb.left},{fbb.top})..({fbb.right},{fbb.bottom}), "
                f"edge=({allowed.left},{allowed.top})..({allowed.right},{allowed.bottom}), "
                f"margin_mm={margin_mm})."
            )

        for i, kb in enumerate(keepouts):
            if fbb.overlaps(kb):
                violations.append(f"PCB fit: footprint {ref} overlaps keepout_rect[{i}] (bbox approximation).")

    if check_fp_overlap:
        overlaps = _overlapping_parts(fps, pcbnew_mod, float(fp_overlap_clearance_mm))
        max_msgs = 48
        violations += [f"PCB fit: footprints {ri!r} and {rj!r} overlap." for ri, rj in overlaps[:max_msgs]]
        if len(overlaps) > max_msgs:
            violations.append(f"PCB fit: {len(overlaps) - max_msgs} additional footprint overlap(s) omitted.")

    return violations


def pcb_fit_violations_for_pcb_path(
    pcb_path: str,
    board,
    *,
    margin_mm: float = 0.0,
    check_keepouts: bool = True,
    check_fp_overlap: bool = False,
    fp_overlap_clearance_mm: float = 0.0,
) -> list[str]:
    """Load a `.kicad_pcb` and return fit violations; returns empty if pcbnew is unavailable."""
    try:
        import pcbnew  # type: ignore
    except Exception:
        return []
    try:
        pcb = pcbnew.LoadBoard(str(pcb_path))
    except Exception as e:
        return [f"PCB fit: failed to load PCB at {pcb_path!r}: {e}"]
    return pcb_fit_violations_from_pcbnew_board(
        pcb,
        board,
        pcbnew_mod=pcbnew,
        margin_mm=margin_mm,
        check_keepouts=check_keepouts,
        check_fp_overlap=check_fp_overlap,
        fp_overlap_clearance_mm=fp_overlap_clearance_mm,
    )

