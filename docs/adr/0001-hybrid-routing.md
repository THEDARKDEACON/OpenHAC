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

## Consequences

- Layer choice is by trial (L4-RTE-009): 2 layers when routing completes on ≥ 4 of 5 seeds,
  otherwise 4.
- Planes and fanout (L4-RTE-010, L4-RTE-003) come before any router change.
- **Revisit trigger:** if, with planes, fanout and the placement feedback loop in, the scorecard
  still shows the active envelope below its completion target for reasons the router itself
  causes (not placement or density), open a follow-on ADR to evaluate alternatives behind
  L4-RTE-012.
