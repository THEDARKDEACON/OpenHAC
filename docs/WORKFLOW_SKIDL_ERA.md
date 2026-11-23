# Operator workflow: HDL → place → lock → FreeRouting leftovers

Short map for operators coming from the classic SKiDL + FreeRouting story (HN [item 32397061](https://news.ycombinator.com/item?id=32397061)). OpenHaC keeps **Python as the electrical source of truth** — FreeRouting and KiCad are assistive artwork tools, not ECO/BOM SoT.

## Path

1. **HDL** — `Board` / `Module` / `Component` in Python (native graph).
2. **Schematic stamp** — `openhac compile … --schematic-signoff` (or export sch) for EE review. Affinity symbol place + passive local wires: [SCHEMATIC_SIGN_OFF_SPEC.md](internal/SCHEMATIC_SIGN_OFF_SPEC.md) (**SSO-032…036**, **SSO-023**).
3. **PCB place** — affinity floorplan first pass: edge connectors (**PRO-030**), keepout obstacles (**PRO-031**), satellite clusters (`*LocalCaps` / `*Crystal` / … — **PRO-032**).
4. **Lock critical nets** — `board.declare_no_autoroute_net(net)` or `board.declare_net_route_role(net, "manual"|"critical")` (**PRO-001**). Diff-pair helpers also lock pairs.
5. **Autoroute leftovers** — FreeRouting **runs**; locked nets are Specctra `(type fix)` + post-import strip (**PRO-002**). Other nets may get copper. Do **not** expect HS/RF/USB diff pairs from the autorouter.
6. **LIVE nudge** — edit `.kicad_pcb` / sch overlay; recompile with `--keep-kicad-artwork` ([LIVE_KICAD_SPEC.md](internal/LIVE_KICAD_SPEC.md)). Mark EE-drawn modules `artwork_role="hand"` (**PRO-020**); `auto` regenerates. Pose deltas land in `{project}.openhac-pose-delta.json` (**PRO-021**).
7. **Fab** — `openhac export fab` / `--production` gates ([FABRICATION_READINESS_SPEC.md](internal/FABRICATION_READINESS_SPEC.md)). Optional `quality_gates['require_compile_ready_footprints']` (**PRO-041**).
8. **Reuse** — versioned packs under `openhac/stdlib/recipes/` (**PRO-040**): `LdoRailRecipe`, `UsbCcStrapsRecipe`, `Rs485PhyRecipe` (pass catalog rows; no hardcoded demo MPNs).

```mermaid
flowchart LR
  HDL[Python_Board]
  Place[PCB_affinity]
  Lock[Net_roles]
  FR[FreeRouting_leftovers]
  LIVE[LIVE_nudge]
  Fab[Fab_export]
  HDL --> Place --> Lock --> FR --> LIVE --> Fab
```

## Honest limits

- FreeRouting is **assistive** (**PCB-007**). Do not autoroute high-speed, RF, or precision analog and call it done.
- Manifest records `net_route_roles`, `no_autoroute_nets`, and `autoroute_path` (`freerouting` / `unrouted` / `dsn_only`) — **PRO-003**.
- No SKiDL dual-graph runtime (**FAB-004**). No EMI/EMC lab claim from place/route (**PRO** non-goals).

## Specs

| Topic | Doc |
|-------|-----|
| Place–route operator (**PRO-***) | [PLACE_ROUTE_OPERATOR_SPEC.md](internal/PLACE_ROUTE_OPERATOR_SPEC.md) |
| Status | [IMPLEMENTATION_STATUS.md](internal/IMPLEMENTATION_STATUS.md) |
| Product scope | [SCOPE.md](internal/SCOPE.md) |
| User guide | [USER_GUIDE.md](USER_GUIDE.md) |
