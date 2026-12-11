"""Track/clearance that can escape fine-pitch pads (uses stock KiCad footprints when present)."""

from __future__ import annotations

from pathlib import Path

import pytest

from openhac.compiler.fine_pitch import _ROUTER_MARGIN_MM, pad_spacing

_FP = Path("/usr/share/kicad/footprints")
_QFN56 = _FP / "Package_DFN_QFN.pretty" / "QFN-56-1EP_7x7mm_P0.4mm_EP3.2x3.2mm.kicad_mod"
_LQFP48 = _FP / "Package_QFP.pretty" / "LQFP-48_7x7mm_P0.5mm.kicad_mod"


def _mod(tmp_path: Path, pads: list[tuple[float, float, float, float]]) -> Path:
    body = "\n".join(f'  (pad "{i}" smd rect (at {x} {y}) (size {w} {h}) (layers "F.Cu"))'
                     for i, (x, y, w, h) in enumerate(pads, start=1))
    p = tmp_path / "x.kicad_mod"
    p.write_text(f'(footprint "X"\n{body}\n)\n')
    return p


def test_pad_spacing_rows_columns_and_stacked_pads(tmp_path):
    # Row of 0.2 mm pads at 0.4 mm pitch, plus two overlapping shield tabs (ignored).
    pads = [(0.4 * i, 0.0, 0.2, 0.8) for i in range(4)] + [(5.0, 5.0, 1.0, 1.0), (5.5, 5.0, 1.0, 1.0)]
    gap, reach = pad_spacing(_mod(tmp_path, pads))
    assert gap == pytest.approx(0.2) and reach == pytest.approx(0.3)


def test_pad_rotation_swaps_width_and_height(tmp_path):
    # Two 0.8 x 0.2 pads one above the other, 1.0 mm apart. Unrotated their facing edges are
    # 0.2 tall (gap 0.8); rotated 90 degrees they are 0.8 tall (gap 0.2).
    plain = _mod(tmp_path, [(0.0, 0.0, 0.8, 0.2), (0.0, 1.0, 0.8, 0.2)])
    assert pad_spacing(plain)[0] == pytest.approx(0.8)
    plain.write_text(plain.read_text().replace("(at 0.0 0.0)", "(at 0.0 0.0 90)").replace("(at 0.0 1.0)", "(at 0.0 1.0 90)"))
    assert pad_spacing(plain)[0] == pytest.approx(0.2)


@pytest.mark.skipif(not _QFN56.is_file(), reason="KiCad footprint library not installed")
def test_qfn_04mm_cannot_be_escaped_with_default_rules_but_lqfp_05mm_can():
    _gap, reach_qfn = pad_spacing(_QFN56)
    _gap, reach_lqfp = pad_spacing(_LQFP48)
    need = 0.25 / 2 + 0.2 + _ROUTER_MARGIN_MM  # default track half-width + clearance + margin
    assert reach_qfn < need <= reach_lqfp
    # The narrowed track that does escape a 0.4 mm QFN at 0.2 mm clearance:
    track = 2 * (reach_qfn - 0.2 - _ROUTER_MARGIN_MM)
    assert 0.15 < track < 0.25


def test_dsn_patch_moves_fine_pitch_nets_into_their_own_class(tmp_path):
    from openhac.compiler.pcb_physics import patch_dsn_net_rules

    dsn = tmp_path / "b.dsn"
    dsn.write_text(
        "(pcb b\n  (network\n    (net A (pins U1-1)) (net B (pins U1-2)) (net C (pins R1-1))\n"
        "    (class kicad_default A B C\n      (rule\n        (width 200)\n        (clearance 200)\n      )\n    )\n"
        "  )\n)\n"
    )
    assert patch_dsn_net_rules(dsn, {"A": (0.175, 0.2), "B": (0.175, 0.2), "Z": (0.1, 0.1)}) == 2
    text = dsn.read_text()
    assert "(class FinePitch_175um A B" in text and "(width 175)" in text
    assert "(class kicad_default C\n" in text  # moved nets left the default class


def test_dsn_patches_ignore_net_names_in_fixed_wiring(tmp_path):
    """A pre-routed, locked pair exports as `(wire ... (net USB_DP)(type fix))`. Reading net names
    from there gave `USB_DP)(type`, whose brackets stopped the fine-pitch patch from taking nets
    out of the default class: QFN fan-out nets stayed at 0.2 mm and FreeRouting left them unrouted."""
    from openhac.compiler.pcb_physics import patch_dsn_ipc_widths, patch_dsn_net_rules

    dsn = tmp_path / "b.dsn"
    dsn.write_text(
        "(pcb b\n  (network\n    (net A (pins U1-1)) (net B (pins U1-2)) (net USB_DP (pins U1-3 J1-1))\n"
        "    (net V (pins U1-4))\n"
        "    (class kicad_default A B USB_DP V\n      (rule\n        (width 200)\n        (clearance 200)\n      )\n    )\n"
        "  )\n  (wiring\n    (wire (path F.Cu 200  0 0  1000 0)(net USB_DP)(type fix))\n  )\n)\n"
    )
    patch_dsn_ipc_widths(dsn, {"V": 0.5})
    assert patch_dsn_net_rules(dsn, {"A": (0.175, 0.2), "B": (0.175, 0.2)}) == 2
    text = dsn.read_text()
    default = next(line for line in text.splitlines() if "(class kicad_default" in line)
    assert default.split()[2:] == ["USB_DP"]  # A and B moved out; no "USB_DP)(type" junk
    assert "(class FinePitch_175um A B" in text and "(type fix)" in text


_DSN_WITH_PAIR = (
    "(pcb b\n  (network\n    (net A (pins U1-1)) (net P (pins U1-2 J1-1)) (net N (pins U1-3 J1-2)) (net V (pins U1-4))\n"
    "    (class kicad_default A V\n      (circuit\n        (use_via \"Via[0-1]_800:400_um\")\n      )\n"
    "      (rule\n        (width 200)\n        (clearance 200)\n      )\n    )\n"
    "    (class DiffPair_X N P\n      (circuit\n        (use_via \"Via[0-1]_800:400_um\")\n      )\n"
    "      (rule\n        (width 546)\n        (clearance 200)\n      )\n    )\n"
    "  )\n  (wiring\n  )\n)\n"
)


def _dsn_classes(text):
    import re

    out = {}
    for m in re.finditer(r"\(class\s+(\S+)\s+([^()]*?)\s*\(", text):
        block = text[m.end():text.find("(class", m.end()) if text.find("(class", m.end()) > 0 else len(text)]
        w = re.search(r"\(width\s+([\d.]+)\)", block)
        for net in m.group(2).split():
            out[net] = (m.group(1), float(w.group(1)) if w else None)
    return out


def test_ipc_dsn_patch_keeps_a_pair_class_width(tmp_path):
    """A pair sized on the stackup (0.546 mm) lost its class when the current-width patch put
    every net without a current rating into kicad_default at 0.2 mm."""
    from openhac.compiler.pcb_physics import patch_dsn_ipc_widths

    dsn = tmp_path / "b.dsn"
    dsn.write_text(_DSN_WITH_PAIR)
    patch_dsn_ipc_widths(dsn, {"V": 0.5})
    cls = _dsn_classes(dsn.read_text())
    assert cls["P"] == ("DiffPair_X", 546.0) and cls["N"] == ("DiffPair_X", 546.0)
    assert cls["V"] == ("IPC_500um", 500.0)
    assert cls["A"][0] == "kicad_default"  # counter-case: a default net stays in the default class
