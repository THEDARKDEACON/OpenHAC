"""CircuitIR as the single source for ERC, netlist, BOM and PCB parity; per-context state."""

from __future__ import annotations

import csv
import json

import pytest

from openhac.compiler.compile_pipeline import COMPILE_PIPELINE_PHASE_NAMES
from openhac.compiler.elaborator import elaborate
from openhac.compiler.ir_erc import pin_type_findings, voltage_safety_violations
from openhac.core.base import Component
from openhac.core.circuit import DesignContext
from openhac.core.net import NC, Net


def _part(name, pins, **fields):
    data = {
        "generic_name": name,
        "mpn": name,
        "category": "ic",
        "kicad_symbol": "Device:R",
        "kicad_footprint": "Resistor_SMD:R_0603_1608Metric",
        "pinout_json": json.dumps([{"num": n, "name": nm, "type": t} for n, (nm, t) in pins.items()]),
        **fields,
    }
    return Component(name, comp_data=data, pins=pins)


def test_pipeline_elaborates_once_before_consumers():
    names = list(COMPILE_PIPELINE_PHASE_NAMES)
    i = names.index("phase_elaborate")
    for consumer in ("phase_erc_drc", "phase_netlist_bom", "phase_pcb_parity"):
        assert names.index(consumer) > i, consumer


def test_ir_erc_flags_driver_contention_but_ignores_pwr_flag():
    with DesignContext() as ctx:
        a = _part("DRV_A", {"1": ("OUT", "output")})
        b = _part("DRV_B", {"1": ("OUT", "output")})
        flag = Component("PWR_FLAG", pins={"1": ("pwr", "power_out")})
        n = Net("BUS")
        a["1"] += n
        b["1"] += n
        flag["1"] += n
        found = pin_type_findings(elaborate(ctx.circuit))
    assert len(found.contention) == 1 and "BUS" in found.contention[0]
    assert "PWR_FLAG" not in found.contention[0]
    assert not any("CRITICAL SHORT" in m for m in found.other)


def test_catalog_voltage_rating_now_reaches_erc003():
    """The rating half of ERC-003 read _comp_data from the Part and never fired."""
    with DesignContext() as ctx:
        cap = _part("CAP_6V3", {"1": ("1", "passive"), "2": ("2", "passive")}, voltage_rating=6.3)
        assert cap.part.fields["Voltage_Rating"] == "6.3"
        cap["1"] += Net("12V")
        cap["2"] += Net("GND")
        msgs = voltage_safety_violations(elaborate(ctx.circuit), {})
    assert any("rating of 6.3V" in m for m in msgs)


def test_netlist_and_bom_list_the_same_parts(tmp_path):
    from openhac.compiler.netlist_gen import generate_logic_and_bom

    with DesignContext() as ctx:
        r = _part("R_X", {"1": ("1", "passive"), "2": ("2", "passive")})
        flag = Component("PWR_FLAG", pins={"1": ("pwr", "power_out")})
        vcc = Net("VCC")
        r["1"] += vcc
        flag["1"] += vcc
        cir = elaborate(ctx.circuit)
        net, bom = tmp_path / "x.net", tmp_path / "x.csv"
        generate_logic_and_bom(str(net), bom_path=str(bom), cir=cir)
    bom_refs = {row["Reference"] for row in csv.DictReader(bom.open())}
    assert bom_refs == set(cir.physical_components()) == {r.part.refdes}
    assert f'ref="{r.part.refdes}"' in net.read_text()


def test_design_contexts_do_not_share_net_names_or_nc_pins():
    from openhac.core.part import Pin

    with DesignContext():
        first = Net()
        pin = Pin("1", "x")
        pin += NC
        assert pin in NC.pins
    with DesignContext():
        second = Net()
        assert NC.pins == []
    assert first.name == second.name == "_1"


@pytest.mark.parametrize("n_threads", [8])
def test_part_ids_unique_across_threads(n_threads):
    import threading

    from openhac.core.part import Part

    ids: list[int] = []

    def make():
        for _ in range(2000):
            ids.append(Part("R", "", {}, [])._part_id)

    threads = [threading.Thread(target=make) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(ids) == len(set(ids))
