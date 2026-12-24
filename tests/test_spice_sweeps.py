"""SPS-056: temperature and Monte Carlo sweeps of a simulate deck."""

import shutil

import pytest

from openhac.compiler.spice_sweeps import (
    deck_probes,
    deck_without_control,
    parse_spice_value,
    run_monte_carlo,
    run_temp_sweep,
    scale_passives,
)

needs_ngspice = pytest.mark.skipif(shutil.which("ngspice") is None, reason="ngspice not installed")

DIODE = """diode
.options TEMP=27.0 TNOM=27.0
V1 a 0 DC 3.3
R1 a k 1k
D1 k 0 DD
.model DD D
.op
.control
run
print v(k)
quit
.endc
.end
"""

DIVIDER = """divider
.subckt OH_PART P1 P2
RINT P1 P2 1k
.ends OH_PART
V1 top 0 DC 10
R1 top mid 10k
R2 mid 0 10k
RHIZ_U1_3 mid 0 1G
XU1 top 0 OH_PART
.op
.control
run
print v(mid)
quit
.endc
.end
"""


@pytest.mark.parametrize("tok,val", [("4.7k", 4700.0), ("100n", 1e-7), ("1meg", 1e6), ("10u", 1e-5),
                                     ("120", 120.0), ("1G", 1e9), ("2.2pF", 2.2e-12), ("1e3", 1000.0)])
def test_parse_spice_value(tok, val):
    assert parse_spice_value(tok) == pytest.approx(val)


def test_parse_spice_value_refuses_expressions_and_models():
    assert parse_spice_value("{rval}") is None and parse_spice_value("DDEFAULT") is None


def test_probes_and_control_strip():
    assert deck_probes(DIVIDER) == ["mid"]
    bare = deck_without_control(DIVIDER)
    assert ".control" not in bare and ".endc" not in bare and not bare.rstrip().endswith(".end")
    assert ".ends OH_PART" in bare  # a subcircuit end is not the deck's end


def test_scale_passives_draws_top_level_parts_only():
    deck, n = scale_passives(DIVIDER, tol_frac=0.05, seed=3)
    assert n == 2  # R1, R2; not RINT inside the subcircuit, not the 1 GOhm pin holder
    assert "RINT P1 P2 1k" in deck and "RHIZ_U1_3 mid 0 1G" in deck
    vals = [parse_spice_value(ln.split()[3]) for ln in deck.splitlines() if ln.startswith(("R1 ", "R2 "))]
    assert all(9500 <= v <= 10500 for v in vals) and vals[0] != vals[1]
    assert scale_passives(DIVIDER, tol_frac=0.05, seed=3) == (deck, n)  # same seed, same draw


@needs_ngspice
def test_temp_sweep_moves_a_diode(tmp_path):
    cir = tmp_path / "d.cir"
    cir.write_text(DIODE)
    r = run_temp_sweep(cir, [-40, 25, 85])
    vk = [r["by_temp"][t]["k"] for t in ("-40.0", "25.0", "85.0")]
    assert vk[0] > vk[1] > vk[2]  # about -2 mV/C
    assert 0.15 < vk[0] - vk[2] < 0.35


@needs_ngspice
def test_monte_carlo_spreads_a_divider_and_repeats(tmp_path):
    cir = tmp_path / "v.cir"
    cir.write_text(DIVIDER)
    r = run_monte_carlo(cir, 12, tol_frac=0.05, seed=7)
    st = r["probe_stats"]["mid"]
    assert not r["failed_runs"] and r["parts_drawn"] == 2
    assert 4.75 <= st["min"] < st["max"] <= 5.25 and st["std"] > 0
    assert run_monte_carlo(cir, 12, tol_frac=0.05, seed=7)["by_run"] == r["by_run"]


@needs_ngspice
def test_monte_carlo_zero_tolerance_has_no_spread(tmp_path):
    """Counter-case: the spread comes from the draws, not from the solver."""
    cir = tmp_path / "v.cir"
    cir.write_text(DIVIDER)
    st = run_monte_carlo(cir, 5, tol_frac=0.0)["probe_stats"]["mid"]
    assert st["std"] == 0 and st["min"] == pytest.approx(5.0, rel=1e-4)  # 1 GOhm pin holder in parallel


def test_deck_without_probes_is_refused(tmp_path):
    cir = tmp_path / "n.cir"
    cir.write_text("x\nV1 a 0 DC 1\nR1 a 0 1k\n.op\n.end\n")
    with pytest.raises(ValueError, match="no probe nets"):
        run_temp_sweep(cir, [25])
