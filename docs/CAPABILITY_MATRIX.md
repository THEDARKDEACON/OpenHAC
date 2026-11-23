# OpenHaC capability matrix

Status values:

- **modelled** — computed and applied to outputs
- **checked** — validated (blocking under fabrication / advisory in handoff)
- **declared-only** — recorded for handoff; not sized/routed automatically
- **absent** — not implemented

| Capability | Status | Notes |
|---|---|---|
| Gerbers / Excellon / POS / BOM | modelled | `export_fab` |
| Netlist ↔ PCB completeness | checked | `phase_pcb_parity`: every physical, non-DNP netlist part must be on the `.kicad_pcb`; fails the compile unless `--allow-incomplete-pcb` |
| Part selection (parametric search) | modelled | numeric value equality, package as a whole token, voltage/power/current ratings never relaxed; unverifiable constraints reported. No vendor-specific fallback parts |
| Pin wiring in stdlib modules | modelled | by pin role from the selected part's pinout (`openhac.core.pin_roles`); missing names raise unless `pin_map=` is given |
| Footprint / pinout guessing | absent (by design) | no footprint from pin count, no pin functions from package, no 8-pin default; implicit pins opt-in (`OPENHAC_ALLOW_IMPLICIT_PINS=1`) |
| Assembler output | modelled | profiles as data: `jlc`, `generic` (MPN), or your own JSON (`--assembler path.json`) |
| Fab rules | modelled | bundled or user fab profile JSON; unknown profile is an error |
| Duplicate refdes / same-name nets | checked | elaboration fails (`NetlistIntegrityError`) instead of dropping one |
| Autorouting | modelled | FreeRouting when installed; otherwise the board is left **unrouted** (no fake tracks) |
| Component placement | modelled | module-level floorplan (affinity pack / Z3); not component-level optimisation |
| IPC-356 / ODB++ | modelled | best-effort via kicad-cli when present |
| JLC CPL rotation offsets | modelled | footprint table + YAML override |
| Fiducials / panel | declared-only | `Board.add_fiducials` intent |
| IPC-2221 external/internal width | modelled | `ipc2221_width_mm` |
| Via ampacity | modelled | `vias_required` |
| Power-net current required (fab) | checked | PWR-022 |
| Routed geometry ampacity DRC | checked | best-effort when pcbnew present |
| High-current pours | modelled | from ElectricalContext currents |
| Regulator dissipation | modelled | `ldo_dissipation_w` / buck helpers |
| Junction temperature (θJA) | checked | THM-001/002 |
| Thermal vias | declared-only | intent list |
| Controlled impedance | modelled | closed-form, quasi-static: microstrip (Hammerstad–Jensen), stripline (Wheeler), CPW/GCPW (exact elliptic); unreachable targets raise. Not EM-verified |
| Diff-pair geometry | modelled | IPC-2141A edge-coupled microstrip approximation (±10%); confirm with fab stackup tool |
| Diff-pair routing | declared-only | width/gap/skew recorded; router honour not guaranteed |
| EM field solve (S-params) | absent | no OpenEMS/FDTD integration |
| Decoupling distance | checked | SIG-012 when positions present |
| Decoupling / crystal load caps present | checked | from IR pin types and symbols (blocking in fabrication) |
| Creepage / clearance tables | modelled | HV-001/002 DRU emission |
| Connectivity ERC (ERC-001/003) | checked | on the frozen CircuitIR; ERC-003 compares net voltage to pin domains and catalog voltage ratings |
| SPICE netlist + ngspice OP | modelled | sign-off gates |
| SPICE AC/tran validation | checked | parsers present; probe kinds optional |
| Monte Carlo / corners | modelled | temp sweep + MC scales (SPS-056) |
| Auto per-pin decoupling instantiate | declared-only | intents via CTX-002 |
| I2C pull-up solver | modelled | CTX-003 |
| Design report | modelled | DOC-001 markdown |

Regenerate claims in README/USER_GUIDE from this file (DOC-003).
