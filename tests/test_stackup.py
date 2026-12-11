"""The stackup is one source for the board file, impedance and the signal checks."""

from __future__ import annotations

import pytest

from openhac.compiler.stackup import default_stackup, parse_kicad_stackup


def test_two_layer_default_is_kicads_and_tracks_see_the_far_plane():
    st = default_stackup(2)
    assert st.thickness_mm == pytest.approx(1.58)
    g = st.geometry("F.Cu")
    assert g["kind"] == "microstrip" and g["h_mm"] == pytest.approx(1.51) and g["refs"] == ["B.Cu"]
    assert "not from a fab" in st.source


def test_four_layer_outer_is_microstrip_over_the_prepreg_and_inner_is_stripline():
    st = default_stackup(4)
    assert st.copper == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    assert st.geometry("F.Cu")["h_mm"] == pytest.approx(0.2)
    g = st.geometry("In1.Cu")
    assert g["kind"] == "stripline" and g["refs"] == ["F.Cu", "In2.Cu"]
    # With only In1 declared a plane, the top layer references it and nothing else.
    assert st.geometry("F.Cu", planes={"In1.Cu"})["refs"] == ["In1.Cu"]


def test_kicad_block_round_trips():
    st = default_stackup(4)
    back = parse_kicad_stackup("(kicad_pcb (setup\n" + st.to_kicad() + "\n))")
    assert back is not None
    assert [(x.name, x.kind, x.thickness_mm, x.er) for x in back.layers] == \
        [(x.name, x.kind, x.thickness_mm, x.er) for x in st.layers]
    assert parse_kicad_stackup("(kicad_pcb (setup))") is None


def test_injection_writes_the_stackup_and_matching_thickness(tmp_path):
    from openhac.compiler.pcb_postprocess import inject_kicad_stackup

    pcb = tmp_path / "b.kicad_pcb"
    pcb.write_text('(kicad_pcb (version 20240108) (general (thickness 1.6)) (setup (pad_to_mask_clearance 0)))\n')
    inject_kicad_stackup(str(pcb), 4)
    text = pcb.read_text()
    assert '(layer "In2.Cu" (type "copper")' in text
    assert "(thickness 1.605)" in text  # general thickness now the stackup's
    st = parse_kicad_stackup(text)
    assert st is not None and st.thickness_mm == pytest.approx(1.605)


def test_declared_stackup_drives_impedance():
    from openhac.compiler.impedance import _substrate_from_board
    from openhac.core import Board

    b = Board(size_mm=None, layers=2)
    assert _substrate_from_board(b).h_mm == pytest.approx(1.51)  # was a hard-coded 0.2 mm
    b4 = Board(size_mm=None, layers=4)
    b4.declare_stackup([("F.Cu", 0.035), ("prepreg", 0.09, 3.9), ("In1.Cu", 0.0175), ("core", 1.3, 4.5),
                        ("In2.Cu", 0.0175), ("prepreg", 0.09, 3.9), ("B.Cu", 0.035)], source="fab sheet")
    sub = _substrate_from_board(b4)
    assert sub.h_mm == pytest.approx(0.09) and sub.er == pytest.approx(3.9)


def _pair_board(layers, size, **kw):
    from openhac.core import Board

    b = Board(size_mm=size, layers=layers)
    b.declare_diff_pair("P", "N", name="X", **kw)
    return b


def test_a_slow_pair_on_a_small_board_is_not_sized_for_impedance():
    from openhac.compiler.impedance import diff_pair_rules

    r = diff_pair_rules(_pair_board(2, (40, 30), zdiff=90.0, standard="usb2-fs"))[0]
    assert r["critical"] is False and "not critical" in r["notes"][0]


def test_a_fast_pair_is_sized_by_the_field_solver_for_its_stackup():
    from openhac.compiler.field2d import microstrip, solve
    from openhac.compiler.impedance import diff_pair_rules

    r2 = diff_pair_rules(_pair_board(2, (120, 90), zdiff=100.0, standard="100base-tx"))[0]
    assert r2["critical"] and r2["reachable"] and r2["zdiff_ohm"] == pytest.approx(100, abs=1.5)
    # independent check of the chosen size
    z = solve(microstrip(r2["width_mm"], 1.51, 0.035, 4.5, gap=r2["gap_mm"], n=2)).z_diff()
    assert z == pytest.approx(100, rel=0.03)
    r4 = diff_pair_rules(_pair_board(4, (120, 90), zdiff=100.0, standard="100base-tx"))[0]
    # 0.2 mm to the plane instead of 1.51 mm: narrower for the same impedance
    assert r4["width_mm"] < r2["width_mm"] - 0.1 and r4["zdiff_ohm"] == pytest.approx(100, abs=1.5)


def test_an_impractical_target_is_flagged_with_alternatives():
    from openhac.compiler.impedance import diff_pair_rules

    r = diff_pair_rules(_pair_board(2, (120, 90), zdiff=50.0, standard="usb2-hs"))[0]
    assert r.get("impractical")
    assert "4-layer" in r["notes"][-1] and "ground pour" in r["notes"][-1]


def test_unknown_standard_is_refused():
    with pytest.raises(ValueError):
        _pair_board(2, (40, 30), standard="usb3")
