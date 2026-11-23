# OpenHaC software architecture (maintainer notes)

This document captures **cross-cutting software design** that complements numbered items in [PRODUCTION_READINESS_SPEC.md](./PRODUCTION_READINESS_SPEC.md) (Phase-1), [FABRICATION_READINESS_SPEC.md](./FABRICATION_READINESS_SPEC.md) (Phase-2), and [SPICE_SIGN_OFF_SPEC.md](./SPICE_SIGN_OFF_SPEC.md) (**SPS-***).

## Compile context (no global `Component` stomp)

- **`Board.__init__` does not set** `Component.require_kicad_symbols` or `Component.strict_jit_lookups`. Sequential `Board(...)` constructions in one process no longer flip class-wide behavior.
- **`openhac.core.compile_context`**: `Board.compile` / `Board.simulate` install an `OpenHaCCompileContext` (contextvars) for **allow-risky** resolution during those calls.
- **Host board on modules**: `Board.add_module` stamps `_openhac_host_board` on the module subtree. **`Module.add_part("Generic")`** constructs a `Component` with `parent_module=self` so **`board.strict_kicad` / `strict_jit_lookups`** apply **during** `Component.__init__`. Plain `module.add(Component(...))` still runs `Component.__init__` before the module link exists; for strict-at-construction behavior, prefer **`add_part`** or pass **`parent_module=`** (keyword-only).
- **CLI** still may set **`Component` class attributes** before executing the user script (legacy path); it also copies **`--strict-kicad` / `--production` / `--strict-jit`** onto the **`board` instance** before `board.compile(...)`.

## Hardware tree iteration

- **`Module.__iter__`** yields direct children. **ERC/DRC** walks use `for child in module:` instead of hard-coding only the attribute name `components` on internal walks (subclasses can override `__iter__` for alternate storage).

## Compile pipeline

- **`openhac.compiler.compile_pipeline`**: ordered phases (`CompileState`, `DEFAULT_COMPILE_PHASES`) invoked from `Board.compile`. Easier to test and to swap phases later.

## Schematic pin order

- **`schematic_gen`**: non-numeric pin numbers use an **alphanumeric natural key** (e.g. **A2** before **A10**) to reduce crossing-wire risk from arbitrary ordering.
- Debug toggle: set **`OPENHAC_SCHEMATIC_STUB_ONLY=1`** to force stub-only pin offsets (ignore `.kicad_sym` pin `(at)` positions) for deterministic baselines / bisecting endpoint movement.

## JIT / API matching

- **`api_fallback._query_matches_item`**: optional **category slug** alignment when the API returns category metadata; **word-boundary** matching on description tokens (length ≥ 3) to reduce false positives from unrelated phrases.

## Power net naming (SCH-004)

- **`Board(power_net_prefixes=(...))`** extends default prefix heuristics alongside **`declare_power_rail`**.
- **`{project}.openhac-power-rails.json`** records explicitly declared rails (documentation/CM handoff only; no KiCad pin-type inference).

## Mixed-signal ground intent (SIG-006)

- **`Board.declare_net_role(net, "analog_ground"|"digital_ground"|...)`** and **`declare_net_merge_hint(net_a, net_b, via=...)`** are emitted for layout/SI handoff.
- **DRC** warns when both **analog_ground** and **digital_ground** are declared but no merge hint bridges them; in **`Board(strict=True)`** this becomes a DRC failure. (This is documentation/enforcement only; pcbnew net-tie/zone automation remains future.)

## JLC assembly class policy (LIB-005)

- **`Board(max_jlc_extended_parts=…)`**, **`max_jlc_basic_parts`**, and optional **`jlc_class_line_limits`** (map of normalized class → max line count, plus **`"unset"`** for empty **`JLC_Class`**) feed **`run_drc`**. Per-class dict entries override the scalar caps for the same class when both are set.

## Reliability policy (REL-001)

- Capacitor voltage derating uses **`require_cap_voltage_derating_ratio`** × nominal rail from **`declared_supply_voltages_v`**. Optional **temperature margin**: set **`ambient_operating_temp_c`** and **`cap_voltage_temp_derating_percent_per_c`** together; required voltage is multiplied by `1 + (pct/100) × max(0, Ta − Tref)` with **`cap_voltage_rating_reference_temp_c`** (default 85°C) as catalog-rating reference.

## Compile manifest (STR-002 handoff)

`{project}.openhac-manifest.json` is the audit trail of **one build**: it records only values
that can differ between builds — `openhac_version`, optional `git_*`, the ordered
`compile_pipeline_phases`, `compile_env_flags`, input/output hashes and sizes, BOM column names
and row counts, catalog/JIT policy in effect, routing path (`autoroute_path`: `freerouting`,
`unrouted`, `skipped`, `dsn_only`), reliability/JLC policies, and geometry / stackup / SI
summaries. `fab_audit` carries the gates that ran, including `omitted_footprint_refs` and
`pcb_parity` (`expected` / `placed` / `missing` netlist parts on the PCB).

Versioned `*_schema` identifiers (e.g. `openhac.fab_audit.v1`) stay so consumers can parse
the format. ~110 keys that were hard-coded literals (module paths such as
`str002_rule_check_module`, CLI strings, file suffixes) were removed: a value that cannot
differ between builds is not evidence about a build.

## Single source of truth (CircuitIR)

`phase_elaborate` freezes the design graph into a `CircuitIR` once per compile. Connectivity
ERC (ERC-001 / ERC-003, `openhac.compiler.ir_erc`), the KiCad netlist, the BOM, and the PCB
completeness gate (`phase_pcb_parity`) all read that one snapshot. Elaboration fails with
`NetlistIntegrityError` on duplicate reference designators or two distinct nets sharing a
name, instead of silently keeping one.

Placement, routing, schematic emission and SPICE still walk the live object graph (they need
pcbnew / KiCad objects); their outputs are checked against the IR — PCB footprints by
`phase_pcb_parity`, the schematic by SSO-001 parity, SPICE decks by instance parity.

Per-design state lives on the active `Circuit` (`DesignContext`): anonymous net numbering and
the `NC` net's pin list. Part ids come from an atomic counter. A process without a
`DesignContext` shares the fallback circuit, so use one context per thread for concurrent builds.

## SPICE sign-off (SPS)

- **`openhac.compiler.spice_nodes`**: ground → node `0`; legal node names (`3V3` → `N_3V3`).
- **`openhac.compiler.spice_models`**: registry JSON + `OPENHAC_SPICE_VENDOR_DIR` + sha256 + `pin_map`.
- **`openhac.compiler.spice_gen.generate_spice(..., signoff=True)`**: Kirchhoff instance lines; no dropped subckt pins; no unmarked IC value lines.
- **`openhac.compiler.spice_physics`**: datasheet benches; **`ngspice_runner.parse_ngspice_op_voltages`**: OP numbers.
- **`Board.simulate(..., spice_signoff=True)`** / CLI **`--spice-signoff`**: ngspice + probes + `{project}.openhac-spice-signoff-audit.json` (`coverage[]`, optional `--spice-island`).
- Bundled **physics** MOSFET (`openhac/database/spice_models/nmos_l1.cir`) is in-repo. Proprietary vendor `.lib` files are **not**.

## ERC example hooks (SCH-005)

`openhac.stdlib.erc_rules` provides opt-in `register_erc_hook` helpers (I2C, 1-Wire, UART RX, SPI CS / WP# / HOLD# / MISO, reset, MDIO, SWDIO, JTAG TMS / TCK, CAN RX, Ethernet PHY INT#, RS485 RE#, SD CMD / SD CD, LIN bus, power-good open-drain, I2S WS, HDMI CEC / HPD, stepper DIR, USB OTG ID, USB VBUS sense, PCIe WAKE#, RTC INT#, SMBus ALERT, sensor INT, missing footprint, …). They are **illustrative**; production rules live in project-specific hooks or future built-in packs.

**`openhac.stdlib.erc_rule_packs`** groups common hook registrations (e.g. **I2C** SDA/SCL, **SPI** CS/MISO, **SPI NOR** WP# + HOLD#, **UART + SWD**, **HDMI** CEC + HPD, **SD/MMC** CMD + CD, **JTAG** TMS + TCK, **LIN** + **RS485** RE#, **CAN RX** + **Ethernet PHY** INT#) for **SCH-005** convenience.

**`openhac.stdlib.erc_plugin_registry`** exposes those packs under stable names (e.g. `i2c_pullup_pack` maps to `apply_i2c_pullup_pack`), plus **`register_erc_plugin`** for project callables with the same `(board, *args, **kwargs)` shape. **`Board.apply_erc_plugin(name, ...)`** invokes the registry. Built-ins can be shadowed with **`register_erc_plugin(..., overwrite=True)`** when needed.

## “Next 30 tickets” (batch stance)

Full **Done** closure of every **Partial** row in [IMPLEMENTATION_STATUS.md](./IMPLEMENTATION_STATUS.md) remains a **multi-phase** program. Batches advance manifest traceability, ERC examples, CLI/simulation tests, and docs; remaining IDs stay **Partial** until acceptance criteria are met end-to-end.
