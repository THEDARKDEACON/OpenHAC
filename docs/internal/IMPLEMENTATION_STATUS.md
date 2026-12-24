# Implementation status (OpenHaC)

Live status of open work. Specs: [LEVEL4_READINESS_SPEC.md](./LEVEL4_READINESS_SPEC.md) (**L4-***, active) and [COMPONENT_AGNOSTIC_SPEC.md](./COMPONENT_AGNOSTIC_SPEC.md) (**UNF-***, open). Every closed table (Phase-1, Phase-2, SSO, SPS, LIVE, CAT, workflow gates, PRO, ABC, the Sep 2026 job spec) is in [IMPLEMENTATION_HISTORY.md](./IMPLEMENTATION_HISTORY.md); see [Closed tables](#closed-tables-history). Update this file when you close spec items.

---

## Level-4 readiness (L4-*, Nov 2026)

Normative backlog: [LEVEL4_READINESS_SPEC.md](./LEVEL4_READINESS_SPEC.md). Takes every area to Level 4 (an EE can trust the output with spot checks), one envelope at a time: **E0 first**, then **E1**, then **E2**, each behind a stage gate. Measured by independent verification, a seeded-defect corpus, and multi-seed ranges. Routing decision: **hybrid** (deterministic pre-routing of planes, fanout, decoupling and critical nets; seeded FreeRouting for leftovers; placement feedback). Spec landed 23 Nov 2026 from the hands-off audit. Track per phase; the per-item tables live in the spec.

**Active envelope:** E0. E1 and E2 are not started.

| Phase (E0) | Areas | Status |
|-------|-------|--------|
| **0a — Minimal stop** | RTE-000, MEA-007, VER-008 (benchmark), VER-006 + PCK-002 (placement constraints), MEA-008 | **Done in tree, uncommitted** (23 Nov 2026); CI baseline still to be recorded on the CI image |
| **0 — Stop false passes** | 0a, then MEA-003, PRT-002, ROB-004, VER-008 (compile outputs), STD-002 warning | Open |
| **1 — Measure** | MEA, VER-001…004/007/010, REP-001/002/005, RTE-001/008/015 | Open |
| **2 — Data** | NET, PRT, ASM-001…004/007, STD-001…004 | Open |
| **3 — Intent and DFx** | INT, DFT, MEC, PCK, SCM, KRT | Open |
| **4 — Physical** | PLA, RTE-002…007/009…013, ASM-005, REP-004/006 | Open |
| **5 — Simulation** | ANA | Open |
| **Continuous** | ROB, CHG, VER-005/009, STD-005…008 | Open |

| Stage | Status |
|-------|--------|
| **E0** | Open (active) |
| **E1** | Not started (gate: E0 at Level 4 for 2 releases and ≥ 30 days) |
| **E2** | Not started (gate: E1 at Level 4, E0 still at Level 4) |

**Open in this batch:** 128 (56 P0, 61 P1, 11 P2; L4-REP-006 raised to P0 because REP-002 depends on it). Phase 0a closes 6 of them once committed.

**Scope, programmability and fabrication-mode benchmark (13 Dec 2026, uncommitted):**

| ID | Change | Evidence |
|----|--------|----------|
| L4-MEA-001 | `openhac/envelope/e0..e2.json`, `openhac/compiler/envelope.py`; `phase_envelope_design` and `phase_envelope_layout`. Open: single-ended signal speed is not measured; substrate is not checked | `tests/test_envelope.py` |
| L4-STD-006 | Voltage limit, mains parts and undeclared supply voltages refuse fabrication. Mains reached through a plain terminal block is only seen if its voltage is declared | `test_mains_part_is_refused_whatever_voltage_is_declared`, `test_power_net_without_a_voltage_is_unknown_not_safe` |
| L4-INT-002 | `openhac/compiler/programmability.py`, `openhac/database/programming.json` | `tests/test_programmability.py` |
| L4-PLA-007 | `openhac/compiler/silk_labels.py` | `tests/test_silk_labels.py` |
| L4-MEA-002 (part) | Benchmark compiles for fabrication; `uno_r3` and `rp2040_minimal` are out-of-envelope fixtures (one more needed) | `tests/test_benchmark_states.py` |

**Seeded faults and independent re-checks (24 Dec 2026, uncommitted):**

| ID | Change | Evidence |
|----|--------|----------|
| L4-MEA-005 (part) | `openhac/compiler/fault_inject.py` (21 operators: 12 on the design, 9 on the delivered board) and `scripts/fault_injection.py` (fault x board matrix, rate = caught / applicable, `--min-rate`). Board faults are made with pcbnew in a child process and judged by the compile's own delivered-board gates (`DELIVERED_BOARD_GATES`); design faults re-run the fabrication compile. Not yet in CI; the §2.3 operators on catalog pinouts, LCSC codes, CPL rotation, pull-ups, `distance_min`, SPICE models, phase crashes, outlines and mounting holes are not written | `tests/test_fault_inject.py`; tuning set 35/81 caught before this batch, 75/81 after (missed: joined signal nets, swapped output/input) |
| L4-VER-002 | `openhac/compiler/independent_rules.py`, `phase_independent_rules`: KiCad DRC on a copy of the delivered board under rules built from the fab profile's minimums, net currents (IPC-2221) and working voltages (IPC-2221B), not from the project's rule files. Fabrication fails on any copper violation | `tests/test_independent_rules.py` (real DRC on a generated board); seeded rules-file loss, under-rated copper, loosened clearance and voltage clearance caught on every tuning board; no violations on the 8 unseeded tuning boards |
| L4-STD-002 (part) | IPC-2221B Table 6-1 B1 / B2 / B4 as a step table with the per-volt increment above 500 V (checked against a published transcription); IEC 60664-1 F.4 PD2 creepage by material group. HV warning kept and reworded | `tests/test_safety_tables.py`. Open: creepage not checked against the standard; one test per cell; pollution degree 1 / 3 are scaled, not tabulated |
| ERC-001b | `ir_erc.supply_ground_role_conflicts`: a part's supply and ground pins on one net, or swapped, from the part's own pin names and types | `tests/test_erc_supply_ground_roles.py`; no findings on the 20 example boards that elaborate offline with parts |
| (no ID) | `scripts/physics_crosscheck.py`: impedance, current, resistance, temperature and clearance against closed forms written from their sources (Pozar, Cohn, IPC-2141, IPC-2221, rho L / A, fin equation, Table 6-1) | `tests/test_physics_crosscheck.py` (quick sweep, bands as measured) |

**Phase 0a, what changed:**

| ID | Change | Evidence |
|----|--------|----------|
| L4-RTE-000 | FreeRouting heartbeat sleep clamped at 0 (`_sleep_slice`) | `tests/test_routing_reproducibility.py::test_heartbeat_sleep_never_goes_negative` |
| L4-VER-006 | `openhac/compiler/constraint_verify.py` re-measures `edge`, `distance_min`, `distance_max`, `exact_center` from the delivered `.kicad_pcb` (own s-expression parse, no pcbnew); `phase_verify_constraints` writes `<project>.openhac-constraint-check.json`; fabrication fails on any non-pass | `tests/test_constraint_verify.py` (seeded `distance_min` violation); UNO 4/4, `rs485_node` 2/2, `stm32_can_node` 2/2 pass; body boxes agree with pcbnew within 0.46 mm |
| L4-PCK-002 | Placement kinds no longer written as `# Note: Unhandled`; any other unknown kind raises `UnhandledConstraintError` (the manifest step no longer swallows it); constraint rules are merged into `.kicad_dru`, not written over it | `test_unknown_constraint_kind_is_an_error_not_a_comment`, `tests/test_project_rules_consistency.py` |
| L4-MEA-007 / L4-VER-008 | Benchmark reports `routing_state`, `erc_state`, `schematic_state`, `constraints_state`, `spice_state` (`pass` / `fail` / `incomplete` / `not_run`). A group is `not_run` unless the manifest shows its producing phases completed; `spice_ok` removed: a deck with floating nodes or unmodelled parts is `incomplete` | `tests/test_benchmark_states.py`; baseline migrated: 2 of 8 boards are SPICE `pass`, 6 were `True` and are `incomplete` |
| L4-MEA-008 | `hands-off-benchmark` no longer `continue-on-error`; job summary prints the toolchain; every CI KiCad install now uses the KiCad 10.0 PPA (Ubuntu 24.04 ships 7.0, without `pcb drc` / `sch erc`) | CI runs KiCad from apt and FreeRouting 2.2.4; the baseline was recorded with KiCad 10.0.6 and FreeRouting 2.1.0, so it must be re-recorded on the CI toolchain (L4-REP-003). **Decided:** route with both FreeRouting 2.2.4 and 2.1.0 (attempts alternate, best kept; ADR 0001); baseline re-recorded with that pair and KiCad 10.0.6 |

**Partial progress on later items** (none meets its acceptance test yet):

| ID | What exists | What is missing |
|----|-------------|-----------------|
| L4-MEC-003 | A declared `Board(size_mm=...)` is a hard outline; parts stay inside; grows only with a warning (`OPENHAC_PCB_FIXED_OUTLINE`) | Mechanical input file (L4-MEC-001) |
| L4-MEC-002 / PLA-003 | Declared mounting holes stay at their coordinates and block placement; `Board.place_at` pins footprints (UNO shield headers) | Hole policy per class; height zones |
| L4-PLA-002 | Edge-constrained connectors sit on declared-outline edges, plug-in connectors mouth-out | Auto-sized boards still keep a 4 mm edge margin (connectors recessed); no `mate_edge` metadata |
| L4-PRT-004 / ASM-002 | `openhac/compiler/sourcing.py`: evidence-only LCSC fill; refuses MPN/footprint package mismatch; confirms catalog codes against JLC when online | `package not compared` is still accepted (connectors); offline value matches trust the catalog |
| L4-PRT-001 | Sourcing skips catalog rows JLC contradicts (C14663) | Full catalog audit against a supplier snapshot |
| L4-VER-002 | Routing attempts scored against the delivered rules; net-class via sizes consistent with the router's via; the delivered board re-checked under a DRU generated from the fab profile, currents and voltages (above) | Not in `openhac verify` (L4-VER-001); hole-to-hole and silk rules not generated |
| L4-SCM-001 | Schematic shows engineering values (`100nF`, `4.7kΩ`) | BOM `Comment` still shows internal names (L4-ASM-004) |
| L4-STD-003 | User-visible text now says IPC-2221 (it claimed IPC-2152 over IPC-2221 maths) | Real IPC-2152 model; remove the `*_ipc2152` function names |
| L4-RTE-015 / RTE-001 | Experiment run twice; [ADR 0001](../adr/0001-hybrid-routing.md) has both. Final (FreeRouting 2.2.4, 900 s, planes as power layers, all fixes): unrouted 2-layer 17 / 19 / 19, 4-layer with planes 25 / 28 / 30 (min / median / max, 5 runs). Router version is the big effect (2.1.0: 29 / 35 / 37); planes do not raise completion; revisit trigger not met | ADR merge |
| L4-RTE-003 / RTE-010 / RTE-011 | Inner planes placed before routing and exported as power layers; locked plane-fanout vias (`plane_fanout.py`, 45 of 55 pads on the 4-layer RP2040); keepouts stop FreeRouting crossing fixed copper | Signal escape fanout for 0.4 mm QFN; power nets excluded from FreeRouting; fanout for pads boxed in at 0.4 mm pitch |
| (no ID) | Thermal spokes now survive the zone fill (were thinner than the zone minimum, so no thermal-relief pad connected to a pour) | Done: pads KiCad reports as `starved_thermal` get a solid zone connection after routing; others keep thermal relief |

---

## Component-agnostic library (UNF-*)

Python remains the HDL. Part identity is a catalog row, a board overlay / sidecar, or an explicit named wrapper — not an example BOM hardcoded in `openhac/`. Spec: [COMPONENT_AGNOSTIC_SPEC.md](./COMPONENT_AGNOSTIC_SPEC.md). Does **not** reopen **LIB-007**, **CODE-003**, **SCH-006**, **ABC-046**, or **CODE-004** (those stay **Done**; UNF is leftover honesty). `--production` stays offline (**FAB-010**). `--require-all` stays 2R (**FAB-051**). HTTP fetch of vendor SPICE `.lib` stays out of scope (**SPS-019** reserved unused). Examples must keep compiling via sidecars / `--catalog-overlay` / vendor cassettes.

**Execution order:** UNF-002 + UNF-009 → UNF-003 → UNF-004 → UNF-001 golden → UNF-005 → UNF-006 → UNF-007 → UNF-008 → P2 (UNF-010…013).

| Spec ID | Pri | Status | One-line target |
|---------|-----|--------|-----------------|
| **UNF-001** | P0 | Open | Synthetic `IC_SYNTH_*` overlay board compiles; parametric miss raises |
| **UNF-002** | P0 | Open | Bundled auto-merge is package-class only; demo pinouts are example overlays |
| **UNF-003** | P0 | Open | Category default symbols are `Device:IC` / `Generic_MCU`, not STM32/AMS1117/W25Q128 |
| **UNF-004** | P0 | Open | Parametric miss never picks MAX3485 / BMP280 / TPS65217; named wrappers stay |
| **UNF-005** | P1 | Open | Pins/footprints from the catalog row, not AMS1117 1/2/3 or Bourns SRN6045TA |
| **UNF-006** | P1 | Open | Move Pi/Teensy/XT90 SKU tables out of `enrich.py` into JSON overlay |
| **UNF-007** | P1 | Open | ERC/layout from `role` / category / power-tree, not `imu`/`ldo`/`xt60` names |
| **UNF-008** | P1 | Open | `seed_data` is an opt-in tutorial pack, not the default catalog personality |
| **UNF-009** | P1 | Open | Overlay tests use synthetic names; CI grep forbids demo tokens in auto-merge |
| **UNF-010** | P2 | Open | 3D match keys from `3d_fillin_map.json`, not HRO/Molex regexes in Python |
| **UNF-011** | P2 | Open | Rename placement profile `complex_ci` → `dense_ci` (alias one release) |
| **UNF-012** | P2 | Open | SPICE digital-core omit by category; name markers not SoT |
| **UNF-013** | P2 | Open | Bundled SPICE `D_1N4007` / PC817 / AD620 documented as physics aliases |

**Open in this batch:** **13**. Spec landed 6 Sep 2026. No compiler behavior change until the implement batch.

## Closed tables (history)

These tables are **closed** and live in [IMPLEMENTATION_HISTORY.md](./IMPLEMENTATION_HISTORY.md). Specs that say "tracked in IMPLEMENTATION_STATUS.md (X table)" mean the table there. Phase-1 (48/48), Phase-2 (20/20) and the other batches were closed against their own acceptance criteria; the Level-4 spec re-measures them, and a Done row can still fail Level 4.

- [Audit remediation (Oct 2026)](./IMPLEMENTATION_HISTORY.md#audit-remediation-oct-2026)
- [Place–route operator (PRO-*)](./IMPLEMENTATION_HISTORY.md#placeroute-operator-pro-)
- [Schematic affinity placement (SSO-032…036)](./IMPLEMENTATION_HISTORY.md#schematic-affinity-placement-sso-032036)
- [Audit follow-on job spec (Sep 2026)](./IMPLEMENTATION_HISTORY.md#audit-follow-on-job-spec-sep-2026)
- [Live KiCad artwork overlay (LIVE-*)](./IMPLEMENTATION_HISTORY.md#live-kicad-artwork-overlay-live-)
- [Catalog depth, 3D pointers, SPICE operator follow-on (CAT-* / 3D-* / SPS-05x)](./IMPLEMENTATION_HISTORY.md#catalog-depth-3d-pointers-spice-operator-follow-on-cat--3d--sps-05x)
- [Workflow gates (ECO / LOCK / MFG / PWR / PIN / VAR / LIVE-010 / PLC / TST / GLD)](./IMPLEMENTATION_HISTORY.md#workflow-gates-eco-lock-mfg-pwr-pin-var-live-010-plc-tst-gld)
- [How many tickets are left?](./IMPLEMENTATION_HISTORY.md#how-many-tickets-are-left)

## CLI usage

- Prefer: `openhac compile my_design.py --name out`
- For `python my_design.py`, wrap `board.compile(...)` in `main()` under `if __name__ == "__main__":` so importing the file (for tools) does not compile twice.
- Optional env: **`OPENHAC_DB_PATH`** (SQLite catalog file), **`OPENHAC_SKIP_LAYOUT`** (`1` / `true` / `yes` — skip `pcbnew` layout + autoroute; netlist/BOM/manifest only), **`OPENHAC_KICAD_SYMBOL_DIRS`** (pathsep-separated dirs prepended for **``.kicad_sym``** pin positions / SCH-001).

## `.gitignore` policy

- **Tracked:** `tests/**/*.py` and `tests/conftest.py` (required for CI).
- **Ignored:** pytest/Hypothesis/benchmark caches under `tests/`, `tests/tmp/`, `tests/fixtures/generated/`, coverage artifacts, generated KiCad/SPICE outputs, local DB, `*-release.zip`, etc. — see root `.gitignore` (policy block at file end).
