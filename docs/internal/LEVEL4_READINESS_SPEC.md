# OpenHaC — Level-4 readiness (L4-*)

**Purpose:** Normative backlog that takes every capability area to **Level 4 — an EE can trust the output with spot checks** — for staged board envelopes: **E0** first, then **E1**, then **E2** (§2.1, §5.2). It turns the 23 Nov 2026 audit into IDs with acceptance tests. Where earlier specs stopped at "the feature exists", this spec requires **measured** correctness: independent re-checks, seeded defects that must be caught, and results quoted as ranges over several runs.

**Audience:** Core maintainers and coding agents implementing compiler, verification, catalog, and CI work.

**Status:** Normative. All items **Open** as of 23 Nov 2026; Phase 0a in progress (see the status doc). Track progress in [IMPLEMENTATION_STATUS.md](./IMPLEMENTATION_STATUS.md) (Level-4 table). Product scope: [SCOPE.md](./SCOPE.md).

**Relationship:** Additive. IDs are namespaced `L4-<AREA>-NNN` so they never collide with closed FAB/SSO/SPS/PRO/UNF rows. Where an L4 item supersedes or completes an older row, it names it as a pointer (for example **L4-PRT-006** absorbs **UNF-001…013**). Older rows marked Done stay Done; an L4 item can still fail a Done feature on measurement.

---

## 1. Definitions

### 1.1 Levels

| Level | Meaning | How it is measured |
|---|---|---|
| 1 | Works on demo boards | Example compiles |
| 2 | Works on small, simple boards | Class A corpus passes |
| 3 | Works on typical boards, with review | Class A+B pass; known gaps documented |
| **4** | **An EE can trust the output with spot checks** | All four L4 criteria below, on the full corpus of the active envelope |
| 5 | No human needed | Out of scope for this spec |

### 1.2 The four Level-4 criteria (apply to every area)

1. **Correct inside the envelope.** On the active envelope's reference corpus (§2.2), the area's outputs are correct for the share of boards set in that area's table, confirmed by an independent check (§3).
2. **No false passes.** On the seeded-defect corpus (§2.3), every defect tagged to the area is caught: **100 %**. A check that misses a seeded defect is not Level 4, however good its pass rate.
3. **Reproducible.** Same input + same seed + same toolchain gives byte-identical outputs (after normalising timestamps). Results over N ≥ 5 seeds are published as min / median / max.
4. **Honest outside the envelope.** Anything beyond the active envelope ends with an explicit `out_of_envelope` status and a reason, never a pass and never a silent best effort. A correct refusal counts as correct behaviour.

### 1.3 Result states

Every reported check result is one of: `pass`, `fail`, `not_run`, `incomplete`, `out_of_envelope`. A crashed, skipped, or timed-out phase yields `not_run` (never `0` errors and never `pass`). Under `fabrication`, anything other than `pass` blocks release.

---

## 2. Envelope and corpora

### 2.1 Envelopes (staged)

Level 4 is pursued one envelope at a time. **E0 is the first target.** E1 and E2 start only when the previous envelope passes its stage gate (§5.2). The **active envelope** is the widest one whose stage has started; every "inside the envelope" rule in this spec means the active envelope.

Size is measured by **netted pads and density**, not part count: routing difficulty follows connections per area and pitch. Calibration from the 23 Nov 2026 runs:

| Board | Parts | Netted pads | Netted pads / cm² | Finest pitch | Layers | Routed? |
|---|---|---|---|---|---|---|
| `rs485_node` | 23 | 89 | 3.7 | 0.5 mm LQFP | 2 | Yes, every run |
| `rp2040_minimal` | 31 | 178 | 3.1 | 0.4 mm QFN | 2 | No (21–40 unrouted across recorded runs) |
| `uno_r3` | 52 | 205 | 5.6 | — | 2 | No (6–17 unrouted across recorded runs; one crash, fixed as L4-RTE-000) |

Unrouted counts are ranges over runs (FreeRouting is unseeded until L4-RTE-008); single runs are not quoted.

A first 4-layer trial of `rp2040_minimal` (GND / 3V3 planes, nothing else changed) did not move the median unrouted count (35 → 33 over 5 runs), but was time-limited and hit FreeRouting 2.1.0 exceptions; see [ADR 0001](../adr/0001-hybrid-routing.md). So 0.4 mm pitch on 2 layers and density above about 4 pads/cm² are where 2-layer hands-off routing currently breaks, while 0.5 mm pitch at 3.7 pads/cm² (`rs485_node`) routes every time. E0 limits follow from that. **Phase 1 (§5.1) recalibrates the numeric limits from the full corpus**; until then the values below are the initial thresholds.

| Dimension | **E0 (first target)** | **E1** | **E2** |
|---|---|---|---|
| Substrate | Rigid FR-4, 1.6 mm | Rigid FR-4, 0.8–1.6 mm | Rigid FR-4, controlled-impedance stackup |
| Layers | **Chosen by trial** (L4-RTE-009): 2 layers when routing completes on ≥ 4 of 5 seeds; otherwise 4 (Sig / GND / PWR / Sig). Pre-screen: straight to 4 when a part is finer than 0.5 mm pitch or density is above 4.0 netted pads/cm² | 2 or 4 (same trial rule, E1 thresholds) | 4 or 6 |
| Size | ≤ 50 placed parts, ≤ 250 netted pads, ≤ 4.0 netted pads/cm², ≤ 100 × 100 mm | ≤ 150 parts, ≤ 1000 netted pads, ≤ 6.0 netted pads/cm², ≤ 160 × 100 mm | ≤ 300 parts, ≤ 2500 netted pads |
| Packages | THT, chip passives ≥ 0603, SOIC/SOT, QFP/QFN ≥ 0.5 mm pitch (0.4 mm QFN on 4 layers only), castellated modules | Adds passives ≥ 0402, 0.4 mm QFN/QFP on 2 layers within density limit | Adds BGA ≥ 0.65 mm pitch (0.5 mm with via-in-pad) |
| Signals | Single-ended ≤ 25 MHz; I²C, SPI ≤ 25 MHz, UART, CAN, RS-485, USB 2.0 Full-Speed, SWD | Single-ended ≤ 50 MHz; adds SPI ≤ 50 MHz, JTAG, QSPI flash | Adds USB 2.0 High-Speed, 100BASE-TX, length-matched buses, controlled impedance |
| Power | ≤ 24 V DC, ≤ 3 A per rail; LDOs and integrated-switch bucks | ≤ 48 V DC (SELV), ≤ 5 A per rail; adds boost and buck-boost | Same as E1; adds multi-rail sequencing with a PMIC |
| Assembly | Single-sided SMT + THT connectors; JLCPCB and generic-MPN profiles | Double-sided SMT; adds PCBWay | Same as E1; adds panelised assembly |

**E3 (non-goal):** DDR, RF, mains, flex, HDI, > 6 layers. Beyond the active envelope a board still compiles under `handoff`, but `fabrication` returns `out_of_envelope`.

### 2.2 Reference corpus

Each board is a script plus an expectations file. At least a third must be re-authored from **published open-hardware reference designs** rather than written by the people writing the tool (so the corpus isn't tuned to pass). Each envelope's corpus includes the previous one's.

| Envelope | Class | Size | Boards | Examples of content |
|---|---|---|---|---|
| E0 | A | ≤ 25 parts | ≥ 10 | Sensor breakouts, LDO + LED, RS-485 PHY |
| E0 | B0 | 26–50 parts | ≥ 10 | STM32 / RP2040 / ESP32-module nodes with USB-FS, CAN, buck (`rp2040_minimal` as 4-layer) |
| E1 | B | 51–80 parts | ≥ 8 | Multi-interface MCU nodes, double-sided |
| E1 | C | 81–150 parts | ≥ 8 | UNO-class boards, MCU + PMIC + multiple interfaces |
| E2 | D | ≤ 300 parts | ≥ 8 | USB-HS / Ethernet nodes, BGA MCU or FPGA carrier |

Each envelope also keeps ≥ 3 **out-of-envelope fixtures** (boards just beyond its limits) that must return `out_of_envelope`.

### 2.3 Seeded-defect corpus

Mutation operators apply known defects to corpus boards. Each operator is tagged with the area and check expected to catch it. Minimum set (extend as checks are added; every new check lands with ≥ 3 operators):

| Operator | Expected catcher |
|---|---|
| Swap two IC pins in the catalog pinout | L4-NET-001/002 |
| Leave QFN exposed pad / SOT-223 tab unconnected | L4-NET-003 |
| Replace an LCSC code with a different value / package | L4-PRT-001, L4-VER-007 |
| Placeholder MPN on a fitted part | L4-PRT-002, L4-ASM-002 |
| Rotate a footprint 90° in CPL only | L4-ASM-003 |
| Remove SWD + tie BOOT0 low (unprogrammable MCU) | L4-INT-002 |
| USB connector with D+/D− unconnected | L4-INT-005 |
| Remove the I²C pull-ups / wrong pull-up value for bus capacitance | L4-INT-005 |
| Remove a decoupling cap / move it 15 mm away | L4-INT-006, L4-PLA-001 |
| Recess a connector 3 mm from the board edge | L4-PLA-002, L4-MEC-005 |
| Violate a `distance_min` after placement | L4-VER-006 |
| Delete one track segment | L4-VER-002/005 |
| Shrink a clearance under the fab minimum | L4-VER-002 |
| Lower creepage between two declared voltage domains | L4-STD-002 |
| Make a SPICE node float / remove a model | L4-ANA-001 |
| Inject a crash into a pipeline phase | L4-MEA-007, L4-ROB-004 |
| **From real escapes (Nov 2026).** Each slipped past every check until found by hand: | |
| Overwrite the delivered `.kicad_dru` without the net-class rules | L4-VER-002, L4-PCK-002 |
| Ignore a declared `Board(size_mm=...)` (outline grows) | L4-VER-006, L4-MEC-003 |
| Move a declared mounting hole | L4-VER-006, L4-MEC-002 |
| MPN whose package differs from the footprint (VSSOP part on SOIC-8) | L4-PRT-004, L4-VER-007 |
| Catalog LCSC code whose supplier MPN differs from the catalog MPN | L4-PRT-001 |
| Fit check measuring label text instead of the part body | L4-VER-006 |
| Score routing attempts against rules other than the delivered ones | L4-VER-002 |

---

## 3. Verification principle

**Every pass the tool reports must be re-derived by a checker that does not share the code path that produced the output.** Verifiers read only delivered files (`.kicad_pcb`, `.kicad_sch`, Gerbers, drill, BOM, CPL, manifest) and independent data (fab capability tables, supplier snapshot, golden pinouts). They never import the design script or reuse compile-time state. When the reported and re-measured values disagree, fabrication fails and the manifest records both.

---

## 4. Area requirements

Priorities: **P0** blocks trust (do first), **P1** is required for Level 4, **P2** completes Level 4 or hardens it.

### 4.1 Measurement harness (L4-MEA)

**Level 4 means:** the scorecard in CI computes each area's level from corpus results, and a regression blocks the merge.
**Why now:** the hands-off benchmark is `continue-on-error`; 8 of 9 boards run under `handoff`; `uno_r3` reported 0 DRC errors on a crashed run.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-MEA-001 | P0 | Envelopes E0/E1/E2/E3 as data (`openhac/envelope/*.json`) plus the active-envelope setting. Compile measures the board (parts, netted pads, density, finest pitch, layers, signals, voltage, current) and writes its envelope and per-limit margins to the manifest. | A feature beyond the active envelope under `fabrication` returns `out_of_envelope` with the limit it broke |
| L4-MEA-002 | P0 | Reference corpus per §2.2 with expectations files and provenance (source, licence), built per envelope. | E0: ≥ 20 boards + 3 out-of-envelope fixtures; ≥ ⅓ re-authored from published designs |
| L4-MEA-009 | P1 | Calibrate the envelope's numeric limits (netted pads, density, pitch per layer count) from corpus results in Phase 1, and recalibrate at every stage gate. | Calibration report committed; limits sit where completion stays at its target |
| L4-MEA-003 | P0 | Benchmark compiles every board under `fabrication`; `handoff` is an extra column only. | `benchmarks/boards.json` has no `handoff` goal for scored boards |
| L4-MEA-004 | P0 | N ≥ 5 seeded runs per board; report min / median / max for each metric. | Scorecard shows ranges; single-run numbers are not quoted |
| L4-MEA-005 | P0 | Seeded-defect corpus and runner per §2.3. | Catch rate per area published; < 100 % fails that area's L4 |
| L4-MEA-006 | P1 | Scorecard: per-area level computed from §1.2 criteria, published as a CI artifact and summary. Areas that reach L4 are ratcheted (blocking). | Lowering a level fails CI |
| L4-MEA-007 | P0 | Result states per §1.3. Any metric from a crashed, skipped or timed-out phase is `not_run`. | Fault-injected crash yields `not_run`, never `drc_errors=0` |
| L4-MEA-008 | P0 | Hands-off benchmark job is blocking; baseline re-recorded on the CI image. | `continue-on-error` removed from `hands-off-benchmark` |

### 4.2 Independent verification (L4-VER)

**Level 4 means:** every reported pass is confirmed by §3 verifiers, and the seeded-defect corpus is caught at 100 %.
**Why now:** `spice_ok: True` with floating nodes; BOM `confidence=high` on placeholder parts; a declared `distance_min` written as `# Unhandled` in the delivered rules; 133 schematic↔PCB parity diffs not reported.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-VER-001 | P0 | `openhac verify <outdir>` reads only delivered files and writes `verification.json`: each claim, the re-measured value, agree / disagree. | Runs with the design script deleted; runs on a project an EE edited in KiCad |
| L4-VER-002 | P0 | KiCad DRC twice: against design rules, and against a DRU **generated from the fab profile's published capabilities** (not from the design's own rules). Both must pass. | Seeded clearance below fab minimum caught even when design rules were loosened |
| L4-VER-003 | P0 | `kicad-cli pcb drc --schematic-parity` plus pad-partition equality (connectivity groups identical, names ignored). | Partition mismatch fails; name-only diffs tracked under L4-KRT-001 |
| L4-VER-004 | P0 | `kicad-cli sch erc` always runs under `fabrication` (not only `--schematic-signoff`). | ERC errors block release |
| L4-VER-005 | P1 | Copper connectivity re-derived from **Gerbers + drill** with a parser independent of KiCad, compared to the netlist and IPC-356. | Deleted track segment caught from Gerbers alone |
| L4-VER-006 | P0 | Every declared constraint kind has a re-measurement from the delivered `.kicad_pcb` (distance min/max, edge, keepout, width, clearance, diff-pair gap/skew, length). An unhandled constraint kind is a compile error, not a comment. | No `# Note: Unhandled constraint kind` in any output; seeded `distance_min` violation caught |
| L4-VER-007 | P0 | BOM ↔ CPL ↔ PCB ↔ supplier cross-check: refs identical for fitted parts; each code's MPN, package, value and ratings match the supplier snapshot. | Seeded wrong-value code caught; ref mismatch caught |
| L4-VER-008 | P0 | Rename the boolean pass fields (`spice_ok`, `drc_errors`, …) to §1.3 states with reasons. Confidence labels are derived only from evidence (see L4-PRT-002). | No `True` on a result with unresolved issues |
| L4-VER-009 | P1 | Verifiers are mutation-tested: every verifier has ≥ 3 seeded defects in the corpus. | Catch rate 100 % |
| L4-VER-010 | P0 | Disagreement policy: any reported vs. re-measured disagreement fails `fabrication` and is listed in the manifest. | Manifest `verification.disagreements` empty on release |

### 4.3 Reproducibility (L4-REP)

**Level 4 means:** a compile is replayable byte-for-byte from its manifest; spread across seeds is published.
**Why now:** identical code gave 4, 6, 11, 4 vias (rs485) and 6–17 unrouted (UNO); FreeRouting uses an unseeded `java.util.Random`; the compiler writes `os.environ` (102 sites), so settings leak between compiles in one process.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-REP-001 | P0 | Seed every stochastic stage (placement, Z3 tie-breaks, router). For FreeRouting: patch or wrap to accept a seed, or feed a fixed net order. Seed recorded in the manifest; `--seed` replays. | Two compiles, same seed → identical `.kicad_pcb` after normalisation |
| L4-REP-002 | P0 | Normalised byte-identity test in CI for `.kicad_pcb`, `.kicad_sch`, Gerbers, BOM, CPL. Depends on L4-REP-006 (UUIDs) and L4-RTE-008 (seeded router). | Diff empty for every class-A/B board |
| L4-REP-003 | P1 | Toolchain fingerprint in manifest (KiCad, FreeRouting, ngspice, Python, catalog hash, lock hash). Replay with drift warns; `fabrication` replay with drift fails unless `--allow-toolchain-drift`. | Fingerprint present; drift detected |
| L4-REP-004 | P1 | Multi-seed search is explicit: `--route-seeds N` keeps the best attempt **and its seed**; spread reported. Replaces the unseeded `_route_best_of`. | Best result replays from its recorded seed |
| L4-REP-005 | P0 | No `os.environ` writes during compile. Settings live in a config object on `DesignContext`. | Two different boards compiled in one process give the same outputs as two separate processes |
| L4-REP-006 | P0 | Deterministic UUIDs for symbols/footprints (derived from design hash + refdes), so KiCad diffs between revisions are meaningful. | Recompile with no design change → zero UUID churn |

### 4.4 Netlist and pin correctness (L4-NET)

**Level 4 means:** every IC's pin→pad mapping on the delivered PCB is confirmed against a golden pinout or flagged `unverified`.
**Why now:** strongest area today (4 ICs checked against datasheets, 15/15 nets identical), but correctness rests on catalog rows nobody re-checks, and `Pin_N` invention still runs outside fabrication.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-NET-001 | P1 | Golden pinout set: human-verified pin tables (datasheet revision + page) for every IC in the corpus, stored apart from the catalog. CI compares catalog pinout, KiCad symbol and footprint pad numbering to golden. | 100 % of corpus ICs have a golden entry; seeded pin swap caught |
| L4-NET-002 | P0 | Delivered-PCB pin→pad check for every IC against catalog pinout and golden. Parts without golden are `unverified_pinout`; `fabrication` requires a waiver for them. | Report lists every IC with status |
| L4-NET-003 | P0 | Multi-pad pins (exposed pads, tabs, duplicated ground pads) must all carry the right net. | Seeded floating EP / tab caught |
| L4-NET-004 | P1 | Every unconnected IC pin is classified (datasheet NC, intentionally unused with handling rule, or error). | No unclassified unconnected pins in fabrication |
| L4-NET-005 | P0 | Remove pin invention (`Pin_N` from package) in all goals, or emit it only as `unverified` and refuse fabrication. Align CAPABILITY_MATRIX. | The `test_code006_invented_pins_counted` behaviour no longer produces usable pins |

### 4.5 Parts and catalog data (L4-PRT)

**Level 4 means:** every fitted part on a fabrication BOM has supplier-confirmed MPN, package and key ratings; no placeholder survives.
**Why now:** bundled catalog codes wrong for all 7 resistors on `rs485_node` (120 Ω terminator mapped to a 220 kΩ part); `Manufacturer=OpenHaC-Offline` on ICs; placeholders like `R_SCL_4K7` marked `confidence=high, JLC_Class=Basic`; `package not compared` on MCU, USB-C and regulator; the flagship RP2040 example cannot compile under `--production`.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-PRT-001 | P0 | Catalog audit: every row's supplier code checked against a supplier snapshot (MPN, package, value, tolerance, voltage/power). Mismatches quarantined. | 0 mismatches in rows used by the corpus |
| L4-PRT-002 | P0 | Evidence-based confidence. `high` = code + MPN + package + key parameters confirmed by snapshot; otherwise `unverified`. `OpenHaC-Offline` and placeholder MPNs are banned from fabrication outputs. | Seeded placeholder fails fabrication |
| L4-PRT-003 | P1 | Parametric passive selection yields real MPNs with value, tolerance, power, voltage, dielectric; MLCC DC-bias derating applied for bulk caps. | No passive on a fabrication BOM lacks an MPN |
| L4-PRT-004 | P0 | Package comparison mandatory when accepting a code. | No `package not compared` in sourcing output |
| L4-PRT-005 | P1 | Supplier snapshot holds lifecycle and stock; fabrication policy fails on EOL / NRND / zero stock unless waived; alternates for passives. | Policy test with seeded EOL part |
| L4-PRT-006 | P1 | Close **UNF-001…013** (component-agnostic library). | UNF table Done |
| L4-PRT-007 | P1 | Supplier snapshot is a versioned, hashed artifact used offline under `--production`. | Production compile with network blocked succeeds |
| L4-PRT-008 | P0 | Every example in the corpus compiles under `--production` without `--allow-risky-parts`. | `rp2040_sensor_node` included |

### 4.6 Assembly (L4-ASM)

**Level 4 means:** for each supported assembler, the pack is complete (every fitted part sourced, consigned, or explicitly hand-placed), rotations are verified, and the files pass the assembler's own format rules.
**Why now:** JLC assembly failed on 3 of 4 boards (10, 12, 25 parts with no LCSC code); the fourth needed risky parts plus network. `generic` passes only because it requires no codes. BOM `Comment` shows internal names.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-ASM-001 | P1 | Assembler profiles as data: required columns, code field, rotation convention, origin, units, side handling. Profiles: JLCPCB, PCBWay, generic-MPN. | Each profile validated against the assembler's published template |
| L4-ASM-002 | P0 | Coverage gate: with an assembler selected, fabrication fails unless every fitted part has a code or is marked `consigned` / `hand_place` in the design. | ≥ 95 % of the active envelope's corpus reaches full JLC coverage via sourcing; the rest fail with a part list |
| L4-ASM-003 | P1 | Rotation and pin-1 verification: per-footprint offsets checked so pad-1 position after rotation matches the assembler's reel/package convention, for every footprint in the corpus. | Seeded 90° CPL rotation caught |
| L4-ASM-004 | P1 | BOM shows engineering values (`100nF 16V X7R 0603`), not internal names. | No `C_LDO_OUT_100N`-style comments |
| L4-ASM-005 | P1 | DFA rules per assembler: part-to-part spacing, polarity and pin-1 silk marks, fiducials, tooling holes / rails when required, bottom-side policy. | DFA report clean on corpus |
| L4-ASM-006 | P2 | Cost awareness: prefer basic/standard parts when equivalent; report extended-part count and fees. | Report present |
| L4-ASM-007 | P0 | BOM, CPL and PCB footprint refs agree for fitted parts (via L4-VER-007). | Seeded ref mismatch caught |

### 4.7 Design-intent rules (L4-INT)

**Level 4 means:** the rule packs catch the defect classes an EE review catches on boards inside the active envelope, driven by pin roles from the catalog, not by names.
**Why now:** `rs485_node` passes every check yet appears unprogrammable (SWD unconnected, BOOT0 to GND) and leaves USB D+/D− floating on a USB-C connector. Remaining rules guess from refdes `R…` and rail-name prefixes.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-INT-001 | P0 | Pin-role model in catalog pinouts: power, ground, reset, boot strap, debug, clock, USB D±, enable, PGOOD, NC, EP. Required for golden parts. | Every corpus IC has roles |
| L4-INT-002 | P0 | Programmability: every programmable device has a reachable path (SWD/JTAG header or pads, UART bootloader with a valid strap state, or USB DFU with data lines connected). | `rs485_node` flagged; seeded removal caught |
| L4-INT-003 | P1 | Strap and boot pins checked against required states from the catalog (BOOT0, ESP32 strapping pins, RP2040 QSPI_SS, etc.). | Seeded wrong strap caught |
| L4-INT-004 | P1 | Reset network per datasheet (pull-up, cap, supervisor where required). | Seeded missing pull-up caught |
| L4-INT-005 | P0 | Interface completeness: USB connector data lines connected unless declared power-only; CC 5.1 kΩ for sinks; I²C pull-up value checked against bus capacitance and speed; CAN/RS-485 termination and bias; ESD protection on external connectors. | Each sub-rule has seeded defects |
| L4-INT-006 | P1 | Power integrity rules: every power pin netted; decoupling count/value per datasheet recommendation from catalog; regulator input/output caps; LDO dropout vs input range; reverse-polarity and inrush on external power entry. | Seeded defects caught |
| L4-INT-007 | P1 | Clocks: crystal load caps computed from C_L and stray; required oscillators present. | Seeded wrong load cap caught |
| L4-INT-008 | P2 | Unused-pin policy per device family. | Rule pack present |
| L4-INT-009 | P0 | Replace name heuristics (`refdes.startswith("R")`, rail-name prefixes) with category and role. | Grep gate: no refdes-prefix tests in rule code |

### 4.8 Placement (L4-PLA)

**Level 4 means:** component-level placement meets declared and conventional constraints on the active envelope's corpus, re-measured by verifiers.
**Why now:** placement is module-level only; every connector sat 3.5–4.9 mm inside the edge, so the USB-C plug can't mate; silkscreen labels land on pads, failing `fabrication` on `rs485_node`.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-PLA-001 | P1 | Component-level placement inside modules: decoupling within declared distance of its pin, crystal adjacent to its pins, minimised switching hot-loop area, analog/digital separation. | Metrics within thresholds on corpus |
| L4-PLA-002 | P0 | External connectors' mating face flush or overhanging per footprint metadata (`mate_edge` offset); default for USB, RJ45, barrel, terminal blocks. | USB-C within ±0.2 mm of footprint spec; seeded recess caught |
| L4-PLA-003 | P1 | Mechanical inputs honoured (mounting holes, keep-outs, height zones, fixed parts) from L4-MEC-001. | Re-measured by L4-VER-006 |
| L4-PLA-004 | P0 | Courtyard overlap 0; assembler spacing respected. | Verifier clean |
| L4-PLA-005 | P2 | Thermal placement: hot parts spaced from sensitive parts; copper area vs θJA. | Rule present |
| L4-PLA-006 | P1 | Placement quality metrics reported (HPWL, decap distance, loop area) with thresholds per class. | In scorecard |
| L4-PLA-007 | P0 | Silkscreen legalisation: reference designators off pads and mask openings, readable size, or moved to a fab layer. | 0 silk DRC under `fabrication` on corpus |

### 4.9 Routing (L4-RTE)

**Level 4 means:** boards inside the active envelope route completely with 0 DRC on most seeds; failures report the exact residual and fail closed.
**Why now:** complete only at ≤ 23 parts; 21 unrouted at 31 parts; 48 parts crashed on a negative `time.sleep` in [autoroute_cli.py:645](../../openhac/compiler/autoroute_cli.py); FreeRouting NPEs in logs.

#### Decision (L4-RTE-001, decided 23 Nov 2026): hybrid routing

FreeRouting stays, but only for ordinary leftover signal nets, and it becomes reproducible. OpenHaC routes the structured parts first with deterministic, rule-based code (not a general-purpose router), locks that copper (existing **PRO-002** `(type fix)` path), then hands the remainder to FreeRouting. When nets stay unrouted, the fix goes back to placement rather than to more router retries.

**Pipeline:**

```
placement ──► layer policy ──► planes (GND / PWR) ──► fanout ──► decoupling + power stubs
          ──► critical nets (E2) ──► lock ──► FreeRouting (seeded) on leftovers
          ──► verify (L4-VER) ──► if incomplete: congestion map ──► re-place ──► repeat (bounded)
```

**Why not replace FreeRouting:** a general router that beats it is years of specialist work, and the available alternatives are mostly commercial or cloud services, which conflict with offline, reproducible builds. The product's advantage is verification, data and design rules.

**Revisit trigger:** if, after planes, fanout and the placement feedback loop are in, the scorecard still shows the active envelope below its completion target **for reasons the router itself causes** (not placement or density), open a follow-on ADR to evaluate alternatives behind L4-RTE-012.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-RTE-000 | P0 | Fix the negative-sleep crash (`max(0.0, …)`) and add a regression test. | `uno_r3` compiles again |
| L4-RTE-001 | P0 | Record the hybrid decision above as an ADR (`docs/adr/`), including the revisit trigger and the results of L4-RTE-015. | ADR merged |
| L4-RTE-002 | P1 | Power routing on 2-layer boards: widths from current (L4-STD-003), pours generated and stitched, via count from current. | Re-measured ampacity check passes |
| L4-RTE-003 | P1 | Fanout patterns per package family (QFN, QFP, SOIC, SOT, castellated module): deterministic escape trace + via to inner layers, honouring pitch and fab via limits. E0: ≥ 0.5 mm pitch, plus 0.4 mm QFN on 4 layers. E1: 0.4 mm on 2 layers. E2: BGA ≥ 0.65 mm. | Every corpus IC fans out; fanout copper DRC-clean |
| L4-RTE-004 | P1 | Return-path rules on 4-layer: no signal crossing a plane split; stitching vias at layer changes. | Verifier rule with seeded defect |
| L4-RTE-005 | P0 | Completion targets over ≥ 5 seeds. E0: class A 100 %, class B0 ≥ 95 %. E1: class B ≥ 95 %, class C ≥ 90 %. E2: class D ≥ 90 %. Otherwise fail closed listing unrouted nets. | Scorecard |
| L4-RTE-006 | P1 | Runtime budget on the CI reference machine: E0 ≤ 5 min per board, E1 ≤ 15 min, E2 ≤ 30 min. | Scorecard |
| L4-RTE-007 | P0 | Router failures (exceptions, NPEs, timeouts) are contained and reported as `not_run` / `incomplete`, never abort unrelated phases. | Fault-injection test |
| L4-RTE-008 | P0 | Seeded FreeRouting: first check upstream for a seed or fixed-order option; otherwise patch the net-order `java.util.Random` to take a seed (or feed a fixed net order). Run single-threaded: the optimizer's thread scheduling also varies results, so a seed alone may not give identical output. Pin the build (CI fetches 2.2.4 while local runs used 2.1.0), publish any patch source as GPL-3 requires, and have CI fetch the pinned build. Satisfies L4-REP-001 for routing. | Same seed → identical SES on every corpus board, 10 repeats |
| L4-RTE-009 | P0 | Layer policy per §2.1, by trial: route on 2 layers over 5 seeds; keep 2 when ≥ 4 complete, otherwise switch to the 4-layer stackup (Sig / GND / PWR / Sig). Boards past the pre-screen (pitch < 0.5 mm, density > 4.0 netted pads/cm²) go straight to 4. A fixed "4 by default" rule would move boards that already route reliably on 2 layers (`rs485_node`) to a stackup that costs more than twice as much. The choice, the trial results and the reason go in the manifest. | Corpus boards get the layer count the policy predicts; `rs485_node` stays on 2 layers |
| L4-RTE-010 | P0 | Plane generation on 4 layers: solid GND plane; PWR plane split per rail with clearance and current rules; every power and ground pad reaches its plane by a via within a set distance. Power nets are then excluded from FreeRouting. | No power/ground net reaches FreeRouting on 4-layer boards; plane connectivity re-measured |
| L4-RTE-011 | P1 | Decoupling and power stubs: each decoupling cap gets a short direct connection to its pin and a via to the planes, routed before anything else. | Decap path length within threshold; seeded long path caught |
| L4-RTE-012 | P1 | Router interface: one boundary (board + locked copper in, tracks out) so FreeRouting or a future router is swappable and benchmarked on the same corpus. | Two implementations run behind it (FreeRouting + a no-op stub for tests) |
| L4-RTE-013 | P1 | Placement feedback loop: unrouted nets produce a congestion map; congested modules get more room and are re-placed; route again. Deterministic and bounded (≤ 3 rounds); each round recorded in the manifest. | Loop raises completion on at least one class-B0 board; no infinite loop under fault injection |
| L4-RTE-014 | P1 (E2) | Critical-net router for E2: diff pairs with width/gap from the stackup impedance solver (**SIG-010**, verified by L4-STD-009), length matching to declared tolerance, routed and locked before FreeRouting; skew re-measured by L4-VER-006. | USB-HS pairs within declared skew on class D corpus |
| L4-RTE-015 | P0 | Baseline experiment before building the pre-router: compile `rp2040_minimal` as 4-layer with GND/PWR planes and no other change, 5 seeds; record completion, DRC, runtime against the 2-layer baseline in the ADR. | Results in the ADR |

### 4.10 Fabrication package (L4-PCK)

**Level 4 means:** a fab can quote and build from the package with no questions.
**Why now:** fab notes are placeholders ("IPC class: as declared"); delivered rules file had 2 rules.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-PCK-001 | P0 | Fab notes generated from data: stackup (layers, thickness, copper weights, dielectric), finish, mask and silk colour, IPC-6012 class, impedance table, drill table, tolerances. Any undefined field fails fabrication. | No placeholder strings |
| L4-PCK-002 | P0 | Rules file carries every constraint kind (with L4-VER-006). | No unhandled kinds |
| L4-PCK-003 | P1 | Fab drawing PDF: outline dimensions, drill chart, stackup, notes. | Present for every corpus board |
| L4-PCK-004 | P1 | Output validation: Gerber X2 attributes, job file, drill/Gerber alignment, IPC-356 consistent (with L4-VER-005). | Verifier clean |
| L4-PCK-005 | P2 | Panelisation when the assembler requires it (rails, fiducials, mouse bites), or explicit single-board. | Profile-driven |
| L4-PCK-006 | P0 | `fab_verify` passes for every fab profile on every routed corpus board. | Scorecard |

### 4.11 Mechanical (L4-MEC)

**Level 4 means:** the board fits the declared mechanical envelope and can be mounted.
**Why now:** no mounting holes, no fiducials on corpus boards; connectors recessed.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-MEC-001 | P1 | Mechanical input file (outline DXF or KiCad, holes, keep-outs, height zones, connector positions), versioned with the design. | Schema + example |
| L4-MEC-002 | P1 | Mounting-hole policy per class (count, size, keep-out, net/isolated), waivable. Uses existing `Board.declare_mounting_hole`. | Corpus boards have holes or waivers |
| L4-MEC-003 | P1 | Outline from mechanical input; autosize only when no outline is given. | Test |
| L4-MEC-004 | P2 | STEP export with 3D models for ≥ 95 % of parts; optional enclosure collision check. | Coverage in scorecard |
| L4-MEC-005 | P0 | Connector position verified against mechanical input or edge rule (with L4-PLA-002). | Seeded recess caught |
| L4-MEC-006 | P2 | Component heights checked against height zones. | Seeded tall part caught |

### 4.12 Test and bring-up (L4-DFT)

**Level 4 means:** a technician can power, program and probe the first board using generated documentation.
**Why now:** no test points or programming header on corpus boards; no bring-up output.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-DFT-001 | P1 | Test-point policy: every power rail, ground, reset, programming signals and external-connector nets get a test point (uses `Board.declare_testpoint`), accessible side, pogo spacing. | Coverage report 100 % per policy |
| L4-DFT-002 | P1 | Generated bring-up guide: power-up order, expected rail voltages (from SPICE OP), current limit for first power-on, programming steps, test-point map. | Present for every corpus board |
| L4-DFT-003 | P1 | Standard debug connector footprint (e.g. 10-pin Cortex or Tag-Connect) inserted when L4-INT-002 needs it. | Rule-driven |
| L4-DFT-004 | P2 | Firmware handoff: BSP pin map (`export_bsp`) checked against the netlist and including strap states. | Seeded mismatch caught |

### 4.13 Standards (L4-STD)

**Level 4 means:** a published register states which clauses of which standard editions are checked, each with a test; nothing beyond the register is claimed.
**Why now:** creepage/clearance tables appear more permissive than IEC 60664-1 and IPC-2221B and use linear interpolation across step tables; the function named for IPC-2152 computes IPC-2221; EasyEDA footprints produce malformed courtyards (11 errors on `rp2040_sensor_node`).

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-STD-001 | P0 | Standards register (`docs/STANDARDS_REGISTER.md`): standard, edition, clause, check ID, test, status. | CI fails if a check claims a standard not in the register |
| L4-STD-002 | P0 | Rebuild IEC 60664-1 creepage/clearance and IPC-2221B Table 6-1 from the source documents: step semantics, separate tables per pollution degree and material group, edition cited, one unit test per cell. | Existing tables replaced; until then HV output carries a warning |
| L4-STD-003 | P1 | IPC-2152 current capacity (with thickness and plane corrections); IPC-2221 kept as an option; names corrected. | `calculate_trace_width_ipc2152` alias removed |
| L4-STD-004 | P1 | Land-pattern check against IPC-7351 for generated / fetched footprints (pad size, toe/heel/side, courtyard); malformed courtyards refused. | 0 `malformed_courtyard` on corpus |
| L4-STD-005 | P1 | IPC-6012 / IPC-A-610 class carried into fab notes and DFA rules. | Fields present |
| L4-STD-006 | P0 | Safety envelope: any net above the active envelope's voltage limit (24 V DC in E0, 48 V DC in E1/E2) or any mains net is `out_of_envelope` unless an HV mode is declared with an expert sign-off waiver; HV mode uses L4-STD-002. | Seeded 230 VAC net refused |
| L4-STD-007 | P1 | EMC design rules (ESD on external IO, return paths, edge-rate filtering, stitching). Reports "EMC design rules applied", never "compliant". | Wording check in CI |
| L4-STD-008 | P2 | RoHS / REACH fields from supplier snapshot. | BOM columns filled |
| L4-STD-009 | P1 (E2) | Controlled impedance: stackup taken from the chosen fab's published stackups; trace geometry checked against a 2D field solver or the fab's own calculator within ±10 %; impedance table in fab notes (L4-PCK-001). | Class D corpus: every controlled net within tolerance |

### 4.14 Simulation (L4-ANA)

**Level 4 means:** inside the active envelope, every power rail and analog block is simulated with models of known provenance; a pass means the circuit was actually modelled.
**Why now:** `spice_ok: True` with 2–10 floating nodes and 3–9 unmodelled parts (8 of 9 on `rp2040_sensor_node`); MCUs and digital parts dropped; default analysis is a fixed `.tran 1m 100m`.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-ANA-001 | P0 | Pass requires 0 floating nodes, all in-scope parts modelled, convergence; otherwise `incomplete` with the list. | Seeded float / missing model caught |
| L4-ANA-002 | P1 | Open model library for the active envelope's corpus parts (LDOs, averaged bucks, op-amps, MOSFETs, diodes, TVS, references) with provenance and licence. | ≥ 90 % of in-scope corpus parts modelled |
| L4-ANA-003 | P1 | Power-tree simulation: DC OP per rail at min/typ/max load and input; dropout; LDO dissipation linked to thermal; start-up and inrush transient. | Per-rail report |
| L4-ANA-004 | P1 | Analysis templates chosen by block type (filter → AC, regulator → load step, ADC front end → noise/settling), replacing the fixed default. | Template per block in corpus |
| L4-ANA-005 | P2 | Corners and Monte Carlo from BOM tolerances. | Report |
| L4-ANA-006 | P1 | Validation: ≥ 10 golden circuits where simulation matches hand calculation or bench measurement within stated tolerance. | CI test |
| L4-ANA-007 | P1 | Digital parts modelled as rail loads (current profile) and IO stubs, so rails see realistic load. | MCU boards no longer drop digital parts |
| L4-ANA-008 | P2 | Post-layout DC IR drop on power nets from extracted trace and via resistance. | Report per rail |
| L4-ANA-009 | P1 (E2) | High-speed signal integrity: IBIS-based reflection / eye check on USB-HS and Ethernet nets using routed geometry and stackup. | Class D corpus: every high-speed net within its interface's eye mask, or reported `incomplete` |

### 4.15 Schematic for review (L4-SCM)

**Level 4 means:** an EE can review the design from the generated schematic alone.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-SCM-001 | P1 | Symbols show engineering values and key ratings, not internal names. | No `C_EE_100N` style values |
| L4-SCM-002 | P1 | Title blocks filled (revision, date, author, sheet); readability metrics within thresholds (existing scorer). | Corpus clean |
| L4-SCM-003 | P0 | Annotation clean (kicad-cli reported annotation errors on `rs485_node`). | 0 annotation warnings |
| L4-SCM-004 | P2 | `lib_symbol_mismatch` resolved, or suppressed with a recorded reason. | ERC warnings 0 or justified |

### 4.16 KiCad round trip (L4-KRT)

**Level 4 means:** an EE can open, edit and update the project in KiCad without surprise changes, and a recompile keeps their edits and re-checks them.
**Why now:** pressing F8 on `rs485_node` proposes 133 changes (all naming/metadata).

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-KRT-001 | P0 | Schematic↔PCB parity: identical net names (hierarchy prefixes), footprint library nicknames, values, fields. | `kicad-cli pcb drc --schematic-parity` reports 0 on corpus |
| L4-KRT-002 | P1 | Scripted EE edits (move parts, add manual tracks) survive recompile (LIVE overlay) and are re-verified by L4-VER. | Corpus test |
| L4-KRT-003 | P1 | Project opens cleanly in KiCad 8, 9, 10 (library tables, version prompts). | Headless open test per version |

### 4.17 Robustness and setup (L4-ROB)

**Level 4 means:** failures are visible, contained and attributable; installation is one command.
**Why now:** 773 `except Exception` blocks; 144 `OPENHAC_*` variables (and `.env` keys the tool ignores); `pcbnew` only in KiCad's system Python; a heartbeat bug aborted a whole compile.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-ROB-001 | P0 | Exception policy: classify every broad catch; under `fabrication` any suppressed exception in a phase that affects outputs fails the compile; suppressed list recorded in manifest. Target ≤ 100 broad catches, each justified. | Count gate in CI |
| L4-ROB-002 | P1 | Configuration via a versioned config file and `DesignContext`; environment variables only for paths and secrets (≤ 20 documented); unknown keys are errors. **Freeze now:** no new `OPENHAC_*` variable from 23 Nov 2026; new settings go on `Board` / `compile()` (the two added that day, `OPENHAC_PCB_FIXED_OUTLINE` and `OPENHAC_SOURCING`, move when L4-REP-005 lands). | Env var count gate; count never rises |
| L4-ROB-003 | P1 | Pinned container image (KiCad, FreeRouting, ngspice, Python deps); `openhac doctor` finds KiCad's Python automatically. | Fresh-machine install test |
| L4-ROB-004 | P0 | Per-phase timeouts and crash containment; partial results labelled per §1.3. | Fault-injection tests |
| L4-ROB-005 | P1 | One circuit model: retire the global active circuit; all consumers read `CircuitIR`. | No `get_default_circuit()` call sites in compiler |
| L4-ROB-006 | P1 | Fault-injection tests for external tools (FreeRouting NPE, kicad-cli failure, ngspice non-convergence). | Each yields a labelled, non-crashing result |

### 4.18 Change control (L4-CHG)

**Level 4 means:** any released board can be traced to a commit, toolchain and seed, and revisions diff meaningfully.
**Why now:** 36 commits for ~59k lines; 180 files uncommitted on `main` at audit time.

| ID | Pri | Requirement | Acceptance |
|---|---|---|---|
| L4-CHG-001 | P0 | Work lands as reviewed PRs with CI; releases cut only from clean, tagged commits. | Branch protection on `main` |
| L4-CHG-002 | P1 | Versioned releases with changelog and the corpus scorecard attached. | Per release |
| L4-CHG-003 | P1 | Design-revision ECO diff covers BOM, netlist and placement deltas (meaningful once L4-REP holds). | Test with two revisions |
| L4-CHG-004 | P1 | Catalog lockfile mandatory under `fabrication`. | Missing lock fails |

---

## 5. Execution order

### 5.1 Phases (run for E0 first)

Each phase ends with an exit gate; later phases depend on the measurement from earlier ones. Phases 0–5 run against **E0**. Each later envelope reruns the phases that its new limits touch (§5.2).

| Phase | Goal | Items | Exit gate |
|---|---|---|---|
| **0a — Minimal stop** | The known false passes, in days | RTE-000, MEA-007, VER-008 (benchmark states), VER-006 + PCK-002 (placement constraints re-measured; unknown kinds are errors), MEA-008 | Crash after placement reports `not_run`; no `# Note: Unhandled` in outputs; benchmark job blocking |
| **0 — Stop false passes** | No reported pass is wrong | 0a, then MEA-003, PRT-002, ROB-004, VER-008 in compile outputs, STD-002 warning | Fault-injected crash and unhandled constraint both fail; benchmark blocking under `fabrication` |
| **1 — Measure** | Know the true level of each area | MEA-001/002/004/005/006/009, VER-001…004, VER-007, VER-010, REP-001/002/005, RTE-008, RTE-015, RTE-001 | Scorecard live with ranges and catch rates; E0 limits calibrated; routing ADR merged with the 4-layer experiment results |
| **2 — Data** | Parts and pins are right | NET-*, PRT-*, ASM-001…004/007, STD-001…004 | Catalog audit 0 mismatches; golden pinouts complete; JLC coverage ≥ 95 % |
| **3 — Intent and DFx** | Catch what an EE review catches | INT-*, DFT-*, MEC-*, PCK-001/003/004/006, SCM-*, KRT-* | Seeded-defect catch 100 % for INT/DFT/MEC/KRT |
| **4 — Physical** | Hands-off copper for E0 | PLA-*, RTE-002…007, RTE-009…013, ASM-005, REP-004/006 | E0 routing targets of L4-RTE-005 met over ≥ 5 seeds |
| **5 — Simulation** | Simulation that speeds R&D | ANA-* | Model coverage ≥ 90 %; golden circuits validated |
| **Continuous** | Keep it honest | ROB-*, CHG-*, VER-005/009, STD-005…008 | Ratchet: no area drops a level |

Phases 0 and 1 come first because, until results are measured independently, progress on later phases can't be confirmed.

### 5.2 Envelope stages and gates

| Stage | Starts when | Work in the stage | Stage gate (= "stabilised") |
|---|---|---|---|
| **E0** | Now | Phases 0–5 on the E0 corpus | All §6 criteria met for E0 on **2 consecutive releases and ≥ 30 days** with the scorecard ratchet green; no open user-reported false pass |
| **E1** | E0 gate passed | Set active envelope to E1; extend corpus with classes B and C; recalibrate limits (L4-MEA-009); rerun phases for E1-tagged work: 0.4 mm fanout on 2 layers and denser placement (RTE-003, RTE-013, PLA-001), double-sided assembly and the PCBWay profile (ASM-001, ASM-005), 0402 land patterns (STD-004), boost / buck-boost models (ANA-002), panelisation (PCK-005) | Same as E0, on the E1 corpus, **and E0 still at Level 4** |
| **E2** | E1 gate passed | Set active envelope to E2; add class D; critical-net router (RTE-014), controlled impedance (STD-009), high-speed signal integrity (ANA-009), BGA fanout (RTE-003), PMIC sequencing rules (INT-006, ANA-003) | Same as E1, on the E2 corpus, **and E0 + E1 still at Level 4** |

Rules for every stage:
- A wider envelope never lowers a narrower one's level; a regression on E0 blocks E1 work from merging.
- Items not tagged with an envelope apply from E0 onwards. Items tagged **(E2)** are required only from the E2 stage.
- Before its stage starts, an envelope's features return `out_of_envelope` under `fabrication` (they still compile under `handoff`).

---

## 6. Level-4 exit criteria (per envelope)

OpenHaC claims "Level 4 for E*n*" only when, on the CI reference image:

1. Every area in §4 shows Level 4 on the scorecard for that envelope's corpus (all four §1.2 criteria).
2. Seeded-defect catch rate is 100 % across all areas.
3. Every reference-corpus board in the envelope meets its routing target (L4-RTE-005) and produces a fab + assembly package accepted by each supported profile.
4. Every release reproduces byte-identically from its manifest seed and toolchain fingerprint.
5. The envelope's out-of-envelope fixtures all return `out_of_envelope` under `fabrication`.
6. Every narrower envelope still meets criteria 1–5.

The README and CAPABILITY_MATRIX state the highest envelope that currently meets these criteria, and nothing wider.

## 7. Non-goals

- Level 5 (no human at all) for any envelope.
- E3 (DDR, RF, mains, flex, HDI, > 6 layers). These stay `handoff`-only until a follow-on spec.
- Starting E1 or E2 work before the previous envelope passes its gate (§5.2), apart from research spikes that don't merge into the compile path.
- EMC/safety **compliance** claims. The tool applies design rules; certification remains a lab and expert activity.
- HTTP fetch of vendor SPICE `.lib` (**SPS-019** remains reserved).
