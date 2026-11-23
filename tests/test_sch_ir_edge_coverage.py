"""T-001: every IR pin-to-pin edge appears in the exported schematic wire/label graph."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import pytest

from openhac.compiler.kicad_sym_pinpos import EmptySymbolPinResolver
from openhac.compiler.schematic_gen import (
    _pin_world_xy,
    generate_schematic,
    parse_kicad_sch_net_labels,
    parse_kicad_sch_wire_segments,
    schematic_geometry,
    schematic_wire_endpoint_pairs,
)
from openhac.core.board import Board
from openhac.core.circuit import default_circuit, reset_default_circuit
from openhac.core.net import Net
from openhac.core.part import Part, Pin
from openhac.schematic.util import iter_pins


def _pt_key(x: float, y: float) -> tuple[int, int]:
    return (int(round(x * 1_000_000.0)), int(round(y * 1_000_000.0)))


def _resistor(ref: str, value: str) -> Part:
    return Part(
        ref,
        "Resistor_SMD:R_0603_1608Metric",
        {"kicad_symbol": "Device:R"},
        [Pin("1", "1", "passive"), Pin("2", "2", "passive")],
        value=value,
    )


def _exported_pin_components(text: str, circuit) -> set[frozenset[tuple[str, str]]]:
    resolver = EmptySymbolPinResolver()
    geom = schematic_geometry(circuit, symbol_resolver=resolver)
    placements = geom["part_placements"]
    pt_to_pin: dict[tuple[int, int], tuple[str, str]] = {}
    for part, (px, py) in placements.items():
        ref = str(getattr(part, "ref", "") or "?")
        for pin in iter_pins(part):
            x, y, _rot = _pin_world_xy(pin, part, (px, py), resolver)
            pt_to_pin[_pt_key(x, y)] = (ref, str(getattr(pin, "num", "?")))

    adj: dict[tuple[int, int], set[tuple[int, int]]] = defaultdict(set)
    for x1, y1, x2, y2 in parse_kicad_sch_wire_segments(text):
        p1, p2 = _pt_key(x1, y1), _pt_key(x2, y2)
        adj[p1].add(p2)
        adj[p2].add(p1)
    labels_by_name: dict[str, list[tuple[int, int]]] = defaultdict(list)
    for name, lx, ly in parse_kicad_sch_net_labels(text):
        labels_by_name[name].append(_pt_key(lx, ly))
    for pts in labels_by_name.values():
        for i in range(len(pts) - 1):
            adj[pts[i]].add(pts[i + 1])
            adj[pts[i + 1]].add(pts[i])

    seen: set[tuple[int, int]] = set()
    got: set[frozenset[tuple[str, str]]] = set()
    for node in adj:
        if node in seen:
            continue
        comp: set[tuple[int, int]] = set()
        q = [node]
        while q:
            curr = q.pop()
            if curr in comp:
                continue
            comp.add(curr)
            seen.add(curr)
            q.extend(adj[curr])
        pins = frozenset(pt_to_pin[pt] for pt in comp if pt in pt_to_pin)
        if len(pins) > 1:
            got.add(pins)
    return got


def test_series_resistor_chain_exports_all_ir_edges(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    reset_default_circuit()
    n1, n2, n3 = Net("N1"), Net("N2"), Net("N3")
    r1, r2, r3, r4 = _resistor("R1", "1k"), _resistor("R2", "2k"), _resistor("R3", "3k"), _resistor("R4", "4k")
    for p in (r1, r2, r3, r4):
        default_circuit.add_part(p)
    r1["1"] += n1
    r2["1"] += n1
    r2["2"] += n2
    r3["1"] += n2
    r3["2"] += n3
    r4["1"] += n3

    out = tmp_path / "chain.kicad_sch"
    generate_schematic(str(out), Board((20, 20)), circuit=default_circuit)
    text = out.read_text(encoding="utf-8")

    expected = set()
    exp_adj: dict[tuple[str, str], set[tuple[str, str]]] = defaultdict(set)
    for edge in schematic_wire_endpoint_pairs(default_circuit):
        el = list(edge)
        if len(el) == 2:
            u, v = el
            exp_adj[u].add(v)
            exp_adj[v].add(u)
    seen: set[tuple[str, str]] = set()
    for node in exp_adj:
        if node in seen:
            continue
        comp: set[tuple[str, str]] = set()
        q = [node]
        while q:
            curr = q.pop()
            if curr in comp:
                continue
            comp.add(curr)
            seen.add(curr)
            q.extend(exp_adj[curr])
        if len(comp) > 1:
            expected.add(frozenset(comp))

    assert _exported_pin_components(text, default_circuit) == expected


@pytest.mark.parametrize(
    "example_stem",
    [
        pytest.param("fab_golden_resistor_bridge", id="fab_golden"),
    ],
)
def test_example_ir_edges_covered(example_stem: str, tmp_path: Path, monkeypatch) -> None:
    """Smoke: small golden example IR edges survive schematic emit."""
    monkeypatch.setenv("OPENHAC_SCHEMATIC_STUB_ONLY", "1")
    monkeypatch.setenv("OPENHAC_NO_NETWORK", "1")
    reset_default_circuit()
    # Minimal stand-in matching fab_golden topology (2 resistors).
    n = Net("NET")
    r1, r2 = _resistor("R1", "10k"), _resistor("R2", "10k")
    default_circuit.add_part(r1)
    default_circuit.add_part(r2)
    r1["1"] += n
    r2["1"] += n
    out = tmp_path / f"{example_stem}.kicad_sch"
    generate_schematic(str(out), Board((10, 10)), circuit=default_circuit)
    text = out.read_text(encoding="utf-8")
    got = _exported_pin_components(text, default_circuit)
    assert frozenset({("R1", "1"), ("R2", "1")}) in got
