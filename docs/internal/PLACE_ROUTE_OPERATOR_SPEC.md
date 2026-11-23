# OpenHaC — Place–Route Operator Specification (PRO)

**Purpose:** Normative contract for the **operator place → lock critical nets → FreeRouting leftovers → EE nudge** workflow suggested by the Aug 2022 Hacker News SKiDL + FreeRouting discussion ([item 32397061](https://news.ycombinator.com/item?id=32397061)). Turns that thread into executable OpenHaC work without claiming EMI/EMC or SI lab sign-off.

**Audience:** Core maintainers implementing PCB placement, FreeRouting handoff, LIVE overlay, stdlib recipes, and operator docs.

**Status:** Normative. Progress tracked in [IMPLEMENTATION_STATUS.md](./IMPLEMENTATION_STATUS.md) (PRO table).

**Relationship:** Additive **`PRO-*`** IDs. Does **not** reopen closed FAB / PERF / SSO-001…036 / LIVE-001…008 / PLC-001 / ABC-001…009 / ABC-016…050 Done rows except as **pointers**. Historical reserved stretch **ABC-010…015** is **claimed here** as **PRO-001…003** (see [ADVANCED_BOARD_CAPABILITIES_SPEC.md](./ADVANCED_BOARD_CAPABILITIES_SPEC.md)). Analogous to [WORKFLOW_GATES_SPEC.md](./WORKFLOW_GATES_SPEC.md) and [LIVE_KICAD_SPEC.md](./LIVE_KICAD_SPEC.md).

**Product scope:** [SCOPE.md](./SCOPE.md).

**Inspiration (HN thread, not a product claim):** SKiDL + FreeRouting for fast boards; wish for autoplacement (HierPlace injection); autoroute only non-critical leftovers; hybrid text+graphical review; backannotation; reusable circuits; footprint trust.

---

## Honest claims

| Area | Claim when PRO Done |
|------|---------------------|
| Per-net FR exclude | FreeRouting **runs** while named nets stay locked / unrouted by FR; other nets may get copper. Assistive only (**PCB-007**). |
| PCB place upgrades | Affinity first-pass honors edge connectors, keepout obstacles, and richer satellites. **Not** EMI/return-path-aware place. |
| LIVE hybrid / backannot | EE-drawn regions and overlay poses survive recompile; electrical SoT remains Python. |
| Workflow doc | Operator path is documented vs SKiDL+FR narrative. |
| Recipes / FP grades | Known-good `Module` packs + catalog footprint confidence gates under policy. |

OpenHaC does **not** claim: HS/RF/EMC lab pass from autoroute; plane-aware FR as SoT; full BGA escape; field solvers; that KiCad becomes electrical SoT.

---

## Modes and severity

| Mode | Network | FR with locked nets | Place upgrades |
|------|---------|---------------------|----------------|
| **handoff** | As usual | FR runs; locked nets excluded | Affinity default |
| **`--production` / fabrication** | Denied (**FAB-010**) | FR required when routing on; locked nets excluded; unrouted **critical** nets fail unless waived | Same; keepouts still post-checked |
| **`--no-route`** | n/a | DSN may still list exclusions | Place still runs |

| Severity | Meaning |
|----------|---------|
| **P0** | Silent whole-board FR skip when only some nets are locked; place ignores keepouts/edge in first pass |
| **P1** | Operator polish: docs, hybrid sheets, backannot, satellites |
| **P2** | Recipes / footprint grades |

Each requirement includes: **problem**, **current state**, **target state**, **acceptance criteria**, and **approach**.

---

## Product lock

- **Electrical SoT:** native graph / `Board` (Python HDL). **FAB-004** — no SKiDL dual-graph path.
- **Artwork overlay:** LIVE `.kicad_sch` / `.kicad_pcb` (pose + copper). KiCad is not ECO/BOM SoT.
- **FreeRouting:** assistive (**PCB-007**, **SIG-004**). Critical nets are **locked**, not “smart-routed.”
- **Schematic orphans / SSO-023:** out of this PRO PCB batch (pointer only).

```mermaid
flowchart LR
  HDL[Python_Board]
  Place[PCB_affinity_PRO030]
  Lock[Net_roles_PRO001]
  FR[FreeRouting_PRO002]
  LIVE[LIVE_nudge]
  Fab[Fab_export]
  HDL --> Place --> Lock --> FR --> LIVE --> Fab
```

---

## Batch A — Autoroute leftovers only (PRO-001…003)

Claims reserved **ABC-010** stretch: per-net FreeRouting exclude **without** skipping entire autoroute.

### PRO-001 — Net route roles

| Field | Content |
|-------|---------|
| **Severity** | P0 |
| **Problem** | Operators cannot express “lock USB_DP/DM; autoroute the rest” as a first-class API. |
| **Current state** | [`Board.declare_no_autoroute_net`](../../openhac/core/board.py) appends to `_no_autoroute_net_names`. Diff-pair helpers also declare no-autoroute. No `autoroute_ok` / `critical` distinction. |
| **Target state** | Net route role: `autoroute_ok` (default) / `manual` / `critical`. `declare_no_autoroute_net` maps to `manual` (or `critical` when policy says so). Optional `Net.set_route_role(...)` / `Board.declare_net_route_role(net, role)`. |
| **Acceptance criteria** | Unit test: declare roles on a fixture board; manifest lists roles; legacy `declare_no_autoroute_net` still populates the blocked set. |
| **Approach** | Extend `Board` + manifest writer; keep `_no_autoroute_net_names` as the blocked union of `manual`∪`critical`. |

### PRO-002 — True per-net FreeRouting exclude

| Field | Content |
|-------|---------|
| **Severity** | P0 |
| **Problem** | Any `_no_autoroute_net_names` entry causes [`phase_autoroute`](../../openhac/compiler/compile_pipeline.py) (~1002–1013) to **skip FreeRouting entirely** (raises `FreeRoutingNotFoundError` → pcbnew fallback) or **fail fabrication**. That is the opposite of “autoroute leftovers.” |
| **Current state** | Skip-all on any blocked net. [`fallback_route_with_pcbnew`](../../openhac/compiler/autoroute_cli.py) already accepts `no_autoroute_nets`. DSN/SES path does not pass per-net exclude into FreeRouting. |
| **Target state** | FreeRouting **runs** when configured. Blocked nets are excluded via DSN/netclass/session strategy documented in the approach notes (e.g. mark nets non-routable in Specctra rules / omit from routing set / post-strip). Other nets may receive tracks. Fabrication: FR must be available; blocked nets may remain unrouted; **critical** unrouted nets fail unless `quality_gates` waiver. |
| **Acceptance criteria** | Integration test replaces “skip FR when no-autoroute declared”: with FR available (or mocked DSN stage), board with one locked signal net still invokes FR path and produces tracks on at least one non-locked net; locked net has no new FR copper. Fabrication fixture with only `manual` locks does not raise the old “per-net exclusions are not supported” skip-all error. |
| **Approach** | Remove skip-all branch; thread blocked names into `run_freerouting` / DSN patch; document FR version limits. Keep pcbnew fallback respecting the same list. |

### PRO-003 — Manifest auto vs locked nets

| Field | Content |
|-------|---------|
| **Severity** | P1 |
| **Problem** | Audit trail does not show which nets FR was allowed to touch. |
| **Current state** | `.openhac-no-autoroute-constraints.json` + manifest `no_autoroute_nets` / PCB-007 fields ([`compile_manifest.py`](../../openhac/compiler/compile_manifest.py)). |
| **Target state** | Manifest includes `net_route_roles` (or equivalent), counts of `autoroute_ok` / `manual` / `critical`, and which path ran (`freerouting` / `unrouted` / `skipped`). Extend handoff JSON schema with a version bump note. |
| **Acceptance criteria** | Compile fixture asserts role counts and FR path key present when routing runs. |
| **Approach** | Extend existing PCB-007 writers; do not invent a second SoT file. |

---

## Batch B — Workflow documentation (PRO-010)

### PRO-010 — Operator workflow vs SKiDL+FR narrative

| Field | Content |
|-------|---------|
| **Severity** | P1 |
| **Problem** | HN readers (and new operators) lack a short map: HDL → sch stamp → place → lock critical → FR leftovers → LIVE nudge → fab. |
| **Current state** | README has schematic smoke and placement env tables; no dedicated “SKiDL-era workflow” doc. |
| **Target state** | [docs/WORKFLOW_SKIDL_ERA.md](../WORKFLOW_SKIDL_ERA.md) (or equivalent USER_GUIDE section) documenting the path, honest FR limits, and pointers to PRO/LIVE/SSO. Linked from README + USER_GUIDE. |
| **Acceptance criteria** | Doc exists; README links it; mentions PRO-001…003 and “do not autoroute HS/RF.” |
| **Approach** | Docs-only once PRO-001 API names are stable; can draft in parallel with stubs. |

---

## Batch C — Hybrid review + backannotation (PRO-020…021)

### PRO-020 — Sheet / module artwork role `auto` vs `hand`

| Field | Content |
|-------|---------|
| **Severity** | P1 |
| **Problem** | Company review cannot mix EE-drawn analog/power with regenerated interconnect (HN “skidl-block”). |
| **Current state** | LIVE-005/006 overlay keeps wires/poses for nets still in the graph; no explicit `hand` region API. |
| **Target state** | Module or sheet field `artwork_role=auto|hand` (or LIVE freeze-region). `hand` regions keep KiCad artwork on merge; `auto` regenerates from IR. Python remains electrical SoT — disagreement still fails LIVE-006. |
| **Acceptance criteria** | Fixture with one `hand` module: recompile with `--keep-kicad-artwork` preserves that module’s sch/pcb pose; `auto` module may move. |
| **Approach** | Extend LIVE overlay merge policy; pointer to LIVE-001…006 — do not reopen those IDs as Open. |

### PRO-021 — Backannotation / pose delta report

| Field | Content |
|-------|---------|
| **Severity** | P1 |
| **Problem** | Layout nudges are easy to clobber; no report of XY/rot deltas vs last overlay. |
| **Current state** | LIVE-003 keeps PCB pose; LIVE-010 IPC revert best-effort; PLC-001 checks overlay vs outline. ECO-001 is graph diff, not pose diff. |
| **Target state** | On freeze/keep-artwork compile, write a small pose-delta report (ref → Δx/Δy/Δrot) when overlay and fresh place disagree; never silently overwrite `hand` poses. |
| **Acceptance criteria** | Test: overlay pose differs from affinity seed → report lists the ref; `hand` / keep-artwork path does not move that footprint. |
| **Approach** | Build on LIVE parse + PLC-001; no new autorouter (**PLC-001** lock). |

---

## Batch D — PCB placement (PRO-030…032)

HierPlace-style injection point (devbisme): hierarchy/modules already define rooms — improve first-pass rules.

### PRO-030 — First-pass connector / edge constraints

| Field | Content |
|-------|---------|
| **Severity** | P0 |
| **Problem** | Connectors are not pinned to board edges on the default affinity first pass. |
| **Current state** | [`layout_heuristics.py`](../../openhac/compiler/layout_heuristics.py) `constrain_edge(TOP)` mainly on **repair retry**; effective under Z3 more than affinity. |
| **Target state** | Affinity floorplan ([`placement_engine.py`](../../openhac/compiler/placement_engine.py)) honors edge intents for connector-class modules on **first** `generate_layout` pass (name/role/`schematic_flow=io` / explicit `constrain_edge`). |
| **Acceptance criteria** | Fixture with a header module: after affinity place (no repair), module AABB touches or sits within edge margin of the declared edge. |
| **Approach** | Feed edge constraints into `apply_affinity_floorplan` / post-pack snap; keep Z3 path compatible. |

### PRO-031 — Keepouts as floorplan obstacles

| Field | Content |
|-------|---------|
| **Severity** | P0 |
| **Problem** | [`declare_keepout_rect`](../../openhac/core/board.py) / [`apply_keepout_rect_intents`](../../openhac/compiler/pcb_postprocess.py) emit rule areas **after** place — floorplan can park parts inside keepouts. |
| **Target state** | Affinity (and Z3 when used) treat keepout rects as **obstacles** during module pack; post emit remains for pcbnew. |
| **Acceptance criteria** | Fixture with a keepout in the center: no module AABB center (or courtyard) intersects the keepout after place (tolerance documented). |
| **Approach** | Pass keepout AABBs into `graph_pack_positions` / shelf pack; Z3: add non-overlap vs keepout rects. |

### PRO-032 — Richer satellites

| Field | Content |
|-------|---------|
| **Severity** | P1 |
| **Problem** | Only `*LocalCaps` / `*Decoupling` / explicit `cluster_with` merge into IC rooms ([`cluster_affinity.py`](../../openhac/compiler/cluster_affinity.py)). Crystals, terminations, LED straps stay orphan rooms. |
| **Target state** | Additional satellite heuristics (crystal/XTAL, term, LED/strap, USB-CC passives) via naming and/or pin-role / `cluster_with` docs. |
| **Acceptance criteria** | Fixture IC + crystal module (or named satellite): satellite packs inside/adjacent to parent room after clustering. |
| **Approach** | Extend cluster merge rules; document naming convention in PRO-010 / USER_GUIDE. |

**Non-goals (Batch D):** EMI/return-path place, length match, auto rotation search, schematic SSO orphan place (SSO-023 separate).

---

## Batch E — Reuse + footprint trust (PRO-040…041)

### PRO-040 — Stdlib recipes

| Field | Content |
|-------|---------|
| **Severity** | P2 |
| **Problem** | HN: everyone keeps a private stash of known-good circuits; EDA discourages reuse. |
| **Current state** | `openhac/stdlib/` modules exist; not versioned “recipes” with sch/compile smoke. |
| **Target state** | At least two versioned recipe packs (e.g. LDO+bulk/decoupling, USB-CC straps or RS-485 PHY) with offline compile and/or `--schematic-signoff --skip-layout` smoke. |
| **Acceptance criteria** | CI or pytest invokes recipe boards under `OPENHAC_NO_NETWORK=1`; green. |
| **Approach** | Prefer thin wrappers over `_offline_parts` / catalog; do not hardcode demo MPNs into `openhac/` core (UNF pointer). |

### PRO-041 — Footprint confidence grades

| Field | Content |
|-------|---------|
| **Severity** | P2 |
| **Problem** | HN footprint trust / IPC traceability; warehouse SKUs without FP confidence. |
| **Current state** | CAT completeness grades (`compile_ready` vs `warehouse`); UNF pin/FP-from-row still Open. |
| **Target state** | Catalog/manifest exposes footprint confidence (or reuse CAT tier). Under an explicit policy / fabrication gate, refuse **ungraded** or warehouse-only footprints. |
| **Acceptance criteria** | Fixture with warehouse-only FP fails when policy on; `compile_ready` FP passes. Docs cite CAT/UNF — do not reopen UNF tables wholesale. |
| **Approach** | Thin gate in fab policy + manifest field; pointer to [CATALOG_DEPTH_SPEC.md](./CATALOG_DEPTH_SPEC.md) / UNF-005. |

---

## Execution order

1. **PRO-001 → PRO-002 → PRO-003** (unblock true leftover FR)  
2. **PRO-010** (docs; parallel after API names stable)  
3. **PRO-030 → PRO-031 → PRO-032** (PCB place)  
4. **PRO-020 → PRO-021** (LIVE hybrid / backannot)  
5. **PRO-040 → PRO-041** (recipes / FP grades)

```mermaid
flowchart LR
  PRO001[PRO-001]
  PRO002[PRO-002]
  PRO003[PRO-003]
  PRO010[PRO-010]
  PRO020[PRO-020]
  PRO021[PRO-021]
  PRO030[PRO-030]
  PRO031[PRO-031]
  PRO032[PRO-032]
  PRO040[PRO-040]
  PRO041[PRO-041]
  PRO001 --> PRO002 --> PRO003
  PRO002 --> PRO010
  PRO030 --> PRO031 --> PRO032
  PRO020 --> PRO021
  PRO040 --> PRO041
```

---

## Non-goals (this revision)

- EMI/EMC/RF **performance** or lab certification from place/route  
- Full BGA escape router (ABC-031…035 remain stretch)  
- Field solver / impedance certification (ABC-041…045)  
- SKiDL runtime / `OPENHAC_LEGACY_SKIDL` dual-graph (**FAB-004**)  
- Reopening SSO-022 / SSO-032…036 electrical or schematic-place Done rows  
- Replacing KiCad ERC with a webview  
- HTTP fetch of vendor SPICE `.lib` (**SPS-019**)

---

## Pointers

| Topic | Spec |
|-------|------|
| Fab gates | [FABRICATION_READINESS_SPEC.md](./FABRICATION_READINESS_SPEC.md) |
| ABC Phase 1A reserved 010…015 | [ADVANCED_BOARD_CAPABILITIES_SPEC.md](./ADVANCED_BOARD_CAPABILITIES_SPEC.md) → PRO-001…003 |
| LIVE overlay | [LIVE_KICAD_SPEC.md](./LIVE_KICAD_SPEC.md) |
| PLC-001 overlay parity | [WORKFLOW_GATES_SPEC.md](./WORKFLOW_GATES_SPEC.md) |
| Schematic affinity / passive wires | [SCHEMATIC_SIGN_OFF_SPEC.md](./SCHEMATIC_SIGN_OFF_SPEC.md) SSO-032…036 / SSO-023 |
| Catalog depth | [CATALOG_DEPTH_SPEC.md](./CATALOG_DEPTH_SPEC.md) |
| Component-agnostic | [COMPONENT_AGNOSTIC_SPEC.md](./COMPONENT_AGNOSTIC_SPEC.md) |
