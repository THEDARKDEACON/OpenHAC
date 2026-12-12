# OpenHaC v2 — Open Hardware-as-Code

OpenHaC is a strongly-typed **Hardware Description Language (HDL)** and **compiler pipeline** in Python that turns declarative hardware code into **Circuit Intermediate Representation (CIR)**, physical **KiCad PCB layouts**, verified **schematics**, **BOMs**, **KiCad 8/9 custom DRC rules**, **SPICE decks**, and **FPGA/SoC physical constraints**. Netlist, BOM, catalog resolution, rule checks and the KiCad project are automated. PCB placement is part-level and routing uses FreeRouting when installed: on the hands-off benchmark, boards up to about 25 parts on 2 layers route completely with 0 DRC errors, while 30–50 part boards still leave connections (and diff-pair length matching) to finish in KiCad. Review every layout before ordering.

## Outputs & Capabilities

- **Circuit Intermediate Representation (CIR)** — Frozen design graph (`CircuitIR`, `ComponentNode`, `NetNode`, `ConstraintNode`) elaborated once per compile. Connectivity ERC, the netlist, the BOM and the PCB-completeness gate all read it; elaboration fails on duplicate reference designators or two nets sharing a name. Per-design state is scoped to a `DesignContext` (use one per thread).
- **Strongly-Typed Protocols & ERC** — Directional types (`Input`, `Output`, `InOut`, `OpenDrain`), protocols (`I2C`, `SPI`, `UART`, `SWD`, `JTAG`), electrical domains (`PowerDomain`, `DigitalDomain`, `AnalogDomain`, `DifferentialPair`), and static Electrical Rules Checking (`ERC-001` driver contention, `ERC-002` floating inputs, `ERC-003` domain mismatch).
- **Generative Passive Synthesis** — Standard IEC 60063 decade solvers (E6/E12/E24/E96) for optimal resistor dividers, RC/LC filters, and synchronous buck converter passives (`VoltageDividerModule`, `RCLowPassFilterModule`).
- **First-Class Physical Constraints** — `@constraint` engine with first-class `DifferentialPairConstraint`, `ClearanceConstraint`, `TraceWidthConstraint`, and `KeepoutConstraint` compiled directly into KiCad 8/9/10 custom DRC text rules (`.kicad_dru`) and FreeRouting DSN rules.
- **FPGA & Digital HDL Co-Design** — Verilog / SystemVerilog RTL port parsing and automated physical constraint synthesis for AMD/Xilinx Vivado (`.xdc`), Gowin EDA (`.cst`), Lattice Radiant (`.pdc`), and Intel Quartus Prime (`.qsf`).
- **`.net` / `.csv`** — Netlist and BOM (LCSC-oriented fields when available).
- **`.kicad_pcb`** — Part-level placement (inside a declared outline, mounting holes and `place_at` parts respected), pad nets, and FreeRouting autoroute when installed (otherwise the board is left unrouted, never filled with placeholder tracks). The compile fails if any netlist part is missing from the board (`--allow-incomplete-pcb` to accept a partial board).
- **`.kicad_sch` / `.kicad_pro`** — Schematic + project (off by default under `--production`; required under `--schematic-signoff`). Symbols are placed from their real library geometry (ICs with their passives attached, signal-flow columns, smallest landscape sheet) and the result is scored for readability; fanout follows **SSO-022** (labels vs short wires); nearby passives / decoupling get local wires (**SSO-023**). See [SCHEMATIC_SIGN_OFF_SPEC.md](docs/internal/SCHEMATIC_SIGN_OFF_SPEC.md).
- **`.cir`** — SPICE decks from `Board.simulate()` or `openhac compile --run-ngspice` / `--spice-signoff`. With `--spice-signoff`, fail-closed Kirchhoff + vendor/physics models + ngspice OP windows ([SPICE_SIGN_OFF_SPEC.md](docs/internal/SPICE_SIGN_OFF_SPEC.md)).
- **Fab bundle** — Gerbers / drill / position via `openhac export fab` (after a successful PCB); `openhac export check` says whether each fab and assembler profile can take it.
- **`.dsn`** — Specctra for FreeRouting. Compile writes one; after KiCad placement edits use `openhac export dsn` so IPC widths are not flattened to 0.2 mm.

### What is modelled, checked, or only declared

Generated from [CAPABILITY_MATRIX.md](docs/CAPABILITY_MATRIX.md) by `python scripts/sync_capability_matrix.py` (CI runs it with `--check`).

<!-- capability-matrix:start -->
| Capability | Status | Notes |
|---|---|---|
| Gerbers / Excellon / POS / BOM | modelled | `export_fab` |
| Netlist ↔ PCB completeness | checked | `phase_pcb_parity`: every physical, non-DNP netlist part must be on the `.kicad_pcb`; fails the compile unless `--allow-incomplete-pcb` |
| Board state at the end of a compile | checked | `phase_board_check`: KiCad DRC on the delivered board; shorts, missing connections and other errors are in the last log line, the post-report and the manifest. Reported, not enforced, in handoff (exit 0) |
| Part selection (parametric search) | modelled | numeric value equality, package as a whole token, voltage/power/current ratings never relaxed; unverifiable constraints reported. No vendor-specific fallback parts |
| Pin wiring in stdlib modules | modelled | by pin role from the selected part's pinout (`openhac.core.pin_roles`); missing names raise unless `pin_map=` is given |
| Footprint / pinout guessing | absent (by design) | no footprint from pin count, no pin functions from package, no 8-pin default; implicit pins opt-in (`OPENHAC_ALLOW_IMPLICIT_PINS=1`) |
| Assembler output | modelled | profiles as data: `jlc`, `generic` (MPN), or your own JSON (`--assembler path.json`). Files are always written; a JLC order also needs an LCSC code on every fitted part (see Part sourcing): 5 of 8 benchmark boards pass the JLC assembly check; the other 3 use parts JLC does not stock |
| Part sourcing (LCSC codes) | modelled | evidence only (`openhac.compiler.sourcing`): code on the part, catalog MPN, a versioned supplier snapshot for offline builds (`openhac/database/supplier_snapshot.json`, refreshed online by `scripts/refresh_supplier_snapshot.py`), exact-MPN JLC search when network is allowed; generic chip passives chosen by value, package, voltage rating and a stable dielectric. Ordering variants are listed, never picked; MPN / footprint package mismatches refused; catalog codes JLC contradicts are quarantined (`scripts/audit_catalog_codes.py`). Never invents a code. Offline benchmark: every part on 6 of 8 boards; the rest are parts JLC does not stock |
| Fab rules | modelled | bundled or user fab profile JSON; unknown profile is an error. Footprint holes below the fab's drill floor are enlarged where the copper stays inside its own exposed pad or clear of other pads (`fab_holes`), otherwise reported. Benchmark: 6 of 8 boards pass all three bundled fab profiles; the other 2 have unrouted connections |
| Duplicate refdes / same-name nets | checked | elaboration fails (`NetlistIntegrityError`) instead of dropping one |
| Autorouting | modelled | FreeRouting when installed (several jars alternate, best attempt kept); otherwise the board is left **unrouted** (no fake tracks). Inner planes and locked plane-fanout vias are placed first; keepouts protect fixed copper. Benchmark: class A/B boards (≤ 23 parts) route completely; 30–50 part boards leave 3–17 connections |
| Placement constraints | checked | `edge`, `distance_min`, `distance_max`, `exact_center` re-measured from the delivered `.kicad_pcb` (`constraint_verify`); fabrication fails on any miss; an unknown constraint kind is a compile error |
| Component placement | modelled | part-level: connectivity-driven positions and rotations, connectors on the board edge (mouth outward), decoupling caps and crystals moved onto their pins. A declared `Board(size_mm=...)` is a hard outline with mounting holes as obstacles; `Board.place_at` pins a footprint. Not congestion-aware; `distance_max` is re-measured but not yet enforced |
| IPC-356 / ODB++ | modelled | best-effort via kicad-cli when present |
| JLC CPL rotation offsets | modelled | footprint table + YAML override |
| Fiducials / panel | declared-only | `Board.add_fiducials` intent |
| IPC-2221 external/internal width | modelled | `ipc2221_width_mm` |
| Via ampacity | modelled | `vias_required` |
| Power-net current required (fab) | checked | PWR-022 |
| Routed geometry ampacity DRC | checked | best-effort when pcbnew present; the IPC-2221 width and via rules are carried into the delivered `.kicad_dru` and project |
| Copper pour connections | modelled | thermal-relief spokes sized to survive the zone fill; pads KiCad reports as `starved_thermal` get a solid connection |
| High-current pours | modelled | from ElectricalContext currents |
| Regulator dissipation | modelled | `ldo_dissipation_w` / buck helpers |
| Junction temperature (θJA) | checked | THM-001/002 |
| Thermal vias | declared-only | intent list |
| Controlled impedance | modelled | closed-form, quasi-static: microstrip (Hammerstad–Jensen), stripline (Wheeler), CPW/GCPW (exact elliptic); unreachable targets raise. Not EM-verified |
| Diff-pair geometry | modelled | IPC-2141A edge-coupled microstrip approximation (±10%); confirm with fab stackup tool |
| Diff-pair routing | modelled | width/gap recorded (FreeRouting routes the two nets separately); **length matching after routing**: the shorter net of each matched group gets a clearance-checked meander, and diff pairs with `length_match_mm` now get a KiCad skew rule so DRC checks the result. Matching waits for a net to be completely routed |
| EM field solve (S-params) | absent | no OpenEMS/FDTD integration |
| Decoupling distance | checked | SIG-012 when positions present |
| Decoupling / crystal load caps present | checked | from IR pin types and symbols (blocking in fabrication) |
| Creepage / clearance tables | modelled | a net whose **declared** voltage (`Net.set_voltage`, `declare_rail`, `declared_supply_voltages_v`) needs more than 0.2 mm gets a net class with that spacing, used by the router, the copper pours, plane fan-out, pair routing, length tuning and KiCad's DRC. The distances come from approximate tables **not yet rebuilt from IEC 60664-1 / IPC-2221B** (L4-STD-002). Nets joined to a high-voltage net but not declared themselves (a mains neutral at 0 V, the far side of a dropper resistor) are **not** recognised; every board above 60 Vdc / 30 Vrms carries a warning in the log, design report and the compile's last lines |
| Connectivity ERC (ERC-001/003) | checked | on the frozen CircuitIR; ERC-003 compares net voltage to pin domains and catalog voltage ratings |
| SPICE netlist + ngspice OP | modelled | sign-off gates. The deck builds and solves for passives, rails and modelled parts; MCUs and digital parts are omitted. The benchmark reports `incomplete` when nodes float or parts lack models (6 of 8 boards) |
| SPICE AC/tran validation | checked | parsers present; probe kinds optional |
| Monte Carlo / corners | modelled | temp sweep + MC scales (SPS-056) |
| Auto per-pin decoupling instantiate | declared-only | intents via CTX-002 |
| I2C pull-up solver | modelled | CTX-003 |
| Design report | modelled | DOC-001 markdown |
| Schematic readability | checked | `openhac.schematic.quality` scorer (overlaps, crossings, labels on symbols) plus KiCad ERC; 0 defects and 0 ERC errors on the benchmark boards |
| Benchmark result states | checked | `pass` / `fail` / `incomplete` / `not_run` per area; a phase that did not finish is never reported as 0 errors; regressions block CI |
<!-- capability-matrix:end -->

**Docs:** [USER_GUIDE.md](docs/USER_GUIDE.md), [WORKFLOW_SKIDL_ERA.md](docs/WORKFLOW_SKIDL_ERA.md) (place → lock critical → FR leftovers), [API_REFERENCE.md](docs/API_REFERENCE.md), [CAPABILITY_MATRIX.md](docs/CAPABILITY_MATRIX.md) (modelled / checked / declared-only), [3D_MODELS_AND_FOOTPRINTS.md](docs/3D_MODELS_AND_FOOTPRINTS.md).
**Internal/Spec:** [SCOPE.md](docs/internal/SCOPE.md), [IMPLEMENTATION_STATUS.md](docs/internal/IMPLEMENTATION_STATUS.md), [FABRICATION_READINESS_SPEC.md](docs/internal/FABRICATION_READINESS_SPEC.md) (Phase-2 code→fab gates), [SCHEMATIC_SIGN_OFF_SPEC.md](docs/internal/SCHEMATIC_SIGN_OFF_SPEC.md) (EE-stamped `.kicad_sch`), [PLACE_ROUTE_OPERATOR_SPEC.md](docs/internal/PLACE_ROUTE_OPERATOR_SPEC.md) (lock critical nets → FR leftovers → PCB place upgrades, **PRO-***), [SPICE_SIGN_OFF_SPEC.md](docs/internal/SPICE_SIGN_OFF_SPEC.md) (physics-correct analog simulate), [CATALOG_DEPTH_SPEC.md](docs/internal/CATALOG_DEPTH_SPEC.md) (catalog depth / 3D pointers / SPICE operator), [PRODUCTION_VALIDATION.md](docs/internal/PRODUCTION_VALIDATION.md) (ERC→DRC→Gerbers matrix).

Autorouting is **assistive** (not a substitute for HS/EMC review). Lock critical nets with `declare_no_autoroute_net` / `declare_net_route_role`; FreeRouting still routes other nets (**PRO-001…003**). See [WORKFLOW_SKIDL_ERA.md](docs/WORKFLOW_SKIDL_ERA.md) and SCOPE for **PCB-007**.
Compilation is isolated and thread-safe via `with DesignContext():`, with native Circuit Intermediate Representation (`CircuitIR`) acting as the hermetic single source of truth.

---

## Requirements

- **Python** 3.11+
- **KiCad** 8/9/10 with **Python bindings** (`import pcbnew`) for layout/schematic — not only `kicad-cli` on `PATH`
- **Footprint libraries:** set `KICAD8_FOOTPRINT_DIR`, `KICAD9_FOOTPRINT_DIR`, `KICAD10_FOOTPRINT_DIR`, or `KICAD_FOOTPRINT_DIR` to the directory that contains `*.pretty` trees (e.g. `/usr/share/kicad/footprints` on Linux)
- **ngspice (optional):** on `PATH` for `--run-ngspice` (`simulate` or `compile`) and required for `--spice-signoff`
- **FreeRouting (optional):** JRE + `FREEROUTING_JAR`. KiCad **9** has no `kicad-cli pcb export-dsn`; OpenHaC falls back to `pcbnew.ExportSpecctraDSN` / `ImportSpecctraSES` for the DSN/SES round trip.

---

## Install

From the repo root:

```bash
pip install -r requirements.txt
pip install -e .
pip install -e ".[dev]"   # optional: tests, ruff, mypy
```

`pip install -e .` installs the `openhac` console script (often into `~/.local/bin` on Linux). If the shell says `openhac: command not found`, add that directory to `PATH` **or** use the module form (works from the repo without the script):

```bash
export PATH="$HOME/.local/bin:$PATH"
python3 -m openhac --help
```

`python3 -m openhac …` is equivalent to `openhac …` everywhere below.

Runtime deps: **`requirements.txt`**. Package metadata / extras: **`pyproject.toml`**. CI pins: **`requirements.lock`**. Copy **`.env.example`** → **`.env`** for vendor keys, DB path, and FreeRouting (loaded automatically by the CLI).

---

## Environment (quick reference)

| Variable | Purpose |
|----------|---------|
| `OPENHAC_DB_PATH` | SQLite catalog path (default under `openhac/database/`) |
| `OPENHAC_API_CACHE_PATH` / `OPENHAC_CACHE_DB` | Vendor API cache SQLite path (default `~/.cache/openhac/`; not in-repo) |
| `OPENHAC_SKIP_LAYOUT` | Skip PCB layout + autoroute (netlist/BOM/manifest only) |
| `OPENHAC_COMPILE_GOAL` | `handoff` vs stricter `fabrication` |
| `OPENHAC_NO_NETWORK` | `1` = deny vendor/network enrich (CI / fabrication default under `--production`) |
| `OPENHAC_ALLOW_NETWORK` | `1` = allow network even under `fabrication` (escape hatch) |
| `OPENHAC_LEGACY_SKIDL` | `1` = use SKiDL `builtins.default_circuit` instead of native SoT |
| `OPENHAC_DETERMINISTIC` | More stable outputs for CI/golden tests |
| `FREEROUTING_JAR` | Path to FreeRouting `.jar`, or several separated by `:` (routing attempts alternate between them and the best result is kept; recommended: 2.2.4 and 2.1.0, see [ADR 0001](docs/adr/0001-hybrid-routing.md)) |
| `KICAD9_FOOTPRINT_DIR` / `KICAD8_FOOTPRINT_DIR` | Footprint search roots |
| `OPENHAC_STRICT_FOOTPRINT_PIN_PAD` | `1` = fail compile when a netted pin has no matching footprint pad (PCB-002); same idea as `--strict-footprint-pads` |
| `OPENHAC_ENRICH_STRICT_PINOUT_PADS` | `1` = when merging enriched pinouts, require pad names to line up with the KiCad footprint (stricter than default) |
| `OPENHAC_CATALOG_OVERLAY` | Pathsep-separated files/dirs of JSON catalog overrides (see `openhac/database/package_catalog_overlays/README.md`) |
| `OPENHAC_NO_BUNDLED_CATALOG_OVERLAYS` | `1` = do not merge bundled `package_catalog_overlays/*.json` (use your own overlays only) |
| `OPENHAC_PRODUCTION_SCHEMATIC` | `1` = keep schematic export when using `--production` (default off) |
| `OPENHAC_SCHEMATIC_SIGNOFF` | `1` = same as CLI `--schematic-signoff` (export + KiCad ERC + SSO gates) |
| `OPENHAC_SCHEMATIC_PLACE` | Schematic **symbol XY** placer only: `structured` (default: real symbol geometry, passives clustered on their IC's pins, decoupling caps in a row beside the IC they serve, modules in signal-flow columns sized for a landscape sheet), `affinity` or `columns` (earlier placers). Does **not** change SSO-022 fanout/labels, PCB place, or electrical SoT. |
| `OPENHAC_SCHEMATIC_PASSIVE_WIRES` | `0` = disable **SSO-023** short wires from nearby passives / decoupling caps (default on). |
| `OPENHAC_SCHEMATIC_PASSIVE_WIRE_MM` | Max pin-to-pin distance (mm) for SSO-023 local wires (default `45.72`). |
| `OPENHAC_SPICE_SIGNOFF` | `1` = same as CLI `--spice-signoff` (Kirchhoff deck + ngspice + probes/benches) |
| `OPENHAC_SPICE_VENDOR_DIR` | Directory of vendor `.lib` / `.subckt` files (not shipped in git) |
| `OPENHAC_ALLOW_BEHAVIORAL_SPICE_MODELS` | `1` = allow `kind=behavioral` models under spice sign-off (not physics-correct) |

Vendor API variables (DigiKey, Mouser, TME, JLC) are documented in **`.env.example`**. Fabrication export also uses KiCad env vars as usual.

---

## Quick start

**1. Optional — sync JLC/LCSC-oriented parts into SQLite** (one-time or periodic):

```bash
python3 -m openhac.database.sync_jlc
```

**2. Optional — seed a small baseline** (`python3 -m openhac.database.seed_data`).

**3. Compile** a design that defines a top-level `board`:

```bash
python3 -m openhac doctor --strict-layout   # optional preflight
openhac compile my_design.py --name my_board -o out/
```

See **`openhac compile` flags and examples** below. The authoritative list is `openhac compile --help`.

**FreeRouting:**

```bash
export FREEROUTING_JAR=/path/to/freerouting.jar
```

**Fabrication (Gerbers / drill / position)** after you have a `.kicad_pcb`:

```bash
openhac export fab my_board.kicad_pcb -o ./gerbers --zip

# Can it be ordered? Fab files + every fab profile + every assembler profile (exit 1 on failure)
openhac export check my_board.kicad_pcb -o ./order-check
openhac export check my_board.kicad_pcb -o ./order-check --fab jlc --assembler jlc

# After moving footprints in KiCad: re-export DSN with IPC widths (does not re-place)
openhac export dsn my_board.kicad_pcb
```

**Phase-2 fab gate check** (unit gates + FAB-001/003 negatives + known-good place/Gerbers when KiCad is present):

```bash
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_fab_gates.py
# CI layout job:
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_fab_gates.py --require-layout
```

**Full software production validation** (native ERC/DRC → schematic ERC → place → FreeRouting → PCB DRC → Gerbers):

```bash
# Logic-only (no pcbnew)
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_production.py --logic-only

# Full claim (needs KiCad + Java + FreeRouting JAR)
export FREEROUTING_JAR=/path/to/freerouting-2.2.4.jar   # or:
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_production.py --require-all --fetch-freerouting
```

Matrix: [docs/internal/PRODUCTION_VALIDATION.md](docs/internal/PRODUCTION_VALIDATION.md).  
Golden board: `tests/fixtures/fab_golden_board.py` (also mirrored at `examples/fab_golden_resistor_bridge.py`).

**Complex multi-IC stress boards** (fab matrix + optional LCSC live-API board):

```bash
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_complex_boards.py --place
python3 scripts/ci_validate_complex_boards.py --api --only lcsc_api_mixed   # live jlcsearch
```

Default fab-matrix examples: `complex_esp32_devkit_node.py`, `complex_stm32_can_node.py`, `complex_rs485_node.py`, `complex_esp32c3_usb_node.py`, `complex_sensor_hub.py`, `complex_industrial_mesh_gateway.py`, `complex_amr_compute_brick.py`, `complex_lcsc_api_mixed_node.py`.

Additional boards (not all in the default `--production` matrix):

| Example | Notes |
|---------|--------|
| `complex_grid_edge_rtu.py` | Catalog from `complex_grid_edge_rtu.openhac.json` (not `_offline_parts`) |
| `complex_bess_plant_controller.py` | BESS plant controller; optional `complex_bess_plant_controller.openhac.json` |
| `complex_cea_farm_controller.py` | CEA / farm controller |
| `complex_rp2040_minimal.py` | Raspberry Pi's published RP2040 minimal design (QFN-56 0.4 mm on 2 layers, 12 supply decoupling caps, QSPI flash, 12 MHz crystal, USB FS, all 30 GPIOs to headers, multi-sheet). The limit-test board: it compiles hands-off with 0 DRC/ERC/schematic errors but routes only partially (about 60 connections left unrouted) |
| `complex_uno_r3.py` | UNO R3-class board after the published open-hardware design: ATmega328P (DIP-28) plus ATmega16U2 (QFN-32) USB bridge, USB-B and barrel jack on the left edge, shield headers top and bottom, op-amp power switch, resistor packs, the declared 68.58 x 53.34 mm outline and UNO mounting holes, 2 layers. Places all 48 parts inside the real outline with 0 DRC and ERC errors; shield headers pinned at the exact UNO positions; routing leaves 7-17 connections open (varies per FreeRouting run) |
| `complex_zx7_400mini_welder.py` | Multi-sheet ZX7-400MINI LCD welder interconnect (structured placement + SSO-023 smoke) |

See the “Complex multi-IC boards” section in PRODUCTION_VALIDATION.md.

### JLC / LCSC boards — simple workflow

Use this when your design uses LCSC/JLC parts.

1. **Compile** — `openhac compile my_design.py -o build`. If the board ships `{stem}.openhac-seed.json` or `{stem}.openhac.json` (seed / vendor cassettes / overlays), those files load before `Component()` runs. That is the default path.
2. **Footprints** — Set `KICAD*_FOOTPRINT_DIR` so every `*.kicad_mod` your BOM references can be found (see Requirements above).
3. **Warehouse catalog (optional)** — `openhac sync` fills passives/ICs you did not seed. Not required for boards that ship a sidecar. Depth report: `openhac catalog coverage`.
4. **3D / EasyEDA (optional, needs network)** — `--auto-enrich-board` after the board already constructed. Forbidden under `--production`.
5. **Catalog overlays** — Bundled JSON under `openhac/database/package_catalog_overlays/` merges on read. Project extras: `catalog_overlays/` next to the script, `--catalog-overlay`, or `OPENHAC_CATALOG_OVERLAY`.

Example:

```bash
openhac compile my_design.py -o build
```

### 3D Model & Footprint Automation

OpenHaC can automatically download 3D models and generate footprints for LCSC parts that lack them in the local database.

- **Prefetch (before `--production`)**: `openhac catalog prefetch-3d board.py` (forbidden under `OPENHAC_NO_NETWORK`). STEP/WRL stay out of git. KiCad pack meshes stay `${KICAD9_3DMODEL_DIR}`; missing pack bodies are `~/.kiro/openhac/3d_models/<Lib>/<Footprint>.step` (bundled map, catalog LCSC, or jlcsearch by MPN).
- **Trigger**: Run with `--auto-enrich-board`. If a part has a JLC SKU (e.g., `C6396158`) but no verified footprint or missing 3D model, OpenHaC will:
    1.  Fetch the footprint and 3D model from EasyEDA.
    2.  Convert them to KiCad formats (`.kicad_mod`, `.step`).
    3.  Store them in `~/.kiro/openhac/easyeda_generated.pretty/` and `~/.kiro/openhac/easyeda_generated.3dshapes/`.
    4.  Update the project's `fp-lib-table` to include the `easyeda_generated` library.
    5.  Link the absolute path of the `.step` model to the component in the `.kicad_pcb`.

- **Persistence**: Assets are cached in your home directory (`~/.kiro/openhac/`) and reused across projects. If a cached 3D model file is deleted, OpenHaC will re-download it on the next compile.

Detailed documentation: [docs/3D_MODELS_AND_FOOTPRINTS.md](docs/3D_MODELS_AND_FOOTPRINTS.md).

### Offline demo (no vendor APIs required)

If JLC/vendor APIs are blocked/rejected, you can still compile a “presentable” design by **seeding** the SQLite catalog from a JSON file and compiling with layout disabled.

```bash
OPENHAC_SKIP_LAYOUT=1 openhac compile examples/complex_iot_edge_node_jlc_only.py \
  -o build --name iot_edge --no-route --no-schematic \
  --pre-seed-file seeds/demo_components.json
```

### Schematics (placement + local wires)

Schematic **symbol XY** is separate from PCB place and from electrical SoT:

| Knob | Default | Role |
|------|---------|------|
| `OPENHAC_SCHEMATIC_PLACE` | `structured` | Geometry-aware placement: anchors (ICs, connectors) with their 2-pin parts attached to the pin they serve, reference/value on a pin-free side, power symbols pointing away from the body. `affinity` / `columns` select the earlier placers. |
| `OPENHAC_SCHEMATIC_BLOCK_PLACE` | `graph` | How module blocks are arranged on a sheet: `graph` (by connections; connectors on the left/right edge) or `columns` (fixed flow columns). |
| `OPENHAC_SCHEMATIC_PASSIVE_WIRES` | on | Short ortho / L wires from nearby 2-pin passives and decoupling caps to an IC (**SSO-023**). Set `0` for SSO-022 labels-only. |
| `OPENHAC_SCHEMATIC_PASSIVE_WIRE_MM` | `45.72` | Max pin-to-pin distance (mm) for SSO-023. |
| `OPENHAC_SCHEMATIC_MULTI_SHEET` | auto (≥25 parts) | Force multi-sheet with `=1`, or single-sheet with `OPENHAC_SCHEMATIC_SINGLE_SHEET=1`. |

Fanout policy (**SSO-022**) is unchanged: fanout ≥ 3 → net labels (ICs keep labels); fanout 2 → axis-aligned wire when possible. SSO-023 does **not** draw spanning trees across the sheet. Text overlap / `C?`/`U?` refs still need KiCad annotate / nudge — not auto-solved.

Smoke (netlist + schematic, no PCB):

```bash
# RS-485 node (structured placement + passive wires)
OPENHAC_NO_NETWORK=1 \
  openhac compile examples/complex_rs485_node.py --name rs485 -o /tmp/openhac_rs485 --skip-layout

# ZX7 welder (multi-sheet)
OPENHAC_NO_NETWORK=1 OPENHAC_SCHEMATIC_MULTI_SHEET=1 \
  openhac compile examples/complex_zx7_400mini_welder.py --name zx7_400mini_welder \
  --target-kicad 10 --compile-goal handoff --no-route --skip-layout -o /tmp/openhac_zx7
```

Spec: [SCHEMATIC_SIGN_OFF_SPEC.md](docs/internal/SCHEMATIC_SIGN_OFF_SPEC.md). Guide: [USER_GUIDE.md](docs/USER_GUIDE.md).

**PCB place / FreeRouting operator path (job spec):** lock critical nets and autoroute leftovers; first-pass edge connectors + keepout obstacles — [PLACE_ROUTE_OPERATOR_SPEC.md](docs/internal/PLACE_ROUTE_OPERATOR_SPEC.md) (**PRO-***). FreeRouting remains assistive, not SI/EMC sign-off.

---

## `openhac compile` flags

Run `openhac compile --help` for the full list. Common flags:

| Flag | Purpose |
|------|---------|
| `script` | Path to the hardware `.py` file (required). |
| `-o`, `--output-dir` | Directory for netlist, BOM, PCB, manifest, schematic, project. |
| `--name` | Project basename (default: script stem). |
| `--no-route`, `--no-autoroute`, `--skip-autoroute` | Same behavior: skip FreeRouting / autorouter. PCB placement still runs (unless `--skip-layout`) and writes `{name}.dsn` with IPC-2221 current widths for KiCad or an external router. |
| `--freerouting-gui` | Show the FreeRouting Java GUI while routing (default is headless). Same as `OPENHAC_FREEROUTING_GUI=1`. |
| `--no-freerouting-gui` | Force headless FreeRouting for this run (overrides `.env`). |
| `--skip-layout` | Skip `pcbnew` PCB generation and autoroute (sets `OPENHAC_SKIP_LAYOUT=1` for the run). |
| `--no-schematic` | Skip `.kicad_sch` / `.kicad_pro` export. |
| `--schematic-strict` | Documentation-grade schematics: forbid implicit pins (sets `OPENHAC_SCHEMATIC_STRICT=1`). |
| `--compile-goal` | `handoff` or `fabrication` (stricter gates). |
| `--bbox-padding-mm` | Extra mm around footprint bboxes for clamp, de-overlap, and fit checks (default `0.5`). |
| `--deoverlap-iters`, `--deoverlap-step-mm` | De-overlap post-process knobs (defaults `200` and `0.75`). |
| `--strict-footprint-pads` | Fail compile if any netted pin has no matching pad on the KiCad footprint (PCB-002); same as `Board(strict_footprint_pin_pad_match=True)` or `OPENHAC_STRICT_FOOTPRINT_PIN_PAD=1`. |
| `--allow-risky-parts` | Allow low-confidence JIT symbol/footprint guesses. |
| `--strict-kicad` | Fail if KiCad symbols cannot load. |
| `--strict-jit` | Stricter JIT unless combined with `--allow-risky-parts`. |
| `--production`, `--strict` | Fabrication-oriented umbrella: fab compile goal, pad-strict, verified parts, `OPENHAC_NO_NETWORK`, schematic off unless `OPENHAC_PRODUCTION_SCHEMATIC=1`. |
| `--require-verified-parts` | Fail if unverified JIT parts are present. |
| `--kicad-erc` | After schematic export, run `kicad-cli sch erc`. |
| `--schematic-signoff` | SSO: EE-stamped `.kicad_sch` (library/pinout symbols, graph parity, `kicad-cli sch erc`). Forces schematic export even under `--production`. |
| `--spice-signoff` | After compile, write a Kirchhoff `.cir` and fail-closed ngspice sign-off (same as `openhac simulate --spice-signoff`). Implies `--run-ngspice`. Does **not** follow from `--production`. Digital cores and connectors are omitted; analog ICs still need models. |
| `--spice-island MODULE` | Repeatable. Restrict sign-off to these module names (power/analog island). |
| `--run-ngspice` | After compile, write `{name}.cir` and run ngspice (handoff deck; not physics-correct for unmodeled ICs). |
| `--spice-vendor-dir` | Vendor `.lib` directory for this run (`OPENHAC_SPICE_VENDOR_DIR`). |
| `--kicad-erc-json` | With `--kicad-erc`, ERC report as JSON. |
| `--kicad-symbol-dir`, `--kicad-symbol-dirs`, `--kicad-footprint-dir` | Override KiCad search paths for this run. |
| `--release-tag`, `--build-profile`, `--bom-profile` | Manifest metadata. |
| `--zip-release`, `--zip-release-path` | Bundle outputs into a zip. |
| `--deterministic` | Set `OPENHAC_DETERMINISTIC=1` for more stable artifacts. |
| `--manifest-sha256-sidecar` | Write manifest `.sha256` sidecar. |
| `--sync-jlc-before`, `--sync-jlc-categories` | Run JLC catalog sync before compile. |
| `--pre-seed-file` | Seed the DB from JSON before compile. |
| `--pre-enrich-json`, `--pre-enrich-vendor`, `--pre-enrich-limit` | Batch enrich from JSON before compile. |
| `--auto-enrich-board`, `--auto-enrich-vendor`, `--auto-enrich-limit` | Discover missing DB metadata and enrich after loading the board. |

**Environment (not on the CLI):** placement (`OPENHAC_PLACEMENT_*`), PCB overlap checks (`OPENHAC_PCB_CHECK_FP_OVERLAP`, `OPENHAC_FP_OVERLAP_CLEARANCE_MM`), strict pin↔pad (`OPENHAC_STRICT_FOOTPRINT_PIN_PAD`), schematic spacing / embed (`OPENHAC_SCHEMATIC_*`), FreeRouting timeout (`OPENHAC_FREEROUTING_TIMEOUT_S`). See **`.env.example`**. Compile also writes **`*.openhac-pin-pad-report.json`** (preflight pin keys vs `.kicad_mod` pads) when layout runs.

Schematic readability defaults (see **Schematics** above for placement / SSO-023):

- **Multi-sheet**: auto-enabled when part count ≥ `OPENHAC_SCHEMATIC_MULTI_SHEET_MIN_PARTS` (default 25). Force on with `OPENHAC_SCHEMATIC_MULTI_SHEET=1`, or force single-sheet with `OPENHAC_SCHEMATIC_SINGLE_SHEET=1`.
- **Strict schematic pinout**: set `OPENHAC_SCHEMATIC_STRICT=1` (or `--schematic-strict`) to block implicit pins (recommended for documentation builds).
- **Placement**: `OPENHAC_SCHEMATIC_PLACE=structured` (default), `affinity` or `columns`.
- **Readability is measured**: `openhac.schematic.quality.assess_schematic(path)` counts overlapping text, symbols, text over symbols, wires through symbols and off-frame parts; `scripts/benchmark.py` reports it per board.
- **Passive local wires**: on by default; `OPENHAC_SCHEMATIC_PASSIVE_WIRES=0` restores labels-only.

Auto board sizing (when `Board(size_mm=None)`):

- OpenHaC will attempt a **tight deterministic pack** using pcbnew footprint bounding boxes, then set the board outline to the packed extents plus margin.
- If pcbnew/footprints are unavailable, it falls back to a conservative module-area heuristic.
- Knobs:
  - `OPENHAC_AUTO_BOARD_PACK_COLS`: optional fixed column count for packing (default: `ceil(sqrt(N_parts))`)
  - `OPENHAC_AUTO_BOARD_MARGIN_FACTOR`: default `1.15`
  - `OPENHAC_AUTO_BOARD_MIN_EDGE_MARGIN_MM`: default `5.0`
  - `OPENHAC_PLACEMENT_FP_GAP_MM`: gap between packed footprints (default `1.0`)
  - `OPENHAC_PCB_GLOBAL_PLACE`: place every footprint from its connections (positions and rotations, connectors on the board edge, room reserved beside IC pins) instead of shelf-packing parts inside module rectangles (default `1`; boards with an artwork overlay, or with keepouts / mounting holes and no declared outline, keep the module floorplan)
  - `OPENHAC_SOURCING`: fill missing LCSC codes before the BOM is written, from evidence only (code on the part, catalog MPN, catalog value + package + voltage rating for generic chip passives, or an exact-MPN JLC search when network is allowed); MPN/footprint package mismatches are refused; decisions in `<project>.openhac-sourcing.json` (default `1`)
  - `Board.place_at(part, x_mm, y_mm, rotation_deg)`: pin a footprint to board coordinates on a declared outline (shield headers, enclosure connectors); it is locked and placement works around it
  - `OPENHAC_PCB_FIXED_OUTLINE`: treat a declared `Board(size_mm=...)` as the real outline: every part stays inside it with a 0.5 mm edge margin, connectors with `constrain_edge` sit on the board's own edges, declared mounting holes stay at their coordinates and block placement, and the board grows (with a warning naming the parts) only when they cannot fit (default `1`; `0` shrink-wraps the outline to the parts as before)
  - `OPENHAC_PCB_PIN_AFFINITY`: after packing, move decoupling caps beside the supply pins they serve, crystals to XIN/XOUT and small passives beside the pad they connect to (default `1`; `0` disables)
  - `OPENHAC_PAIR_PLACEMENT`: keep a declared differential pair's series parts side by side in pin order, and the space straight out from its IC pins free of other parts (default `1`; `0` disables)
  - `OPENHAC_PAIR_PREROUTE`: route electrically long declared pairs coupled and locked before FreeRouting; short pairs and any pair it cannot route cleanly are left to FreeRouting, with the reason in `<board>.openhac-pair-routes.json` (default `1`; `0` disables)

### Examples

```bash
# Default-style compile with outputs under ./build
openhac compile my_design.py -o build --name my_board

# Fast iteration: place PCB + schematic, skip autorouting
openhac compile my_design.py -o build --no-autoroute

# Autoroute with the FreeRouting Java window (default is headless)
openhac compile my_design.py -o build --freerouting-gui

# Same as above (aliases)
openhac compile my_design.py -o build --skip-autoroute

# Netlist / BOM / manifest only (no PCB, no route)
openhac compile my_design.py -o build --skip-layout

# Stricter fabrication pipeline (offline + pad-strict + verified parts; no schematic by default)
openhac compile my_design.py -o build --compile-goal fabrication --production --no-route

# Fail on pin↔footprint pad mismatches before pcbnew (fix DB pinout vs footprint)
openhac compile my_design.py -o build --strict-footprint-pads

# De-overlap and padding when footprints still crowd
openhac compile my_design.py -o build --bbox-padding-mm 1.0 --deoverlap-iters 400 --deoverlap-step-mm 1.0

# Schematic ERC, then optional JSON report
openhac compile my_design.py -o build --kicad-erc --kicad-erc-json

# Schematic-only iteration (structured place + SSO-023; no PCB)
openhac compile my_design.py -o build --skip-layout

# After PCB compile, analog-island SPICE into the same -o dir
openhac compile my_design.py -o build --spice-signoff --spice-island Ldo3V3 --spice-vendor-dir spice_vendor/

# Release bundle
openhac compile my_design.py -o dist --zip-release --release-tag v1.0.0

# Deterministic artifacts + manifest sha256 sidecar
openhac compile my_design.py -o out --deterministic --manifest-sha256-sidecar
```

---

## `openhac simulate` and ngspice

`openhac simulate board.py` writes a SPICE deck (`{name}.cir`). `openhac compile … --run-ngspice` / `--spice-signoff` does the same after a successful compile, into the compile `-o` directory. That handoff deck may be unsolvable; generic IC value lines are not physics-correct. Add `--run-ngspice` to execute it, or `--spice-signoff` for the fail-closed analog gate (implies ngspice). See [SPICE_SIGN_OFF_SPEC.md](docs/internal/SPICE_SIGN_OFF_SPEC.md).

```bash
# Handoff deck + batch ngspice (log next to the .cir)
python3 -m openhac simulate examples/sso041_signoff_node.py --run-ngspice -o build --name myboard

# Fail-closed sign-off (ngspice required; writes audit JSON)
python3 -m openhac simulate examples/sso041_signoff_node.py --spice-signoff -o build --name myboard
```

**Where the solver output is:**

| Artifact | Default path |
|----------|----------------|
| Deck | `build/myboard.cir` |
| ngspice batch log | `build/myboard.cir.ngspice.log` (`--ngspice-log PATH` to override) |
| Sign-off audit | `build/myboard.openhac-spice-signoff-audit.json` (`op_voltages`, probes, `coverage`, `ngspice_log`) |

Read the log with `less build/myboard.cir.ngspice.log`. Run the solver yourself:

```bash
ngspice -b -o out.log build/myboard.cir    # batch
ngspice build/myboard.cir                  # interactive
```

Vendor macromodels stay on disk under `OPENHAC_SPICE_VENDOR_DIR` (or `--spice-vendor-dir`); git does not ship proprietary `.lib` files. Operator path: drop the `.lib` in that directory → overlay JSON with sha256/`pin_map` → `openhac spice verify-vendor-dir` → `--spice-signoff`. Coverage without ngspice: `openhac spice coverage board.py`. Analog island: `examples/spice_island_golden.py`. Do not curl a `.lib` from the compiler.

---

## OpenHaC v2 HDL & Compiler Usage

### 1. Strongly-Typed Modules & Protocols
```python
from openhac import (
    Module, Input, Output, Signal,
    I2C, UART, PowerDomain, DigitalDomain
)

class EnvironmentalSensor(Module):
    def __init__(self):
        super().__init__("BME280_Node")
        # Typed standard interfaces with automatic peripheral orientation
        self.i2c = I2C().as_peripheral()
        self.vcc = Signal[Input](domain=PowerDomain(3.3))
        self.alert = Signal[Output](domain=DigitalDomain(3.3))
```

### 2. Generative Passive Synthesis Solvers
```python
from openhac import VoltageDividerModule, solve_rc_lowpass, solve_buck_converter

# Synthesize an optimal standard E96 resistor divider for 5V -> 3.3V (<1% error)
divider = VoltageDividerModule(vin=5.0, vout=3.3, i_max=1e-3, series="E96")

# Calculate optimal standard passives for a 10 kHz RC low-pass filter
rc = solve_rc_lowpass(fc=10_000.0, series_r="E24", series_c="E12")
print(rc.r_formatted, rc.c_formatted)  # e.g., 1.6k, 10nF

# Continuous conduction mode passive sizing for a buck converter
buck = solve_buck_converter(
    vin_min=10.0, vin_max=14.0, vout=3.3, iout_max=2.0, fsw_hz=500e3
)
print(buck.l_formatted, buck.c_out_formatted)  # e.g., 10uH, 22uF
```

### 3. First-Class Layout Constraints & KiCad Rules
```python
from openhac import (
    Board, DifferentialPairConstraint, ClearanceConstraint, constraint
)

class HighSpeedController(Board):
    @constraint
    def enforce_high_speed_rules(self):
        return [
            # 90-ohm USB differential pair with controlled gap and skew
            DifferentialPairConstraint(
                net_p="USB_DP", net_n="USB_DM",
                target_impedance_ohms=90.0, min_gap_mm=0.15, max_skew_ps=5.0
            ),
            # 1.5mm high-voltage creepage clearance
            ClearanceConstraint(min_clearance_mm=1.5, netclass_a="HighVoltage"),
        ]
```

### 4. Circuit Elaboration & FPGA Co-Design
```python
from openhac import DesignContext, elaborate
from openhac.compiler import export_fpga_bundle, generate_kicad_dru

# Hermetic scoped elaboration
with DesignContext("my_board") as ctx:
    board = HighSpeedController(size_mm=(60, 40), layers=4)
    # ... add modules and connections ...
    
    # Elaborate into immutable Circuit Intermediate Representation (CIR)
    cir = elaborate(board=board)
    print(cir.stats())
    
    # Generate KiCad 8/9 custom DRC rules (.kicad_dru)
    generate_kicad_dru(cir.constraints, out_path="build/my_board.kicad_dru")
    
    # Export FPGA constraints (.xdc for Vivado, .cst for Gowin, .pdc for Lattice, .qsf for Quartus)
    export_fpga_bundle(cir, fpga_refdes="U1", out_dir="build/fpga/")
```

### 5. Classic Board Compilation
```python
from openhac.core import Board
from openhac.stdlib.power import XT60_Input, LDO_5V
from openhac.stdlib.mcu import ESP32_WROOM

board = Board(size_mm=(60, 40), layers=2)
power, ldo, mcu = XT60_Input(), LDO_5V(), ESP32_WROOM()
board.add_module(power)
board.add_module(ldo)
board.add_module(mcu)
board.connect(power.v_out, ldo.v_in)
board.connect(ldo.v_out, mcu.power)

board.compile(project_name="my_board", generate_bom=True, auto_route=True, export_schematic=True)
```

Preflight: `openhac doctor --json` (add `--strict-layout`, `--strict-routing`, etc. as needed).

---

## LaTeX report

Long-form write-up: `docs/internal/report/`. Build PDF: `python3 scripts/build_latex_report.py` (needs a LaTeX engine).

---

## Development / CI

```bash
pip install -e ".[dev]"
ruff check openhac tests
# Hard gate (FAB-050): core + placement/layout + schematic IR + spice_gen + compile_pipeline
mypy openhac/core openhac/compiler/pcb_placement.py openhac/compiler/layout_gen.py \
  openhac/schematic/ir.py openhac/compiler/spice_gen.py openhac/compiler/compile_pipeline.py \
  --ignore-missing-imports --follow-imports=silent
OPENHAC_NO_NETWORK=1 pytest tests/ -q
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_fab_gates.py   # optional locally; required in kicad-fab-golden job
OPENHAC_NO_NETWORK=1 python3 scripts/ci_validate_production.py --require-all --fetch-freerouting  # full ERC→DRC→Gerbers
```

GitHub Actions runs the above plus KiCad schematic ERC, layout smoke, fab golden, and **kicad-production-validation** jobs. See `.github/workflows/ci.yml`.

### Hands-off benchmark

The project's goal is that nobody lays out the board: you write the design, the compiler places, routes and draws the schematic. `scripts/benchmark.py` measures that on the reference boards in `benchmarks/boards.json`: parts placed, KiCad DRC errors and unconnected items, vias, board area, ERC errors and schematic readability defects.

```bash
# needs an interpreter with KiCad's pcbnew (usually the system python3) and FREEROUTING_JAR
python3 scripts/benchmark.py -o /tmp/bench --baseline benchmarks/baseline.json --check
python3 scripts/benchmark.py -o /tmp/bench --network     # include boards that download footprints
```

Runs are hermetic and headless: the benchmark sets `OPENHAC_NO_DOTENV=1` (a local `.env` does not tune the results) and never opens the FreeRouting window. Each board also gets a SPICE operating point (`spice_ok`, unmodelled parts, floating nodes). A change that makes any board worse than `benchmarks/baseline.json` fails `--check`; `--update-baseline` records an improvement. Routed-copper numbers vary a little between runs because FreeRouting 2.x is not deterministic (the compiler keeps the best of `OPENHAC_ROUTE_ATTEMPTS` routes); placement, schematic and ERC results are reproducible.

---

## Errors

Common compiler exceptions live in `openhac.core.exceptions`, `openhac.core.base`, and `openhac.compiler.rule_check` — e.g. floating/unconnected nets, driver contention (`ERC-001`), floating input (`ERC-002`), domain mismatch (`ERC-003`), interface not wired, power budget, FreeRouting missing/failed, layout/schematic failures, DRC violations, risky JIT lookups, fabrication pin/footprint refusals (FAB-001/003). See docstrings and tests for details.

---

## Repository Layout

```
openhac/
  core/           # Base Component, Module, Board, DesignContext, Protocols, Domains, Constraints
  ir/             # Circuit Intermediate Representation (CircuitIR, ComponentNode, NetNode, ConstraintNode)
  compiler/       # Elaborator, DRC/ERC rules, parametric solvers, FPGA exporter, KiCad rules, netlist, layout, SPICE
  schematic/      # Schematic IR, structured place, fanout (SSO-022), passive wires (SSO-023), quality metric, KiCad emit
  stdlib/         # Standard library hardware modules (MCU, Power, Sensors, Interfaces)
  database/       # SQLite catalog, sync_jlc, seed, 3D model fills
tests/            # Unit tests (protocols, CIR, synthesis, DRC, fab gates, schematic layout)
scripts/          # CI smoke, fab gate validator, report build
examples/         # Sample boards and reference implementations
docs/             # Specifications, architecture, user guides
seeds/            # Optional SQLite seed JSON for offline demos
```

---

## License

Open source — see **LICENSE**.
