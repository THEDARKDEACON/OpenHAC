"""SPS — physics-first SPICE sign-off gates."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from openhac.compiler.ngspice_runner import parse_ngspice_op_voltages
from openhac.compiler.spice_gen import generate_spice
from openhac.compiler.spice_models import (
    file_sha256,
    parse_model_record,
    parse_subckt_pin_count,
    reset_spice_model_registry_cache,
    verify_record_file,
)
from openhac.compiler.spice_nodes import assert_no_sanitization_collisions, spice_token
from openhac.core.base import OpenHaCError


def test_sps001_ground_is_node_zero():
    assert spice_token("GND") == "0"
    assert spice_token("VSS") == "0"
    assert spice_token("PGND") == "0"
    assert spice_token("AGND") != "0"


def test_sps004_leading_digit_and_collision():
    assert spice_token("3V3") == "N_3V3"
    with pytest.raises(OpenHaCError, match="SPS-004"):
        assert_no_sanitization_collisions(["A-B", "A_B"])


def test_sps001_generated_deck_uses_zero(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.number = num
            self.name = str(num)
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "R1"
            self.refdes = "R1"
            self.value = "1k"
            self.name = "R"
            self.fields = {}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    out = tmp_path / "gnd.cir"
    generate_spice(str(out), analysis_lines=[".op"])
    text = out.read_text(encoding="utf-8")
    assert " R1 N_3V3 0 1k" in f" {text}" or "R1 N_3V3 0 1k" in text
    assert not any(
        ln.split()[:1] == ["R1"] and "GND" in ln.split()[1:-1] for ln in text.splitlines()
    )


def test_sps003_pin_map_order(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, name, net):
            self.num = num
            self.number = num
            self.name = name
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "X"
            self.name = "IC"
            self.fields = {
                "Spice_Subckt": "FOO",
                "Spice_Kind": "physics",
                "Spice_Include": "unused.lib",
                "Spice_Pin_Map": json.dumps(
                    [
                        {"num": "2", "name": "B", "subckt_index": 1},
                        {"num": "1", "name": "A", "subckt_index": 2},
                    ]
                ),
            }
            self.pins = [
                _Pin("1", "A", _Net("NA")),
                _Pin("2", "B", _Net("NB")),
            ]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    out = tmp_path / "map.cir"
    generate_spice(str(out), analysis_lines=[".op"], signoff=False, allow_behavioral=True)
    text = out.read_text(encoding="utf-8")
    inst = [ln for ln in text.splitlines() if ln.startswith("XU1") or ln.startswith("U1")]
    assert inst
    # pin_map order: B then A
    assert "NB NA FOO" in inst[0]


def test_sps002_unconnected_pin_fails_signoff(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, name, net):
            self.num = num
            self.number = num
            self.name = name
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "X"
            self.name = "IC"
            self.fields = {
                "Spice_Subckt": "FOO",
                "Spice_Kind": "physics",
                "Spice_Include": str(tmp_path / "foo.lib"),
                "Spice_Pin_Map": json.dumps(
                    [
                        {"num": "1", "name": "A", "subckt_index": 1},
                        {"num": "2", "name": "B", "subckt_index": 2},
                    ]
                ),
            }
            self.pins = [_Pin("1", "A", _Net("NA"))]  # B missing

    (tmp_path / "foo.lib").write_text(".subckt FOO A B\n.ends\n", encoding="utf-8")

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-002"):
        generate_spice(str(tmp_path / "x.cir"), analysis_lines=[".op"], signoff=True, allow_behavioral=True)


def test_sps052_nc_pin_handoff_emits_unique_node(tmp_path, monkeypatch):
    """SPS-052: handoff NC terminals use NC_<ref>_<idx> + 1G to 0, not bare node 0."""

    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, name, net):
            self.num = num
            self.number = num
            self.name = name
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "X"
            self.name = "IC"
            self.fields = {
                "Spice_Subckt": "FOO",
                "Spice_Kind": "physics",
                "Spice_Include": str(tmp_path / "foo.lib"),
                "Spice_Pin_Map": json.dumps(
                    [
                        {"num": "1", "name": "A", "subckt_index": 1},
                        {"num": "2", "name": "B", "subckt_index": 2},
                    ]
                ),
            }
            self.pins = [_Pin("1", "A", _Net("NA"))]  # B missing

    (tmp_path / "foo.lib").write_text(".subckt FOO A B\n.ends\n", encoding="utf-8")

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    out = tmp_path / "nc.cir"
    generate_spice(str(out), analysis_lines=[".op"], signoff=False, allow_behavioral=True)
    text = out.read_text(encoding="utf-8")
    assert "NC_U1_2" in text
    assert re.search(r"^RNC_U1_2\s+NC_U1_2\s+0\s+1G\s*$", text, re.M)
    inst = [ln for ln in text.splitlines() if "FOO" in ln and not ln.startswith("*")]
    assert inst and "NC_U1_2" in inst[0]
    assert not re.search(r"^XU1\s+\S+\s+0\s+FOO", text, re.M)


def test_sps051_subckt_without_pin_map_fails_signoff(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "X"
            self.name = "IC"
            self.fields = {
                "Spice_Subckt": "FOO",
                "Spice_Kind": "physics",
                "Spice_Include": str(tmp_path / "foo.lib"),
            }
            self.pins = [_Pin("1", _Net("NA")), _Pin("2", _Net("NB"))]

    (tmp_path / "foo.lib").write_text(".subckt FOO A B\n.ends\n", encoding="utf-8")

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-051"):
        generate_spice(str(tmp_path / "x.cir"), analysis_lines=[".op"], signoff=True, allow_behavioral=True)


def test_sps059_fuse_default_refused_under_signoff(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "F1"
            self.refdes = "F1"
            self.value = "F_24V"
            self.name = "Fuse"
            self.fields = {}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-015"):
        generate_spice(str(tmp_path / "f.cir"), analysis_lines=[".op"], signoff=True)


def test_sps005_ic_without_model_fails_signoff(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "AMS1117"
            self.name = "AMS1117"
            self.fields = {"category": "Regulator"}
            self.pins = [_Pin("1", _Net("A")), _Pin("2", _Net("B"))]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-005"):
        generate_spice(str(tmp_path / "u.cir"), analysis_lines=[".op"], signoff=True)


def test_sps005_connector_omitted_not_jfet(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _R:
        def __init__(self):
            self.ref = "R1"
            self.refdes = "R1"
            self.value = "1k"
            self.name = "R"
            self.fields = {}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _J:
        def __init__(self):
            self.ref = "J1"
            self.refdes = "J1"
            self.value = "Conn_01x08"
            self.name = "Conn_01x08"
            self.fields = {"category": "connectors"}
            self.pins = [
                _Pin("1", _Net("AIN0")),
                _Pin("7", _Net("3V3")),
                _Pin("8", _Net("AGND")),
            ]

    class _Circuit:
        parts = [_R(), _J()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    out = tmp_path / "j.cir"
    generate_spice(
        str(out),
        analysis_lines=[".op"],
        signoff=True,
        rails={"3V3": 3.3},
        ground_net_names=["GND", "AGND"],
    )
    text = out.read_text(encoding="utf-8")
    assert any("skipped J1: connector/mechanical" in ln for ln in text.splitlines())
    assert not re.search(r"^J1\s+", text, re.M)
    assert re.search(r"^R1\s+", text, re.M)


def test_sps043_digital_core_omitted_under_signoff(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _R:
        def __init__(self):
            self.ref = "R1"
            self.refdes = "R1"
            self.value = "1k"
            self.name = "R"
            self.fields = {}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _U:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "ESP32_S3"
            self.name = "ESP32_S3"
            self.fields = {"category": "MCU"}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _Circuit:
        parts = [_R(), _U()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    out = tmp_path / "mcu.cir"
    generate_spice(str(out), analysis_lines=[".op"], signoff=True, rails={"3V3": 3.3})
    text = out.read_text(encoding="utf-8")
    assert any("skipped U1: digital core" in ln for ln in text.splitlines())
    assert not re.search(r"^U1\s+", text, re.M)
    assert re.search(r"^R1\s+", text, re.M)


def test_sps043_island_omits_out_of_scope_analog(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _R:
        def __init__(self):
            self.ref = "R1"
            self.refdes = "R1"
            self.value = "1k"
            self.name = "R"
            self.fields = {"OpenHaC_Module": "LdoCaps"}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _Ldo:
        def __init__(self):
            self.ref = "U2"
            self.refdes = "U2"
            self.value = "AMS1117"
            self.name = "AMS1117"
            self.fields = {"category": "Regulator", "OpenHaC_Module": "Ldo3V3"}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _Circuit:
        parts = [_R(), _Ldo()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    out = tmp_path / "island.cir"
    generate_spice(
        str(out),
        analysis_lines=[".op"],
        signoff=True,
        rails={"3V3": 3.3},
        island_names=frozenset({"LdoCaps"}),
    )
    text = out.read_text(encoding="utf-8")
    assert re.search(r"^R1\s+", text, re.M)
    assert any("skipped U2: outside spice island" in ln for ln in text.splitlines())
    assert not re.search(r"^U2\s+", text, re.M)


def test_sps043_island_still_fails_unmodeled_analog(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _Ldo:
        def __init__(self):
            self.ref = "U2"
            self.refdes = "U2"
            self.value = "AMS1117"
            self.name = "AMS1117"
            self.fields = {"category": "Regulator", "OpenHaC_Module": "Ldo3V3"}
            self.pins = [_Pin("1", _Net("VIN")), _Pin("2", _Net("GND"))]

    class _Circuit:
        parts = [_Ldo()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-005"):
        generate_spice(
            str(tmp_path / "ldo.cir"),
            analysis_lines=[".op"],
            signoff=True,
            island_names=frozenset({"Ldo3V3"}),
        )


def test_sps044_coverage_rows_and_ldo_not_digital():
    from types import SimpleNamespace

    from openhac.compiler.spice_models import collect_spice_coverage, is_digital_core_part

    ldo = SimpleNamespace(
        refdes="U2",
        ref="U2",
        value="AMS1117",
        name="AMS1117",
        fields={"category": "Regulator", "OpenHaC_Module": "Ldo3V3"},
        footprint="",
    )
    mcu = SimpleNamespace(
        refdes="U1",
        ref="U1",
        value="ESP32_S3",
        name="ESP32_S3",
        fields={"category": "MCU", "OpenHaC_Module": "Compute"},
        footprint="",
    )
    r = SimpleNamespace(
        refdes="R1",
        ref="R1",
        value="1k",
        name="R",
        fields={"OpenHaC_Module": "LdoCaps"},
        footprint="",
    )
    assert is_digital_core_part(ldo) is False
    assert is_digital_core_part(mcu) is True
    rows = collect_spice_coverage([r, ldo, mcu], island_names=frozenset({"LdoCaps", "Ldo3V3"}))
    by_ref = {x["ref"]: x for x in rows}
    assert by_ref["R1"]["status"] == "primitive"
    assert by_ref["U2"]["status"] == "unmodeled"
    assert by_ref["U1"]["status"] == "omitted"
    assert by_ref["U1"]["reason"] == "digital_core"


def test_is_omitted_spice_part_header():
    from types import SimpleNamespace

    from openhac.compiler.spice_models import is_omitted_spice_part

    j = SimpleNamespace(refdes="J1", ref="J1", value="Conn_01x08", name="J", fields={}, footprint="")
    u = SimpleNamespace(refdes="U1", ref="U1", value="ESP32", name="U", fields={}, footprint="")
    assert is_omitted_spice_part(j) is True
    assert is_omitted_spice_part(u) is False


def test_sps010_registry_schema():
    with pytest.raises(OpenHaCError, match="SPS-010"):
        parse_model_record({"generic_name": "X"})  # missing kind
    rec = parse_model_record(
        {
            "generic_name": "NMOS_L1",
            "kind": "physics",
            "include": "nmos_l1.cir",
            "subckt": "NMOS_L1",
            "pin_map": [
                {"name": "D", "num": "1", "subckt_index": 1},
                {"name": "G", "num": "2", "subckt_index": 2},
                {"name": "S", "num": "3", "subckt_index": 3},
            ],
            "physics_checks": [
                {
                    "name": "t",
                    "rails": {"G": 3},
                    "probe": "S",
                    "vmin": 0,
                    "vmax": 5,
                    "temp_c": 27,
                }
            ],
        }
    )
    assert rec.kind == "physics"
    assert len(rec.pin_map) == 3


def test_sps011_checksum_mismatch(tmp_path):
    lib = tmp_path / "v.lib"
    lib.write_text(".subckt FOO A B\n.ends\n", encoding="utf-8")
    rec = parse_model_record(
        {
            "mpn": "X",
            "kind": "vendor",
            "include": str(lib),
            "subckt": "FOO",
            "sha256": "0" * 64,
            "pin_map": [
                {"name": "A", "num": "1", "subckt_index": 1},
                {"name": "B", "num": "2", "subckt_index": 2},
            ],
            "physics_checks": [
                {"name": "t", "rails": {}, "probe": "A", "vmin": 0, "vmax": 1, "temp_c": 27}
            ],
        }
    )
    with pytest.raises(OpenHaCError, match="SPS-011"):
        verify_record_file(rec, signoff=True)


def test_sps014_missing_file_signoff(tmp_path):
    rec = parse_model_record(
        {
            "mpn": "X",
            "kind": "physics",
            "include": str(tmp_path / "nope.lib"),
            "subckt": "FOO",
            "pin_map": [
                {"name": "A", "num": "1", "subckt_index": 1},
                {"name": "B", "num": "2", "subckt_index": 2},
            ],
            "physics_checks": [
                {"name": "t", "rails": {}, "probe": "A", "vmin": 0, "vmax": 1, "temp_c": 27}
            ],
        }
    )
    with pytest.raises(OpenHaCError, match="SPS-014"):
        verify_record_file(rec, signoff=True)


def test_sps018_subckt_arity():
    text = ".subckt FOO A B C\n.ends\n"
    assert parse_subckt_pin_count(text, "FOO") == 3


def test_sps021_missing_v1_fails_signoff(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "R1"
            self.refdes = "R1"
            self.value = "1k"
            self.name = "R"
            self.fields = {}
            self.pins = [_Pin("1", _Net("3V3")), _Pin("2", _Net("GND"))]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-021"):
        generate_spice(
            str(tmp_path / "dc.cir"),
            analysis_lines=[".dc V1 0 5 0.1"],
            signoff=True,
            rails={"3V3": 3.3},
        )


def test_sps032_parse_op_numbers():
    txt = "v(n_3v3) = 3.300000e+00\nv(0) = 0.000000e+00\n"
    d = parse_ngspice_op_voltages(txt)
    assert d["n_3v3"] == pytest.approx(3.3)


def test_sps017_behavioral_refused(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, name, net):
            self.num = num
            self.number = num
            self.name = name
            self.net = net

    lib = tmp_path / "ldo.cir"
    lib.write_text(".subckt LDO_BEH VIN GND EN VOUT\nE1 VOUT GND VALUE={3.3}\n.ends\n", encoding="utf-8")

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "LDO"
            self.name = "LDO"
            self.fields = {
                "Spice_Subckt": "LDO_BEH",
                "Spice_Kind": "behavioral",
                "Spice_Include": str(lib),
                "Spice_Pin_Map": json.dumps(
                    [
                        {"name": "VIN", "num": "1", "subckt_index": 1},
                        {"name": "GND", "num": "2", "subckt_index": 2},
                        {"name": "EN", "num": "3", "subckt_index": 3},
                        {"name": "VOUT", "num": "4", "subckt_index": 4},
                    ]
                ),
            }
            g = _Net("GND")
            self.pins = [
                _Pin("1", "VIN", _Net("VIN")),
                _Pin("2", "GND", g),
                _Pin("3", "EN", _Net("VIN")),
                _Pin("4", "VOUT", _Net("VOUT")),
            ]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    with pytest.raises(OpenHaCError, match="SPS-017"):
        generate_spice(str(tmp_path / "b.cir"), analysis_lines=[".op"], signoff=True, allow_behavioral=False)


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_sps033_generated_divider_op(tmp_path, monkeypatch):
    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, net):
            self.num = num
            self.number = num
            self.name = str(num)
            self.net = net

    mid, vcc, gnd = _Net("MID"), _Net("3V3"), _Net("GND")

    class _R:
        def __init__(self, ref, p1, p2, val):
            self.ref = ref
            self.refdes = ref
            self.value = val
            self.name = "R"
            self.fields = {}
            self.pins = [_Pin("1", p1), _Pin("2", p2)]

    class _Circuit:
        parts = [_R("R1", vcc, mid, "1k"), _R("R2", mid, gnd, "1k")]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    cir = tmp_path / "div.cir"
    generate_spice(
        str(cir),
        analysis_lines=[".op"],
        signoff=True,
        rails={"3V3": 3.3},
        probes=[{"net": "MID", "vmin": 1.5, "vmax": 1.8}],
    )
    from openhac.compiler.ngspice_runner import run_ngspice_headless
    from openhac.compiler.spice_physics import assert_probe_window

    log = Path(run_ngspice_headless(cir, log_path=tmp_path / "div.log"))
    volts = parse_ngspice_op_voltages(log.read_text(encoding="utf-8", errors="replace"))
    assert_probe_window(volts, "MID", 1.5, 1.8)
    text = cir.read_text(encoding="utf-8")
    assert "TNOM=27" in text
    assert " 0 " in text or text.find(" 0\n") or " 0 DC" in text


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_sps016_physics_mosfet_bench(tmp_path):
    from openhac.compiler.spice_models import load_spice_model_registry
    from openhac.compiler.spice_physics import run_record_physics_checks

    reset_spice_model_registry_cache()
    recs = [r for r in load_spice_model_registry() if r.generic_name == "NMOS_L1"]
    assert recs
    results = run_record_physics_checks(recs[0], work_dir=tmp_path)
    assert results and results[0]["passed"]


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")
def test_sps034_tmp_vendor_lib_bench(tmp_path, monkeypatch):
    lib = tmp_path / "vendor.lib"
    lib.write_text(
        "\n".join(
            [
                ".subckt VREG VIN GND VOUT",
                "E1 VOUT GND VALUE={3.3}",
                ".ends",
                "",
            ]
        ),
        encoding="utf-8",
    )
    digest = file_sha256(lib)
    rec = parse_model_record(
        {
            "mpn": "FAKE-LDO",
            "kind": "vendor",
            "include": str(lib),
            "subckt": "VREG",
            "sha256": digest,
            "license": "LicenseRef-Test",
            "pin_map": [
                {"name": "VIN", "num": "1", "subckt_index": 1},
                {"name": "GND", "num": "2", "subckt_index": 2},
                {"name": "VOUT", "num": "3", "subckt_index": 3},
            ],
            "physics_checks": [
                {
                    "name": "vout",
                    "analysis": ".op",
                    "rails": {"VIN": 5.0},
                    "load_ohm": 330,
                    "probe": "VOUT",
                    "vmin": 3.2,
                    "vmax": 3.4,
                    "temp_c": 27,
                }
            ],
        }
    )
    verify_record_file(rec, signoff=True)
    from openhac.compiler.spice_physics import run_record_physics_checks

    out = run_record_physics_checks(rec, work_dir=tmp_path)
    assert out[0]["passed"]


def test_sps034_require_vendor_dir_fails(monkeypatch):
    monkeypatch.delenv("OPENHAC_SPICE_VENDOR_DIR", raising=False)
    from openhac.core.board import Board
    from openhac.core.base import OpenHaCError as E

    b = Board(size_mm=(10.0, 10.0), quality_gates={})
    with pytest.raises(E, match="SPS-034"):
        b.simulate("x", spice_signoff=True, require_vendor_models=True, run_ngspice=False)


def test_sps053_vendor_bench_requires_vendor_dir_signoff(tmp_path, monkeypatch):
    """SPS-053: sign-off raises when a vendor model bench needs OPENHAC_SPICE_VENDOR_DIR."""
    monkeypatch.delenv("OPENHAC_SPICE_VENDOR_DIR", raising=False)
    monkeypatch.setattr("openhac.compiler.spice_models.vendor_dir", lambda: None)

    lib = tmp_path / "v.lib"
    lib.write_text(".subckt FOO A B\nR1 A B 1k\n.ends\n", encoding="utf-8")
    digest = file_sha256(lib)

    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, name, net):
            self.num = num
            self.number = num
            self.name = name
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "VEND_X"
            self.name = "IC"
            self.fields = {
                "Spice_Subckt": "FOO",
                "Spice_Kind": "vendor",
                "Spice_Include": str(lib),
                "Spice_Model_Sha256": digest,
                "Spice_Pin_Map": json.dumps(
                    [
                        {"num": "1", "name": "A", "subckt_index": 1},
                        {"num": "2", "name": "B", "subckt_index": 2},
                    ]
                ),
                "MPN": "VEND_X",
            }
            self.pins = [
                _Pin("1", "A", _Net("3V3")),
                _Pin("2", "B", _Net("GND")),
            ]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    monkeypatch.setattr(
        "openhac.compiler.ngspice_runner.run_ngspice_headless",
        lambda cir, log_path=None, **kw: str(tmp_path / "fake.ngspice.log"),
    )
    (tmp_path / "fake.ngspice.log").write_text("ngspice fake\n", encoding="utf-8")
    monkeypatch.setattr(
        "openhac.compiler.ngspice_runner.parse_ngspice_op_voltages",
        lambda text: {"3V3": 3.3},
    )

    from openhac.core.board import Board

    board = Board(size_mm=(10.0, 10.0))
    board.declare_spice_rail("3V3", 3.3)
    with pytest.raises(OpenHaCError, match="SPS-053"):
        board.simulate(
            "vend",
            spice_signoff=True,
            output_dir=tmp_path,
            allow_behavioral_spice_models=True,
            run_model_benches=True,
        )


def test_sps053_vendor_bench_skipped_in_handoff(tmp_path, monkeypatch):
    """SPS-053: handoff audits a skip when vendor dir is unset."""
    monkeypatch.delenv("OPENHAC_SPICE_VENDOR_DIR", raising=False)

    lib = tmp_path / "v.lib"
    lib.write_text(".subckt FOO A B\nR1 A B 1k\n.ends\n", encoding="utf-8")
    digest = file_sha256(lib)

    class _Net:
        def __init__(self, name: str):
            self.name = name

    class _Pin:
        def __init__(self, num, name, net):
            self.num = num
            self.number = num
            self.name = name
            self.net = net

    class _Part:
        def __init__(self):
            self.ref = "U1"
            self.refdes = "U1"
            self.value = "VEND_Y"
            self.name = "IC"
            self.fields = {
                "Spice_Subckt": "FOO",
                "Spice_Kind": "vendor",
                "Spice_Include": str(lib),
                "Spice_Model_Sha256": digest,
                "Spice_Pin_Map": json.dumps(
                    [
                        {"num": "1", "name": "A", "subckt_index": 1},
                        {"num": "2", "name": "B", "subckt_index": 2},
                    ]
                ),
                "MPN": "VEND_Y",
            }
            self.pins = [
                _Pin("1", "A", _Net("3V3")),
                _Pin("2", "B", _Net("GND")),
            ]

    class _Circuit:
        parts = [_Part()]

    monkeypatch.setattr("openhac.compiler.spice_gen.get_default_circuit", lambda: _Circuit())
    monkeypatch.setattr("openhac.compiler.spice_models.vendor_dir", lambda: None)

    from openhac.core.board import Board

    board = Board(size_mm=(10.0, 10.0))
    board.declare_spice_rail("3V3", 3.3)
    board.simulate(
        "vend_h",
        spice_signoff=False,
        output_dir=tmp_path,
        run_ngspice=False,
        run_model_benches=True,
        allow_behavioral_spice_models=True,
    )
    audit = getattr(board, "_spice_signoff_audit", None) or {}
    skipped = audit.get("skipped_benches") or [
        b for b in (audit.get("benches") or []) if b.get("skipped") or b.get("code") == "SPS-053"
    ]
    assert skipped
    assert any(r.get("code") == "SPS-053" for r in skipped)


def test_sps044_failed_signoff_writes_coverage_audit(tmp_path, monkeypatch):
    import json

    import openhac.core  # noqa: F401
    from skidl import Net, Part

    from openhac.core.board import Board

    vcc, gnd = Net("3V3"), Net("GND")
    Part("power", "PWR_FLAG")[1] += vcc
    Part("power", "PWR_FLAG")[1] += gnd
    u = Part("Device", "R", value="AMS1117", ref="U2")
    u[1] += vcc
    u[2] += gnd
    u.fields["category"] = "Regulator"

    board = Board(size_mm=(10.0, 10.0))
    board.declare_spice_rail("3V3", 3.3)
    with pytest.raises(OpenHaCError, match="SPS-005"):
        board.simulate("covfail", spice_signoff=True, output_dir=tmp_path, run_ngspice=False)
    audit = json.loads((tmp_path / "covfail.openhac-spice-signoff-audit.json").read_text(encoding="utf-8"))
    assert audit["passed"] is False
    rows = {r["ref"]: r for r in audit["coverage"]}
    assert rows["U2"]["status"] == "unmodeled"


def test_declare_spice_island_names():
    from openhac.core.board import Board
    from openhac.core.base import Module

    b = Board(size_mm=(10.0, 10.0))
    m = Module("Ldo3V3")
    b.add_module(m)
    b.declare_spice_island(m, "LdoCaps")
    names = b._expanded_spice_island_names(["LdoCaps"])
    assert names is not None
    assert "Ldo3V3" in names
    assert "LdoCaps" in names
