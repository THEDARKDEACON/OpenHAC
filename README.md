# OpenHaC — Open Hardware-as-Code

OpenHaC is a Python hardware description language and a compiler that turns a circuit written as code into a manufacturable KiCad project. You describe parts, modules, nets and intent (rail voltages, currents, differential pairs, placement rules) in ordinary Python; `openhac compile` produces the netlist, BOM, schematic, placed and routed PCB, design rules, SPICE deck, fabrication files and a report of everything it checked.

The goal is hands-off layout: nobody should have to place parts or draw tracks for a board that is within the supported range. Where the compiler cannot finish a job, it says so and leaves the board unrouted or the gate failed, rather than producing something that looks done and is not.

```bash
openhac compile examples/complex_stm32_can_node.py --compile-goal fabrication -o build/
# … placement, pcbroute, KiCad DRC, fab checks …
# Compilation complete: KiCad DRC found no errors and every net is connected.
```

> **Status:** version 0.2.0, MIT licensed. Boards up to roughly 25 parts on 2 layers compile hands-off to 0 DRC / 0 ERC errors; 30–50 part boards still leave connections to finish in KiCad. Treat every layout as a draft for review before ordering, and read the capability table below for what is checked versus only modelled.

---

## Why code instead of a schematic editor

- **Reviewable designs.** A board is a Python file: diffs, code review, branches and CI apply to hardware the way they do to software.
- **Reusable modules.** A regulator, CAN front end or MCU core is a class with typed interfaces; you instantiate it, you do not redraw it.
- **Intent the tools can check.** Rail voltages, net currents, impedance targets and placement constraints are declared once and carried into the router, KiCad's design rules, the fab checks and the SPICE deck.
- **Evidence, not guesses.** Footprints, pinouts and LCSC codes come from records (catalog, datasheet data, supplier snapshot). The compiler never infers a pinout from a package or invents a part number; missing data is a reported gap.

---

## What a compile produces

| Output | What it is |
|---|---|
| `<name>.net`, `<name>.csv` | Netlist and BOM (LCSC / MPN fields where known) |
| `<name>.kicad_sch`, `.kicad_pro` | Schematic from real symbol geometry: ICs with their passives attached, signal-flow layout, multi-sheet above ~25 parts, scored for readability and checked with KiCad ERC |
| `<name>.kicad_pcb` | Placed and routed board: connectors on the edge, decoupling caps and crystals on their pins, declared outline and mounting holes respected, planes and pours, length-matched pairs |
| `<name>.kicad_dru` | KiCad custom design rules from your constraints: clearance by voltage, track width by current, diff-pair gap and skew |
| `<name>.cir` | SPICE deck with behavioural models generated from datasheet values; optional ngspice operating point, temperature sweep and Monte Carlo |
| Gerbers / drill / position | `openhac export fab`; `openhac export check` says whether each fab and assembler profile can take the board |
| `<name>.design-report.md` | Power, thermal, nets, SPICE and waivers in one place for the reviewing engineer |
| `<name>.openhac-manifest.json` | Every gate's result, input hashes and the router run record, so a compile can be audited and reproduced |

---

## How it works

```
Python design ──► elaborate ──► CircuitIR (frozen) ──► ERC ──► schematic
                                     │
                                     ├──► placement (connectivity-driven, edge connectors, pin affinity)
                                     │        └──► routing (pcbroute or FreeRouting via Specctra DSN/SES)
                                     │                 └──► length tuning, pours, KiCad DRC
                                     ├──► SPICE deck ──► ngspice (OP, sweeps, sign-off gates)
                                     └──► BOM, sourcing, fab rules, envelope, manifest, design report
```

1. **Elaboration.** Your modules are elaborated once into a frozen `CircuitIR` (components, nets, constraints). Duplicate reference designators or two nets with one name fail here instead of being silently merged. All later stages read the same graph.
2. **Electrical rules.** Driver contention, floating inputs, voltage-domain mismatch against pin ratings, missing decoupling and crystal load caps, supply ranges of modelled parts.
3. **Schematic.** Placed from each symbol's real geometry, with short wires for local passives and labels for fanout, then checked by `kicad-cli sch erc`.
4. **Placement.** Parts placed from their connections inside a declared outline (or a size the compiler chooses), connectors on the edge facing outward, decoupling beside the pins it serves, differential pairs kept in order. `Board.place_at` pins a part where it must go.
5. **Routing.** The board goes to an autorouter through Specctra DSN and comes back through SES. **pcbroute** is the default when installed: fast, deterministic at any thread count, routes with inner planes. **FreeRouting** remains supported. Critical nets can be locked before routing; diff pairs that are electrically long are pre-routed coupled.
6. **Verification.** KiCad DRC on the delivered board; an independent DRC under rules rebuilt from the fab profile and declared voltages and currents; placement constraints re-measured from the PCB; netlist ↔ PCB parity; programmability (can the first firmware be loaded?); the supported-range envelope.
7. **Handoff.** Fab files, assembler files, the design report and a manifest recording every result.

Two compile goals: `handoff` reports problems and exits 0 so you can iterate; `fabrication` fails on any blocking gate.

---

## Install

Requirements:

- **Python 3.11+**
- **KiCad 8, 9 or 10** with its Python bindings (`import pcbnew`), not only `kicad-cli`. Footprint libraries via `KICAD10_FOOTPRINT_DIR` (or `KICAD9_…` / `KICAD8_…` / `KICAD_FOOTPRINT_DIR`), e.g. `/usr/share/kicad/footprints`.
- **An autorouter** (optional; without one the board is placed and left unrouted):
  - **pcbroute** (recommended): `scripts/install_pcbroute.sh` builds a pinned commit into `~/.cache/openhac/pcbroute/` (needs git, CMake and a C++ compiler; `GPU=1` for the optional CUDA build).
  - **FreeRouting**: a JRE plus `FREEROUTING_JAR=/path/to/freerouting.jar` (several jars separated by `:` alternate, best result kept).
- **ngspice** (optional): for `--run-ngspice`, sweeps and SPICE sign-off.

```bash
pip install -e .            # installs the `openhac` command
pip install -e ".[dev]"     # tests, ruff, mypy
scripts/install_pcbroute.sh # optional, recommended
openhac doctor              # what is installed and what each gate can use
```

If the shell cannot find `openhac`, add `~/.local/bin` to `PATH` or use `python3 -m openhac`, which works everywhere below. Copy `.env.example` to `.env` for local settings (catalog path, vendor API keys, router choice); the CLI loads it automatically.

---

## A board in code

A real design from `examples/complex_stm32_can_node.py`, shortened: a USB-C powered STM32F103 with a CAN transceiver.

```python
from openhac.core import Board
from openhac.core.base import Component, Module
from openhac.core.net import Net


class LdoChip(Module):
    def __init__(self) -> None:
        super().__init__("LdoChip")
        self.vin, self.v3v3, self.gnd = Net("VBUS_5V"), Net("3V3"), Net("GND")
        self.ldo = self.add(Component("AMS1117_3V3", comp_data=AMS1117_33))
        self.ldo["VIN"] += self.vin          # pins by name, from the part's pinout record
        self.ldo["GND"] += self.gnd
        self.ldo["VOUT"] += self.v3v3
        self.pwr_in = self.declare_interface("pwr_5v", self.vin, self.gnd)
        self.pwr_out = self.declare_interface("pwr_3v3", self.v3v3, self.gnd)


board = Board(
    size_mm=None,                       # let the compiler size the board
    layers=2,
    compile_goal="fabrication",
    declared_supply_voltages_v={"VBUS_5V": 5.0, "3V3": 3.3},
)
usb, ldo, mcu, can = UsbJack(), LdoChip(), Lqfp48Core(), CanPhy()
for m in (usb, ldo, mcu, can):
    board.add_module(m)
board.connect(usb.pwr, ldo.pwr_in)
board.connect(ldo.pwr_out, mcu.pwr)
board.connect(ldo.pwr_out, can.pwr)
```

Then:

```bash
openhac compile my_board.py -o build/
```

Declared intent the compiler acts on includes `Board.declare_rail` / `declared_supply_voltages_v` (clearance, ERC, SPICE), `Board.set_net_current` (track width, vias, pours), `Board.place_at` (fixed parts), differential pairs and impedance targets, and `declare_no_autoroute_net` for nets you route by hand.

The typed layer (`Signal[Input]`, `I2C().as_peripheral()`, `PowerDomain(3.3)`), E-series passive solvers (`VoltageDividerModule`, `solve_rc_lowpass`, `solve_buck_converter`), `@constraint` rules (`DifferentialPairConstraint`, `ClearanceConstraint`) and FPGA constraint export (`.xdc`, `.cst`, `.pdc`, `.qsf`) are covered in [docs/API_REFERENCE.md](docs/API_REFERENCE.md).

---

## Commands

| Command | Purpose |
|---|---|
| `openhac compile DESIGN.py` | The full pipeline. `--compile-goal fabrication` for strict gates, `--no-route` to place only, `--skip-layout` for netlist / BOM / schematic only, `--router pcbroute\|freerouting`, `--route-live` to watch routing in the browser |
| `openhac route BOARD.kicad_pcb` | Route an existing KiCad board (e.g. after moving parts by hand) into `<stem>.routed.kicad_pcb`; `--live` opens the live view, `--time-limit S` |
| `openhac preview DESIGN.py --watch` | Schematic preview as KiCad SVG, re-rendered on save |
| `openhac simulate DESIGN.py` | SPICE deck; `--run-ngspice`, `--spice-signoff`, `--temp-sweep -40,25,85`, `--monte-carlo N --mc-tol 0.05` |
| `openhac power-check DESIGN.py` | DC voltage drop on the routed power copper, from the SPICE operating point's currents |
| `openhac si-check DESIGN.py` | Signal-integrity and interference pre-compliance of a routed board |
| `openhac export fab \| check \| dsn` | Gerbers / drill / position; can it be ordered from each fab and assembler profile; DSN with IPC widths |
| `openhac doctor` | Toolchain report (KiCad, pcbnew, router, ngspice, footprint paths); `--strict-layout`, `--strict-routing` |
| `openhac sync`, `seed`, `enrich`, `catalog`, `lock`, `pinout`, `spice` | Part catalog: JLC sync, offline seeds, vendor enrichment, coverage and 3D prefetch, lockfile, pinout overlays, SPICE model coverage |

`openhac <command> --help` is the authoritative list of options.

### Watching the router

`openhac compile … --route-live` (or `openhac route BOARD --live`, or `OPENHAC_ROUTE_LIVE=1`) opens a local page on `127.0.0.1` that draws pcbroute's progress as it negotiates: layers, pours, pads and each net's copper as it is ripped up and rerouted. Nothing leaves the machine.

---

## What is modelled, checked, or only declared

*Checked* means the compiler measures the delivered result and fails fabrication on a miss. *Modelled* means it computes and applies the value but does not independently verify it. *Declared-only* means the intent is recorded for a human. Generated from [docs/CAPABILITY_MATRIX.md](docs/CAPABILITY_MATRIX.md) by `python scripts/sync_capability_matrix.py` (CI checks it).

<!-- capability-matrix:start -->
| Capability | Status | Notes |
|---|---|---|
| Gerbers / Excellon / POS / BOM | modelled | `export_fab` |
| Supported range (envelope) | checked | active: **E0**, small low-voltage 2- or 4-layer boards; limits in `openhac/envelope/e0.json`. Fabrication refuses a board beyond any limit, or with a power net of undeclared voltage, and names it; every measurement is in `<name>.openhac-envelope.json`. Voltages and currents are the declared ones; single-ended signal speed is not checked |
| Programmability (first firmware) | checked | `INT-002`: STM32, ESP32 / C3 / S3, RP2040, ATmega328P and ATmega8/16/32U2 from datasheet records; any other part that names its own SWD, JTAG or UPDI pins. A processor with neither is reported as not checked and stops fabrication |
| Netlist ↔ PCB completeness | checked | `phase_pcb_parity`: every physical, non-DNP netlist part must be on the `.kicad_pcb`; fails the compile unless `--allow-incomplete-pcb` |
| Board state at the end of a compile | checked | `phase_board_check`: KiCad DRC on the delivered board; shorts, missing connections and other errors are in the last log line, the post-report and the manifest. Reported, not enforced, in handoff (exit 0) |
| Part selection (parametric search) | modelled | numeric value equality, package as a whole token, voltage/power/current ratings never relaxed; unverifiable constraints reported. No vendor-specific fallback parts |
| Pin wiring in stdlib modules | modelled | by pin role from the selected part's pinout (`openhac.core.pin_roles`); missing names raise unless `pin_map=` is given |
| Footprint / pinout guessing | absent (by design) | no footprint from pin count, no pin functions from package, no 8-pin default; implicit pins opt-in (`OPENHAC_ALLOW_IMPLICIT_PINS=1`) |
| Assembler output | modelled | profiles as data: `jlc`, `generic` (MPN), or your own JSON (`--assembler path.json`). Files are always written; a JLC order also needs an LCSC code on every fitted part (see Part sourcing): 5 of 8 benchmark boards pass the JLC assembly check; the other 3 use parts JLC does not stock |
| Part sourcing (LCSC codes) | modelled | evidence only (`openhac.compiler.sourcing`): code on the part, catalog MPN, a versioned supplier snapshot for offline builds (`openhac/database/supplier_snapshot.json`, refreshed online by `scripts/refresh_supplier_snapshot.py`), exact-MPN JLC search when network is allowed; generic chip passives chosen by value, package, voltage rating and a stable dielectric. Ordering variants are listed, never picked; MPN / footprint package mismatches refused; catalog codes JLC contradicts are quarantined (`scripts/audit_catalog_codes.py`). Never invents a code. Offline benchmark: every part on 6 of 8 boards; the rest are parts JLC does not stock |
| Fab rules | modelled | bundled or user fab profile JSON; unknown profile is an error. Footprint holes below the fab's drill floor are enlarged where the copper stays inside its own exposed pad or clear of other pads (`fab_holes`), otherwise reported. Benchmark: 6 of 8 boards pass all three bundled fab profiles; the other 2 have unrouted connections |
| Duplicate refdes / same-name nets | checked | elaboration fails (`NetlistIntegrityError`) instead of dropping one |
| Autorouting | modelled | pcbroute (`scripts/install_pcbroute.sh`; default when installed, deterministic, one attempt) or FreeRouting (several jars alternate, best attempt kept); with neither, the board is left **unrouted** (no fake tracks). Inner planes and locked plane-fanout vias are placed first; keepouts protect fixed copper. Benchmark (FreeRouting baseline): class A/B boards (≤ 23 parts) route completely; 30–50 part boards leave 1–19 connections. pcbroute has not yet been recorded as the baseline |
| Placement constraints | checked | `edge`, `distance_min`, `distance_max`, `exact_center` re-measured from the delivered `.kicad_pcb` (`constraint_verify`); fabrication fails on any miss; an unknown constraint kind is a compile error |
| Component placement | modelled | part-level: connectivity-driven positions and rotations, connectors on the board edge (mouth outward), decoupling caps and crystals moved onto their pins. A declared `Board(size_mm=...)` is a hard outline with mounting holes as obstacles; `Board.place_at` pins a footprint. When the size is left to the compiler, the parts are packed, placed again inside that size with connectors on its edge, and empty area is trimmed. Fabrication re-measures that every side-entry connector (USB, barrel jack, right-angle header) opens at the board edge (`PLA-002`, within 1.5 mm). Not congestion-aware; `distance_max` is re-measured but not yet enforced |
| IPC-356 / ODB++ | modelled | best-effort via kicad-cli when present |
| JLC CPL rotation offsets | modelled | footprint table + YAML override |
| Fiducials / panel | declared-only | `Board.add_fiducials` intent |
| IPC-2221 external/internal width | modelled | `ipc2221_width_mm` |
| Via ampacity | modelled | `vias_required` |
| Power-net current required (fab) | checked | PWR-022 |
| Routed geometry ampacity DRC | checked | the IPC-2221 width and via rules are carried into the delivered `.kicad_dru` and project; fabrication also runs KiCad's DRC on a copy of the delivered board under rules rebuilt from the fab profile's minimums, net currents and voltages, not from the project's rule files (`phase_independent_rules`, L4-VER-002) |
| Copper pour connections | modelled | thermal-relief spokes sized to survive the zone fill; pads KiCad reports as `starved_thermal` get a solid connection |
| High-current pours | modelled | from ElectricalContext currents |
| Regulator dissipation | modelled | `ldo_dissipation_w` / buck helpers |
| Junction temperature (θJA) | checked | THM-001/002 |
| Thermal vias | declared-only | intent list |
| Controlled impedance | modelled | closed-form, quasi-static: microstrip (Hammerstad–Jensen), stripline (Wheeler), CPW/GCPW (exact elliptic); unreachable targets raise. Not EM-verified |
| Diff-pair geometry | modelled | IPC-2141A edge-coupled microstrip approximation (±10%); confirm with fab stackup tool |
| Diff-pair routing | modelled | width/gap recorded (FreeRouting routes the two nets separately); **length matching after routing**: the shorter net of each matched group gets a clearance-checked meander, lengths measured as KiCad's DRC measures them (via spans, in-pad straight lines) and checked against DRC afterwards, and diff pairs with `length_match_mm` now get a KiCad skew rule so DRC checks the result. Matching waits for a net to be completely routed |
| EM field solve (S-params) | absent | no OpenEMS/FDTD integration |
| Decoupling distance | checked | SIG-012 when positions present |
| Decoupling / crystal load caps present | checked | from IR pin types and symbols (blocking in fabrication) |
| Creepage / clearance tables | modelled | a net whose **declared** voltage (`Net.set_voltage`, `declare_rail`, `declared_supply_voltages_v`) needs more than 0.2 mm gets a net class with that spacing, used by the router, the copper pours, plane fan-out, pair routing, length tuning and KiCad's DRC. Clearance is IPC-2221B Table 6-1 (B1 inside, B2 outside, as a step table); creepage comes from IEC 60664-1 Table F.4 values **not yet checked against the standard** (L4-STD-002). Fabrication re-checks the delivered copper against spacing derived again from the declared voltages (L4-VER-002). Nets joined to a high-voltage net but not declared themselves (a mains neutral at 0 V, the far side of a dropper resistor) are **not** recognised; every board above 60 Vdc / 30 Vrms carries a warning in the log, design report and the compile's last lines |
| Connectivity ERC (ERC-001/003) | checked | on the frozen CircuitIR; ERC-003 compares net voltage to pin domains and catalog voltage ratings |
| SPICE netlist + ngspice OP | modelled | sign-off gates. The deck builds and solves; parts without a vendor model get a behavioural model generated from datasheet values on record (`openhac/database/datasheet_params.json`, 15 parts: regulators, op-amp, MOSFET, CAN transceiver, memories, sensor, MCUs as supply loads). Declared rails are checked against each modelled part's supply range (SPS-063). Benchmark: 5 of 8 boards `pass`; 3 `incomplete` (MAX3485, RP2040, UNO resonator/ESD parts have no record) |
| SPICE AC/tran validation | checked | parsers present; probe kinds optional |
| Post-layout DC voltage drop (power nets) | checked | `openhac power-check` / `Board.power_integrity` (L4-ANA-008): routed tracks, vias, pads and zone fills of every rail and ground become a resistor mesh; per-pin currents from the SPICE operating point; each modelled part's supply pins checked against its datasheet minimum. Unmodelled parts use the rail's declared budget (stated). Validated against hand calculations (track, via, sheet resistance) |
| Board temperature (steady state) | modelled | same copper on a 1 mm grid per layer, FR4 and via conduction, surface coefficient to ambient; part power = sum of V * I over its terminals from the operating point; Tj = board + P * theta_JC where the datasheet gives it. Material and airflow values are stated parameters (default still air, h = 10 W/m^2K). Validated against the fin equation and energy balance; no airflow / enclosure model |
| Temperature sweep / Monte Carlo | modelled | `openhac simulate --temp-sweep -40,25,85` and `--monte-carlo N --mc-tol 0.05` (SPS-056): the operating point re-run per temperature, or N times with every top-level R/C/L drawn within ±tol (seeded, repeatable); report `<name>.openhac-spice-sweep.json` (min / max / mean / sd per probe). Operating point only; behavioural part models have no temperature coefficients and their tolerances are not drawn, so on boards built from them the rails come out flat. No corner (worst-case) analysis |
| Auto per-pin decoupling instantiate | declared-only | intents via CTX-002 |
| I2C pull-up solver | modelled | CTX-003 |
| Design report | modelled | DOC-001 markdown |
| Reference labels on the board | modelled | moved clear of pads, outlines, other labels and the edge (0.8 to 1.0 mm text); no room: fabrication layer |
| Schematic readability | checked | `openhac.schematic.quality` scorer (overlaps, crossings, labels on symbols) plus KiCad ERC; 0 defects and 0 ERC errors on the benchmark boards |
| Benchmark result states | checked | `pass` / `fail` / `incomplete` / `not_run` per area; a phase that did not finish is never reported as 0 errors; regressions block CI |
<!-- capability-matrix:end -->

---

## Benchmark

`scripts/benchmark.py` measures the hands-off goal on the reference boards in `benchmarks/boards.json`: parts placed, KiCad DRC errors, unconnected items, ERC errors, schematic readability defects, SPICE, fab files and power integrity, each reported as `pass` / `fail` / `incomplete` / `not_run` (a phase that did not finish is never counted as zero errors). Any board getting worse than `benchmarks/baseline.json` fails CI.

Current baseline (FreeRouting 2.2.4 + 2.1.0, KiCad 10.0.6): six of nine boards, up to 23 parts, compile with every net connected and 0 DRC / 0 ERC errors. The RP2040 minimal design (QFN-56 at 0.4 mm pitch on 2 layers) and the UNO R3-class board (48 parts in the real outline) place completely and pass ERC but still leave connections unrouted.

```bash
python3 scripts/benchmark.py -o /tmp/bench --baseline benchmarks/baseline.json --check
```

Runs are hermetic: the benchmark ignores `.env` and runs routers headless. The baseline has not yet been re-recorded with pcbroute.

---

## Part data

- **Catalog.** A SQLite catalog (`openhac sync` for JLC/LCSC, `openhac seed` or `--pre-seed-file` for offline seeds) plus JSON overlays under `openhac/database/package_catalog_overlays/`, a project's `catalog_overlays/`, or `OPENHAC_CATALOG_OVERLAY`. A board can ship `<stem>.openhac.json` with its own parts, so it compiles offline.
- **Sourcing.** LCSC codes come from evidence only: the part, a catalog MPN match, a versioned supplier snapshot, or (when network is allowed) an exact-MPN JLC search. Ordering variants are listed, never picked.
- **Network.** `--production` / `fabrication` runs offline by default (`OPENHAC_NO_NETWORK`). Routing and SPICE never send the design anywhere.
- **3D models.** `openhac catalog prefetch-3d` and `--auto-enrich-board` fetch EasyEDA footprints and STEP models into `~/.kiro/openhac/`; never committed. See [docs/3D_MODELS_AND_FOOTPRINTS.md](docs/3D_MODELS_AND_FOOTPRINTS.md).

---

## Examples

`examples/` holds the reference boards, all compilable offline:

| Example | What it exercises |
|---|---|
| `fab_golden_resistor_bridge.py` | Smallest known-good board; the fab-gate CI fixture |
| `complex_stm32_can_node.py` | STM32F103 LQFP-48, CAN, EEPROM, USB-C power, SWD |
| `complex_esp32c3_usb_node.py`, `complex_esp32_devkit_node.py` | ESP32 modules, native USB pair |
| `complex_rs485_node.py`, `sso041_signoff_node.py` | RS-485 node; schematic and SPICE sign-off |
| `complex_sensor_hub.py` | Mixed sensors on I2C/SPI |
| `complex_rp2040_minimal.py` | Raspberry Pi's RP2040 minimal design: the limit-test board |
| `complex_uno_r3.py` | UNO R3-class: two MCUs, the real 68.58 × 53.34 mm outline and pinned shield headers |
| `complex_microgrid_edge_controller.py`, `complex_bess_plant_controller.py`, `complex_grid_edge_rtu.py` | Larger multi-sheet industrial boards, high-voltage sensing, beyond the current envelope |

---

## Development

```bash
pip install -e ".[dev]"
ruff check openhac tests
OPENHAC_NO_NETWORK=1 OPENHAC_FREEROUTING_GUI=0 pytest tests/ -q
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_fab_gates.py          # needs KiCad
python3 scripts/sync_capability_matrix.py --check                      # README table in sync
```

CI (`.github/workflows/ci.yml`) also runs mypy on the core and pipeline modules, KiCad schematic ERC, a layout smoke test, the fab golden board and full production validation. See [CONTRIBUTING.md](CONTRIBUTING.md) for the module layout and conventions, and [CHANGELOG.md](CHANGELOG.md) for behaviour changes.

```
openhac/
  core/        Board, Module, Component, Net, DesignContext, protocols, domains, constraints
  ir/          CircuitIR: the frozen design graph every stage reads
  compiler/    Pipeline phases: ERC, placement, routing, DRC, SPICE, fab, sourcing, reports
  schematic/   Schematic IR, placement, wiring, readability metric, KiCad output
  stdlib/      Reusable hardware modules
  database/    Catalog, overlays, datasheet parameters, supplier snapshot
  envelope/    Supported-range limits (E0, E1, E2)
examples/      Reference boards
scripts/       Benchmark, CI validators, router installer, catalog tools
tests/         Unit and integration tests
docs/          User guide, API reference, capability matrix, internal specs
```

## Documentation

- [docs/USER_GUIDE.md](docs/USER_GUIDE.md): operator guide
- [docs/API_REFERENCE.md](docs/API_REFERENCE.md): the Python API
- [docs/CAPABILITY_MATRIX.md](docs/CAPABILITY_MATRIX.md): what is checked, modelled or declared
- [docs/WORKFLOW_SKIDL_ERA.md](docs/WORKFLOW_SKIDL_ERA.md): place, lock critical nets, autoroute the rest
- [docs/adr/](docs/adr/): architecture decisions
- [docs/internal/](docs/internal/): normative specs (scope, fabrication readiness, schematic and SPICE sign-off, place-and-route, catalog depth, production validation)

## License

MIT; see [LICENSE](LICENSE).
