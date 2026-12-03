# ADR 0001 — Hybrid routing: deterministic pre-routing, seeded FreeRouting for leftovers

- **Status:** Accepted, 23 Nov 2026 (L4-RTE-001)
- **Spec:** [LEVEL4_READINESS_SPEC.md §4.9](../internal/LEVEL4_READINESS_SPEC.md)

## Context

Hands-off routing completes on boards up to about 23 parts on 2 layers and fails above that:
`rp2040_minimal` (31 parts, 0.4 mm QFN) leaves 21–40 connections unrouted and `uno_r3`
(48 parts) 6–17, across recorded runs. FreeRouting's result varies run to run (it shuffles nets
with an unseeded `java.util.Random`), and it does not length-match: the RP2040 USB pair routes
with 4.3 mm skew against a declared 0.5 mm.

Alternatives considered:

- **Replace FreeRouting.** No open router clearly beats it on small dense boards. OrthoRoute
  (MIT, GPU) targets large regular backplanes and BGA escape, routes on a one-direction-per-layer
  lattice that suits many layers rather than two, and needs an NVIDIA GPU, which conflicts with
  offline, reproducible builds. Commercial or cloud routers conflict with the same goal.
- **More FreeRouting retries.** Cheap, already used (best of 3 attempts); it does not change
  what is routable.

## Decision

FreeRouting stays, only for ordinary leftover signal nets, and becomes reproducible (seeded,
pinned build: L4-RTE-008). OpenHaC routes the structured parts first with deterministic,
rule-based code, locks that copper (PRO-002 `(type fix)`), then hands the rest to FreeRouting:

```
placement ─► layer policy ─► planes (GND / PWR) ─► fanout ─► decoupling + power stubs
          ─► critical nets (E2) ─► lock ─► FreeRouting (seeded) on leftovers
          ─► verify (L4-VER) ─► if incomplete: congestion map ─► re-place ─► repeat (≤ 3)
```

When nets stay unrouted the fix goes back to placement, not to more router retries. The router
sits behind one interface (L4-RTE-012) so another implementation can be benchmarked on the same
corpus.

## Baseline experiment (L4-RTE-015)

`rp2040_minimal` compiled unchanged except for the stackup: 4 layers, GND plane on In1.Cu and
3V3 plane on In2.Cu (exported to FreeRouting as planes), against the 2-layer reference. One
routing attempt per run (`OPENHAC_ROUTE_ATTEMPTS=1`), FreeRouting 2.1.0 headless, 300 s budget,
KiCad 10.0.6, 5 runs each (FreeRouting is unseeded, so runs differ).

| Stackup | Unconnected (min / median / max) | DRC errors | Router time |
|---|---|---|---|
| 2 layers (reference) | 29 / 35 / 37 | `skew_out_of_range` (USB pair) in 3 of 5 runs, nothing else | 74–259 s; 3 of 5 runs stopped by the time budget |
| 4 layers, GND + 3V3 planes | 20 / 33 / 43 | `skew_out_of_range` in 5 of 5 runs, nothing else | 258–259 s; 5 of 5 runs stopped by the time budget |

Same placement in both (global placement, 31 parts, 56.5 × 65.1 mm). Runs and logs:
`rte015/` in the session scratchpad; the script is `examples/complex_rp2040_minimal.py` with
`layers=4` and two extra `declare_copper_pour_intent` calls.

**Reading: inconclusive, not negative.** Planes alone did not move the median (35 → 33), but
three confounds stop this from showing the router or the density is the limit:

1. **Time-limited.** FreeRouting was stopped at its budget (85 % of 300 s) in 8 of 10 runs
   rather than finishing its passes. Whether more time helps is untested; the result may
   measure the budget as much as routability.
2. **Router exceptions.** FreeRouting 2.1.0 throws `ArrayIndexOutOfBoundsException` inside
   `BatchAutorouter.autoroute_pass` in 8 of 10 runs (0–38 per run; 3 of 5 two-layer runs,
   5 of 5 four-layer runs), aborting those passes. CI already uses 2.2.4.
3. **Plane layers exported as signal layers.** KiCad's DSN export marks In1.Cu / In2.Cu
   `(type signal)` although planes cover them, so FreeRouting may spend effort routing on
   them; they should be `(type power)`.

**Next runs before any router decision** (same placement, 5 seeds each): FreeRouting 2.2.4;
a 900 s budget; inner plane layers patched to `(type power)` in the DSN. If the exceptions
persist on 2.2.4 or completion stays far from target with all three fixed, that is evidence the
router itself is a cause and the revisit trigger below applies.

## Follow-up runs (2–3 Dec 2026)

The three confounds above were removed: FreeRouting 2.2.4 (the version CI downloads), a 900 s
budget, and the plane layers declared `(type power)`. Getting there exposed five defects, all
fixed before the runs below:

1. **FreeRouting 2.2.4 crashed on every headless run**: its config needs `profile.id`. It also
   attempted to send analytics; telemetry and analytics are now off.
2. **The first 4-layer trial had no planes while routing.** All pours were deferred until after
   FreeRouting (ABC-002), so it routed GND and 3V3 as traces on 4 signal layers. Inner planes are
   now placed before routing.
3. **FreeRouting has no fanout pass** (2.2.4 has no such setting), so plane-net pads got no via
   to their plane. OpenHaC now places locked fanout vias first (`plane_fanout.py`): 45 of 55
   plane-net pads on this board; the rest are 0.4 mm-pitch RP2040 supply pins with no room.
4. **FreeRouting routes other nets through fixed copper** (2.1.0 and 2.2.4, `fix` or `protect`):
   9–34 of 45 locked vias were crossed, each a short. Keepouts around fixed copper stop it.
5. **Thermal spokes were thinner than the zone's minimum width** and were deleted by the fill, so
   no thermal-relief pad (every through-hole pin on a plane) connected to a pour.

Also fixed on the way: attempts were scored before planes were refilled, and the delivered
project's board rules depended on whether a schematic was generated.

Same placement, FreeRouting 2.2.4, 900 s budget, one routing attempt per run, all fixes in:

| Stackup | Unrouted (min / median / max, 5 runs) | Router time | Other DRC errors |
|---|---|---|---|
| 2 layers | 17 / 19 / 19 | 212–303 s, never at the budget | USB `skew_out_of_range` 5/5; `starved_thermal` 2 in 4/5 |
| 4 layers, GND + 3V3 planes | 25 / 28 / 30 | 116–197 s, never at the budget | USB skew 4/5; `starved_thermal` 2–3 in 4/5 |

For comparison, FreeRouting 2.1.0 on 2 layers gave 29 / 35 / 37 (table above).

**Reading.**

- **The router version is the largest single effect** (median 35 → 19 on the same 2-layer
  board), and 2.1.0's in-pass exceptions are gone. CI already uses 2.2.4; local runs must too.
- **The 4-layer Sig / GND / PWR / Sig stackup did not help completion here.** Signals still have
  only the two outer layers, and fanout vias plus their keepouts take room there. Of 4-layer
  run 1's 29 unrouted, 10 were plane-net pins (mostly the RP2040 3V3 pins that could not be
  fanned out) and 19 signals, against 15 signals on 2 layers. Planes remain right for power
  and return paths, but they are not a routability fix for this class of board.
- **Nothing here points at the router as the remaining limit.** 2.2.4 finishes well inside its
  budget with no exceptions. The ~15–19 signals left on 2 layers sit around the 0.4 mm QFN:
  escape routing (L4-RTE-003 signal fanout) and placement congestion (L4-RTE-013) are the next
  levers, so the revisit trigger below is **not** met.
- **New honest DRC errors.** With spokes that survive the fill, 2–3 crowded decoupling-capacitor
  pads get one spoke where KiCad requires two (`starved_thermal`). Before the fix those pads had
  no zone connection at all and DRC did not report it. Policy choice pending: solid connection
  for SMD pads (lower inductance, tombstoning risk on small passives), one spoke allowed, or
  per-pad overrides / more room in placement.

### Router version trade-off (decided 3 Dec 2026: use both)

The full benchmark on FreeRouting 2.2.4 (300 s, as CI runs it) improved the hard boards and
regressed two small ones, and an isolation run on the same code shows the version is the cause:

| Board | FreeRouting 2.1.0 | FreeRouting 2.2.4 |
|---|---|---|
| `stm32_can_node` | 0 unconnected (2 of 2 runs) | 1 (`U4` pad 8, GND), 2 of 2 runs |
| `sensor_hub` | 0 unconnected (2 of 2 runs) | 1 (`EN`), 2 of 2 runs |
| `rp2040_minimal` | 21–40 across recorded runs | 17 |
| `uno_r3` | 6–17 across recorded runs | 5 |

**Decision: route with both.** `FREEROUTING_JAR` lists several jars (separated by `:`); routing
attempts alternate between them (2.2.4 first, then 2.1.0) and the best-scoring attempt is kept,
with the winning attempt and jar in the log. CI downloads both. On `sensor_hub` attempt 1
(2.2.4) left 1 unconnected, attempt 2 (2.1.0) left 0 and was kept. This is the first use of the
router interface idea (L4-RTE-012) in its simplest form: same input, several routers, the
verifier's score picks. Once FreeRouting is seeded (L4-RTE-008) the pair still gives two
reproducible attempts.

**Starved thermals: per-pad fix.** After routing, pads that KiCad's DRC reports as
`starved_thermal` get a solid zone connection and the zones are refilled; every other pad keeps
thermal relief, which protects small parts from tombstoning in reflow.

## Consequences

- Layer choice is by trial (L4-RTE-009): 2 layers when routing completes on ≥ 4 of 5 seeds,
  otherwise 4. The follow-up runs show 4 layers does not raise completion on its own, so the
  trial must compare completion, not assume 4 is better.
- Planes and fanout (L4-RTE-010, L4-RTE-003) come before any router change.
- **Revisit trigger:** if, with planes, fanout and the placement feedback loop in, the scorecard
  still shows the active envelope below its completion target for reasons the router itself
  causes (not placement or density), open a follow-on ADR to evaluate alternatives behind
  L4-RTE-012.
