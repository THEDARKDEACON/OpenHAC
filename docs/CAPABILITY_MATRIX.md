# OpenHaC capability matrix

Status values:

- **modelled** — computed and applied to outputs
- **checked** — validated (blocking under fabrication / advisory in handoff)
- **declared-only** — recorded for handoff; not sized/routed automatically
- **absent** — not implemented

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

Regenerate claims in README/USER_GUIDE from this file (DOC-003).
