"""Compile orchestration phases (thin slices for testing and future plugins).

``Board.compile`` builds a :class:`CompileState` and runs ordered phase callables.
Earlier phases (ERC, netlist) are independent of later ones (zip); failures still
leave prior artifacts on disk.
"""

from __future__ import annotations

import logging
import json
import os
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from openhac.core.board import Board
    from openhac.ir.circuit_ir import CircuitIR

logger = logging.getLogger("openhac.compile_pipeline")


def _note_suppressed(state, msg: str, *args) -> None:
    """Record a failure a phase chose to tolerate: WARNING log + ``state.suppressed_errors``.

    These handlers used to ``pass`` or log at DEBUG, so a skipped step (an artifact not
    written, a gate not evaluated) was invisible; the list is surfaced in the post-report
    and the manifest.
    """
    try:
        text = msg % args if args else msg
    except (TypeError, ValueError):
        text = " ".join([msg, *map(str, args)])
    logger.warning("Tolerated error: %s", text)
    errors = getattr(state, "suppressed_errors", None)
    if isinstance(errors, list):
        errors.append(text)


def _stamp_board(board: object, name: str, value: object) -> None:
    try:
        setattr(board, name, value)
    except Exception:
        pass


@dataclass
class CompileState:
    board: Board
    project_name: str
    generate_bom: bool
    auto_route: bool
    export_schematic: bool
    allow_risky_part_lookups: bool
    compile_goal: str = field(init=False)
    board_class: str = field(init=False)
    quality_gates: dict = field(init=False)
    kicad_sch_erc: bool
    kicad_sch_erc_format: str
    source_script_path: str | os.PathLike[str] | None
    output_dir: str | os.PathLike[str] | None
    release_zip_path: str | os.PathLike[str] | None
    bbox_padding_mm: float = 0.5
    module_clearance_mm: float = 0.0
    keep_kicad_artwork: bool = False
    regenerate_artwork: bool = False
    require_lock: bool = False
    lock_file: str | os.PathLike[str] | None = None
    placement_intent: bool = False
    require_testpoints: bool = False
    #: Handoff only: let a PCB missing netlist parts exit 0 (still logged + in the manifest).
    allow_incomplete_pcb: bool = False
    skip_layout: bool = field(init=False)
    net_path: str = field(init=False)
    bom_path: str | None = field(init=False)
    pcb_path: str = field(init=False)
    sch_path: str | None = field(init=False)
    pro_path: str | None = field(init=False)
    erc_report_name: str | None = field(default=None, init=False)
    pcb_metrics: dict = field(default_factory=dict, init=False)
    enrich_metrics: dict = field(default_factory=lambda: {"poisoned_parts": []}, init=False)
    omitted_footprint_refs: list[str] = field(default_factory=list, init=False)
    #: Frozen design graph (``phase_elaborate``); the single source for ERC/netlist/BOM/parity.
    cir: CircuitIR | None = field(default=None, init=False)
    #: Netlist -> PCB completeness: {"expected": int, "placed": int, "missing": [refs]}.
    pcb_parity: dict = field(default_factory=dict, init=False)
    #: KiCad DRC on the delivered board (``board_check.summarise``).
    board_check: dict = field(default_factory=dict, init=False)
    #: Measured limits of the active envelope (``envelope.EnvelopeReport``).
    envelope: Any = field(default=None, init=False)
    #: One ``programmability.ProcessorResult`` per processor, as dicts.
    programmability: list[dict] = field(default_factory=list, init=False)
    enrich_failures: list[dict] = field(default_factory=list, init=False)
    #: Failures a phase tolerated (see ``_note_suppressed``); reported, never silent.
    suppressed_errors: list[str] = field(default_factory=list, init=False)
    pad_pin_warnings: list[str] = field(default_factory=list, init=False)
    network_allowed_at_compile: bool | None = field(default=None, init=False)
    used_waivers: list[dict] = field(default_factory=list, init=False)
    fab_audit: dict = field(default_factory=dict, init=False)
    kicad_pcb_drc_report: str | None = field(default=None, init=False)
    schematic_signoff: bool = field(default=False, init=False)
    compile_profile: str = field(default="", init=False)
    lean_manifest: bool = field(default=False, init=False)
    phase_ms: dict = field(default_factory=dict, init=False)
    pcbnew_board: object | None = field(default=None, init=False)
    _owned_defer_pours: bool = field(default=False, init=False)
    _prev_defer_pours: str | None = field(default=None, init=False)
    artwork_overlay: object | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        self.skip_layout = os.environ.get("OPENHAC_SKIP_LAYOUT", "").lower() in ("1", "true", "yes")
        from openhac.core.board import _artifact_path
        self.compile_goal = self.board.effective_compile_goal()
        self.board_class = str(getattr(self.board, "board_class", "generic") or "generic")
        self.quality_gates = dict(getattr(self.board, "quality_gates", None) or {})
        env_sso = os.environ.get("OPENHAC_SCHEMATIC_SIGNOFF", "").strip().lower() in ("1", "true", "yes", "on")
        self.schematic_signoff = bool(getattr(self.board, "schematic_signoff", False)) or env_sso or bool(
            self.quality_gates.get("schematic_signoff")
        )
        if self.schematic_signoff:
            self.export_schematic = True
            self.kicad_sch_erc = True
        if self.require_testpoints:
            try:
                self.board._require_testpoints = True
            except Exception as _exc:
                _note_suppressed(self, "__post_init__: %s", _exc)
        if self.require_lock:
            try:
                self.board._require_lock = True
            except Exception as _exc:
                _note_suppressed(self, "__post_init__: %s", _exc)
        try:
            self.bbox_padding_mm = float(self.bbox_padding_mm or 0.0)  # STYLE-001: direct field access
        except Exception:
            self.bbox_padding_mm = 0.5

        self.net_path = _artifact_path(self.project_name, ".net", self.output_dir)
        self.bom_path = (
            _artifact_path(self.project_name, ".csv", self.output_dir) if self.generate_bom else None
        )
        self.pcb_path = _artifact_path(self.project_name, ".kicad_pcb", self.output_dir)
        # Autosize boards lock size_mm during layout; restore on fabrication retry.
        self.started_with_autosize = bool(getattr(self.board, "_size_mm_unspecified", False))


def phase_enrich_parts(state: CompileState) -> None:
    """Online enrichment phase to fill missing pinout/symbol metadata before pin access.

    This is best-effort in handoff mode, and required in fabrication mode (because implicit
    pins and pad mismatches make outputs non-fabricable).
    """
    attempted = 0
    updated = 0
    skipped = 0
    failed = 0
    try:
        from openhac.database.enrich import enrich_component_in_db, needs_pinout_database_enrich, network_allowed
    except Exception as e:
        logger.exception("Enrich module import failed (FAB-013)")
        state.enrich_failures.append({"generic_name": "*", "reason": f"import_failed:{e}"})
        state.enrich_metrics.update(
            {"attempted": 0, "updated": 0, "skipped": 0, "failed": 1, "network": None, "import_error": str(e)}
        )
        if state.compile_goal == "fabrication":
            raise RuntimeError(f"FAB-013: enrich import failed in fabrication mode: {e}") from e
        return

    allow_net = network_allowed()
    state.network_allowed_at_compile = bool(allow_net)
    if not allow_net and state.compile_goal == "fabrication":
        # Still allow the existing pinout gate to fail with a clearer list later.
        state.enrich_metrics.update({"attempted": 0, "updated": 0, "skipped": 0, "failed": 0, "network": False})
        return

    try:
        modules = state.board._get_all_modules()
    except Exception:
        modules = getattr(state.board, "modules", []) or []

    seen: set[str] = set()
    for mod in modules:
        for comp in getattr(mod, "components", []) or []:
            gn = str(getattr(comp, "generic_name", "") or "").strip()
            if not gn or gn in seen:
                continue
            seen.add(gn)
            try:
                cd = getattr(comp, "_comp_data", {}) or {}
                row = None
                try:
                    row = comp.db.get_component(gn)  # type: ignore[attr-defined]
                except Exception:
                    row = None
                row_d = dict(row) if row else None
                is_poisoned = gn in state.enrich_metrics.get("poisoned_parts", [])
                if not is_poisoned and not needs_pinout_database_enrich(cd.get("pinout_json"), catalog_row=row_d):
                    skipped += 1
                    continue
            except Exception as _exc:
                _note_suppressed(state, "phase_enrich_parts: %s", _exc)
            try:
                res = enrich_component_in_db(db=comp.db, generic_name=gn)  # type: ignore[attr-defined]
                if res.attempted:
                    attempted += 1
                if res.updated:
                    updated += 1
                elif res.attempted and not res.updated and (res.reason or "").startswith("lookup_failed"):
                    failed += 1
                    state.enrich_failures.append({"generic_name": gn, "reason": res.reason or "lookup_failed"})
            except Exception as e:
                failed += 1
                state.enrich_failures.append({"generic_name": gn, "reason": str(e)})
                logger.warning("Enrich failed for %s: %s", gn, e)

    state.enrich_metrics.update({
        "attempted": attempted,
        "updated": updated,
        "skipped": skipped,
        "failed": failed,
        "network": bool(allow_net),
    })
    
    # [Professional Grade] Sync enriched metadata back to live objects
    # This ensures that 3D model overrides and footprint fixes are visible to the layout engine
    for mod in modules:
        for comp in getattr(mod, "components", []) or []:
            if hasattr(comp, "refresh_from_db"):
                comp.refresh_from_db()

    if attempted or updated or failed:
        logger.info(
            "Enrichment: attempted=%s updated=%s skipped=%s failed=%s network=%s",
            attempted,
            updated,
            skipped,
            failed,
            bool(allow_net),
        )

    if state.compile_goal == "fabrication" and state.enrich_failures:
        reasons = ", ".join(
            f"{x.get('generic_name')}:{x.get('reason')}" for x in state.enrich_failures[:12]
        )
        raise RuntimeError(
            "FAB-013: enrich lookup failed in fabrication mode "
            f"({len(state.enrich_failures)} failure(s): {reasons})"
        )

def phase_audit_database(state: CompileState) -> None:
    """Enterprise Data Integrity Phase: Audit database for poisoned or missing assets.
    
    Identifies components that need re-enrichment due to file loss or suspicious heuristics.
    """
    logger.info("Enterprise Phase 0: Auditing Database Integrity...")
    
    try:
        modules = state.board._get_all_modules()
    except Exception:
        modules = getattr(state.board, "modules", []) or []

    gns = []
    for mod in modules:
        for comp in getattr(mod, "components", []) or []:
            gn = str(getattr(comp, "generic_name", "") or "").strip()
            if gn:
                gns.append(gn)
    
    if not gns:
        return

    # Check the first component's DB (all components share the same DB connection usually)
    first_comp = None
    for mod in modules:
        for comp in getattr(mod, "components", []) or []:
            if hasattr(comp, "db"):
                first_comp = comp
                break
        if first_comp:
                break  # STYLE-003: expanded for readability
    
    if not first_comp:
        return

    poisoned = first_comp.db.audit_data_integrity(gns)
    if poisoned:
        logger.warning("Audit found %s poisoned or incomplete part(s) in DB: %s", len(poisoned), poisoned)
        # Store poisoned list in state for phase_enrich_parts to consume
        state.enrich_metrics["poisoned_parts"] = poisoned
    else:
        logger.info("Audit: Database integrity verified for %s components.", len(gns))


def phase_propagate_currents(state: CompileState) -> None:
    """Heuristic current propagation for physics-based trace width generation (IPC-2221).
    
    Discovers current ratings from component generic names, values, or metadata 
    and applies them to the connected nets. Then enforces PWR-022 under fabrication.
    """
    import re
    try:
        modules = state.board._get_all_modules()
    except Exception:
        modules = getattr(state.board, "modules", []) or []

    net_currents: dict[str, float] = {}

    def _extract_amps(s: str | None) -> float | None:
        if not s: return None
        # Match 10A, 5.5A, 500mA with word boundaries to avoid 74AHCT -> 74A
        m = re.search(r"\b(\d+\.?\d*)\s*([mM]?[aA])\b", str(s))
        if m:
            val = float(m.group(1))
            unit = m.group(2).lower()
            if unit == "ma":
                return val / 1000.0
            return val
        return None

    for mod in modules:
        for comp in getattr(mod, "components", []) or []:
            # Check generic name and value for current hints
            rating = _extract_amps(getattr(comp, "generic_name", ""))
            if rating is None:
                rating = _extract_amps(getattr(comp, "value", ""))
            
            if rating is not None and rating > 0:
                # Apply this rating to all 'power_out', 'bidirectional', or 'passive' pins 
                # (to catch fuses/sensors) of this component if they aren't already set higher.
                for pin in comp.part.get_pins():
                    if pin.net and pin.pin_type in ("power_out", "bidirectional", "passive"):
                        curr = getattr(pin.net, "current_a", 0.0)
                        if rating > curr:
                            pin.net.set_current(rating)
                            net_currents[pin.net.name] = rating

    # PWR-024: heuristic stamps get provenance; fabrication gate ignores them.
    prov = dict(getattr(state.board, "_net_current_provenance", None) or {})
    if net_currents:
        logger.info("Current Propagation: identified %s net(s) with physics-based current ratings.", len(net_currents))
        for name, amps in net_currents.items():
            logger.debug("  - Net %s: %.3f A", name, amps)
            if prov.get(name) != "declared":
                prov[name] = "heuristic"
        state.board._net_current_provenance = prov  # type: ignore[attr-defined]

    try:
        from openhac.compiler.electrical_context import build_electrical_context

        state.board._electrical_context = build_electrical_context(state.board)
        # Merge heuristic provenance that ElectricalContext may not know about.
        ctx = state.board._electrical_context
        for name, p in prov.items():
            if name in ctx.net_currents and ctx.net_current_provenance.get(name) != "declared":
                ctx.net_current_provenance[name] = p  # type: ignore[assignment]
    except Exception as e:
        _note_suppressed(state, 'ElectricalContext build skipped: %s', e)

    from openhac.compiler.pcb_physics import assert_power_net_currents

    fab = str(getattr(state, "compile_goal", "") or getattr(state.board, "compile_goal", "") or "") == "fabrication"
    assert_power_net_currents(state.board, fabrication=fab)


def phase_post_layout_checks(state: CompileState) -> None:
    """Post-layout checks gated by compile goal.

    Handoff mode: warnings are acceptable to preserve artifacts for review.
    Fabrication mode: later phases will treat violations as build-stopping errors.
    """
    if state.skip_layout:
        return
    if not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.pcb_fit import pcb_fit_violations_for_pcb_path
    from openhac.compiler.rule_check import DRCViolationError

    margin_mm = float(getattr(state, "bbox_padding_mm", 0.5) or 0.0)

    env_ov = os.environ.get("OPENHAC_PCB_CHECK_FP_OVERLAP", "").strip().lower()
    if env_ov in ("0", "false", "no", "off"):
        check_fp_overlap = False
    elif env_ov in ("1", "true", "yes", "on"):
        check_fp_overlap = True
    else:
        check_fp_overlap = state.compile_goal == "fabrication"
    try:
        clr_env = os.environ.get("OPENHAC_FP_OVERLAP_CLEARANCE_MM", "").strip()
        fp_clr = float(clr_env) if clr_env else 0.0  # a courtyard already includes its spacing
    except Exception:
        fp_clr = 0.0

    viols = pcb_fit_violations_for_pcb_path(
        state.pcb_path,
        state.board,
        margin_mm=margin_mm,
        check_keepouts=True,
        check_fp_overlap=check_fp_overlap,
        fp_overlap_clearance_mm=fp_clr,
    )
    if not viols:
        return
    if state.compile_goal == "fabrication":
        raise DRCViolationError("PCB fit gate failed (fabrication mode):\n" + "\n".join(f"  • {v}" for v in viols))
    for v in viols:
        logger.warning("%s", v)
    return


def _reconcile_circuit_refdes(groomed_part_ids: set, groom_counters: dict[str, int]) -> None:
    """Keep designators unique after grooming renumbers the module tree.

    Grooming numbers tree parts from 1 per prefix, but parts outside the tree (PWR_FLAGs,
    ad-hoc circuit parts) keep the designator the circuit counter gave them at
    construction, and parts created later (``ensure_power_flags``) draw from that same
    counter. Without this step a groomed ``U1`` and an injected PWR_FLAG ``U1`` coexist,
    and the refdes-keyed IR silently drops one of them from the netlist.
    """
    from openhac.circuit import get_default_circuit

    circuit = get_default_circuit()
    parts = list(getattr(circuit, "parts", []) or [])

    def _pid(p):
        return getattr(p, "_part_id", id(p))

    taken = {str(getattr(p, "refdes", "") or "") for p in parts if _pid(p) in groomed_part_ids}
    counters = dict(groom_counters)
    for p in parts:
        if _pid(p) in groomed_part_ids:
            continue
        ref = str(getattr(p, "refdes", "") or "")
        m = re.match(r"^(.*?)(\d+)$", ref)
        prefix, num = (m.group(1), int(m.group(2))) if m else ((ref or "U"), 0)
        if ref and ref not in taken:
            taken.add(ref)
            counters[prefix] = max(counters.get(prefix, 0), num)
            continue
        n = counters.get(prefix, 0) + 1
        while f"{prefix}{n}" in taken:
            n += 1
        new_ref = f"{prefix}{n}"
        logger.info("Refdes %s collides after grooming; renumbered to %s.", ref or "(none)", new_ref)
        p.refdes = new_ref
        if hasattr(p, "ref"):
            p.ref = new_ref
        counters[prefix] = n
        taken.add(new_ref)

    circuit_counters = getattr(circuit, "_refdes_counters", None)
    if isinstance(circuit_counters, dict):
        for prefix, n in counters.items():
            circuit_counters[prefix] = max(circuit_counters.get(prefix, 0), n)


from openhac.util.net_names import is_rail_name as _is_rail_name  # noqa: E402


def phase_groom_metadata(state: CompileState) -> None:
    """Enterprise Phase A: Deterministic RefDes Assignment and Net Categorization.
    
    Locks all component designators and identifies semantic net types before synthesis.
    """
    groom_board_metadata(state.board)


def groom_board_metadata(board) -> None:
    """Designators in module-tree order and net types, for any flow that names parts
    (``compile`` and ``simulate`` alike: a SPICE deck must call U1 what the board calls U1).
    """
    logger.info("Enterprise Phase A: Grooming Project Metadata (RefDes & Net Typing)...")
    
    # 1. Deterministic RefDes Assignment (Recursive Tree Order)
    seen_parts = set()
    ref_counters: dict[str, int] = {}
    
    from openhac.core.base import Component
    from openhac.core.module import Module

    def _groom_node(node, current_path=""):
        # Determine child items (Modules have 'components', Board has 'modules')
        if isinstance(node, Module):
            items = getattr(node, "components", []) or []
            mod_name = str(node.name)
            current_path = f"{current_path}.{mod_name}" if current_path else mod_name
        elif hasattr(node, "modules"): # Top-level Board
            items = getattr(node, "modules", []) or []
        else:
            items = []
        
        # 1. Process Components at this level
        # We sort by generic_name then by the stable part ID to ensure deterministic but unique order
        comps = sorted([i for i in items if isinstance(i, Component)], key=lambda x: (getattr(x, "generic_name", ""), getattr(getattr(x, "part", object()), "_part_id", id(x))))
        for c in comps:
            p = getattr(c, "part", None)
            pid = getattr(p, "_part_id", id(p)) if p else None
            if p and pid not in seen_parts:
                seen_parts.add(pid)
                # Tag the part with the module name for the schematic emitter
                p._module_name = current_path
                if hasattr(p, "fields") and isinstance(p.fields, dict):
                    p.fields["OpenHaC_Module"] = current_path
                from openhac.core.refdes import get_refdes_prefix
                cat = getattr(c, "_comp_data", {}).get("category")
                pref = get_refdes_prefix(cat, generic_name=c.generic_name, mpn=getattr(c, "generic_name", ""))
                
                count = ref_counters.get(pref, 0) + 1
                ref_counters[pref] = count
                p.refdes = f"{pref}{count}"
                if hasattr(p, "ref"): p.ref = p.refdes
                logger.info("Groomed: %s -> %s (Sheet: %s)", c.generic_name, p.refdes, current_path)  # STYLE-007
        
        # 2. Recurse into Sub-Modules
        submods = sorted([i for i in items if isinstance(i, Module)], key=lambda x: getattr(x, "name", ""))
        for sm in submods:
            _groom_node(sm, current_path=current_path)

    _groom_node(board)
    _reconcile_circuit_refdes(seen_parts, ref_counters)

    # 2. Semantic Net Categorization
    from openhac.circuit import get_default_circuit
    circuit = get_default_circuit()
    nets = getattr(circuit, "nets", [])
    for net in nets:
        n_upper = (getattr(net, "name", "") or str(net)).upper()
        
        net_type = "signal"
        if any(p in n_upper for p in ("GND", "VSS", "EARTH", "RETURN", "COMMON")):
            net_type = "gnd"
        elif _is_rail_name(n_upper):
            net_type = "power"
        elif "[" in n_upper and "]" in n_upper:
            net_type = "bus"
            
        if net_type == "signal":
            for p in getattr(net, "pins", []):
                pt = getattr(p, "pin_type", "").lower()
                if "ground" in pt:
                    net_type = "gnd"
                    break
                if "power" in pt:
                    net_type = "power"
                    break
        
        setattr(net, "_openhac_net_type", net_type)
        logger.debug(f"Net {n_upper} categorized as {net_type}")

    logger.info(f"Grooming complete: {len(seen_parts)} parts named, {len(nets)} nets categorized.")


def phase_fixup_power_flags(state: CompileState) -> None:
    """Automatically add PWR_FLAG components to nets categorized as 'power' or 'gnd' (SCH-004)."""
    from openhac.compiler.rule_check import ensure_power_flags

    ensure_power_flags(state.board)


def phase_warn_multilayer_stackup(state: CompileState) -> None:
    b = state.board
    if int(b.layers) > 2:
        logger.info(
            "Board.layers=%s: KiCad copper layers are enabled from this count (PCB-003). "
            "Declare inner-plane pours with declare_copper_pour_intent (In1.Cu / In2.Cu); "
            "see docs/stackup_template.yaml (SIG-001).",
            b.layers,
        )


def _record_used_waiver(state: CompileState, rule_id: str, *, source: str, reason: str = "") -> None:
    """Append a used-waiver record to state / board for fab_audit + manifest (FAB-062)."""
    rec = {
        "rule_id": str(rule_id),
        "source": str(source),
        "reason": str(reason or ""),
    }
    state.used_waivers.append(rec)
    try:
        audit = dict(getattr(state, "fab_audit", None) or {})
        used = list(audit.get("used_waivers") or [])
        used.append(rec)
        audit["used_waivers"] = used
        state.fab_audit = audit
    except Exception as _exc:
        _note_suppressed(state, "_record_used_waiver: %s", _exc)
    try:
        board_used = list(getattr(state.board, "_used_waivers", None) or [])
        board_used.append(rec)
        _stamp_board(state.board, "_used_waivers", board_used)
    except Exception as _exc:
        _note_suppressed(state, "_record_used_waiver: %s", _exc)


def phase_verify_constraints(state: CompileState) -> None:
    """L4-VER-006: re-measure declared placement constraints on the delivered board."""
    if state.skip_layout or not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.constraint_verify import PLUG_RULE, verify_constraints, write_constraints, write_report

    base = Path(state.pcb_path)
    cpath = base.with_name(f"{state.project_name}.openhac-constraints.json")
    if not write_constraints(state.board, cpath):
        return
    results = verify_constraints(base, cpath)
    write_report(results, base.with_name(f"{state.project_name}.openhac-constraint-check.json"))
    if state.board.has_waiver(PLUG_RULE):
        for r in results:
            if r.kind == "plug_access" and r.state == "fail":
                r.state, r.reason = "pass", f"waived ({PLUG_RULE}): measured {r.measured}"
                _record_used_waiver(state, PLUG_RULE, source="Board.waive", reason=f"{r.label}: {r.measured}")
    bad = [r for r in results if r.state != "pass"]
    for r in bad:
        logger.warning("Constraint %s (%s) %s: required %s, measured %s%s", r.kind, r.label, r.state,
                       r.required, r.measured, f" ({r.reason})" if r.reason else "")
    logger.info("Constraint re-measure: %d/%d pass", len(results) - len(bad), len(results))
    if bad and state.compile_goal == "fabrication":
        from openhac.compiler.rule_check import DRCViolationError

        raise DRCViolationError(
            "Placement constraints not met on the delivered board:\n"
            + "\n".join(f"  • {r.kind} {r.label}: required {r.required}, measured {r.measured or r.reason}"
                         for r in bad)
        )


def phase_pcb_parity(state: CompileState) -> None:
    """Netlist -> PCB completeness: every physical, non-DNP netlist part must be on the board.

    KiCad DRC cannot see a part that was never placed (no pads, so nothing unconnected),
    so a handoff compile used to report success with most of the board missing.
    Fabrication fails here; handoff records the gap and fails at the end of the compile
    (after artifacts are written) unless ``allow_incomplete_pcb`` is set.
    """
    if state.skip_layout or not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.board_parity import describe_missing, pcb_parity
    from openhac.compiler.elaborator import elaborate
    from openhac.core.exceptions import IncompleteBoardError

    cir = state.cir if state.cir is not None else elaborate(board=state.board)
    state.pcb_parity = pcb_parity(cir, state.pcb_path)
    if not state.pcb_parity["missing"]:
        logger.info(
            "PCB parity: %s/%s netlist parts placed.",
            state.pcb_parity["placed"],
            state.pcb_parity["expected"],
        )
        return
    summary = describe_missing(state.pcb_parity)
    if state.compile_goal == "fabrication":
        raise IncompleteBoardError(summary)
    logger.error("%s", summary)


def phase_completeness_gate(state: CompileState) -> None:
    """Final handoff gate: fail after artifacts are written if the PCB is incomplete."""
    missing = list((state.pcb_parity or {}).get("missing") or [])
    if not missing:
        return
    from openhac.compiler.board_parity import describe_missing
    from openhac.core.exceptions import IncompleteBoardError

    summary = describe_missing(state.pcb_parity)
    if state.allow_incomplete_pcb:
        logger.error("INCOMPLETE PCB (allowed by --allow-incomplete-pcb):\n%s", summary)
        return
    raise IncompleteBoardError(
        summary
        + "\nArtifacts were written for review. Install the missing footprints, or pass "
        "--allow-incomplete-pcb to accept a partial board."
    )


def phase_kicad_pcb_drc(state: CompileState) -> None:
    """Fabrication-mode PCB DRC gate via `kicad-cli pcb drc`."""
    if state.compile_goal != "fabrication":
        return
    if state.skip_layout:
        return
    if not state.auto_route:
        # FAB-061: --no-route under fabrication requires an explicit waiver; do not silent-skip.
        from openhac.core.base import OpenHaCError

        qg = dict(state.quality_gates or {})
        waived = bool(qg.get("waive_no_route_drc"))
        reason = ""
        source = ""
        if waived:
            source = "quality_gates.waive_no_route_drc"
            reason = str(qg.get("waive_no_route_drc") if not isinstance(qg.get("waive_no_route_drc"), bool) else "")
        board = state.board
        if not waived and hasattr(board, "has_waiver") and board.has_waiver("FAB-061"):
            waived = True
            source = "Board.waive(FAB-061)"
            for w in getattr(board, "_waivers", None) or []:
                if str((w or {}).get("rule_id") or "") == "FAB-061":
                    reason = str((w or {}).get("reason") or "")
                    break
        if not waived:
            for w in getattr(board, "_waivers", None) or []:
                rid = str((w or {}).get("rule_id") or "").strip()
                if rid in ("FAB-061", "no_route_drc"):
                    waived = True
                    source = f"Board.waive({rid})"
                    reason = str((w or {}).get("reason") or "")
                    break
        if waived:
            logger.info(
                "FAB-061: skipping KiCad PCB DRC while auto_route is disabled (--no-route); "
                "waiver %s%s",
                source,
                f" ({reason})" if reason else "",
            )
            _record_used_waiver(state, "FAB-061", source=source or "waiver", reason=reason)
            return
        raise OpenHaCError(
            "FAB-061: refusing --no-route under fabrication without a DRC waiver. "
            "Call Board.waive('FAB-061', reason=...) or set "
            "Board.quality_gates['waive_no_route_drc']=True, or enable autoroute."
        )
    if not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.kicad_pcb_drc import run_kicad_pcb_drc

    # Write a report artifact next to other outputs for debugging.
    report = None
    try:
        report = Path(state.output_dir) / f"{state.project_name}.kicad_pcb.drc.txt" if state.output_dir else None
    except Exception:
        report = None
    run_kicad_pcb_drc(state.pcb_path, output_report=report, strict=True)
    if report is not None:
        state.kicad_pcb_drc_report = str(report)
        try:
            _stamp_board(state.board, "_last_kicad_pcb_drc_report", str(report))
        except Exception as _exc:
            _note_suppressed(state, "phase_kicad_pcb_drc: %s", _exc)


def phase_independent_rules(state: CompileState) -> None:
    """L4-VER-002: the delivered copper against rules derived again from the design (currents,
    working voltages) and the fab's minimums, not from the rule files the layout step wrote.
    Fabrication fails on any violation; handoff reports it."""
    if state.skip_layout or not Path(state.pcb_path).is_file() or not board_was_routed(state.board):
        return
    from openhac.compiler.independent_rules import check_independent_rules, describe

    pcb = Path(state.pcb_path)
    rep = check_independent_rules(pcb, state.board, pcb.with_name(f"{state.project_name}.openhac-independent-drc.json"))
    state.fab_audit["independent_rules"] = {k: rep.get(k) for k in ("checked", "why", "by_type")}
    if not rep.get("checked"):
        if state.compile_goal == "fabrication":
            from openhac.core.base import OpenHaCError

            raise OpenHaCError(f"L4-VER-002: the delivered board could not be re-checked: {rep.get('why')}")
        logger.warning("L4-VER-002: independent rule check not run: %s", rep.get("why"))
        return
    if not rep["violations"]:
        logger.info("L4-VER-002: delivered copper meets the design's currents, voltages and %s minimums.",
                    rep["rules"]["fab"]["profile"])
        return
    msg = describe(rep)
    if state.compile_goal == "fabrication":
        from openhac.compiler.rule_check import DRCViolationError

        raise DRCViolationError(msg)
    logger.warning("%s", msg)


def board_was_routed(board: object) -> bool:
    return str(getattr(board, "_last_autoroute_path", "") or "") not in ("", "dsn_only", "skipped", "unrouted")


def phase_board_check(state: CompileState) -> None:
    """KiCad DRC on the delivered board under its final rules: shorts and missing connections
    go in the log, the post-report and the compile's last line (``board_check``).

    Reports only. Handoff still writes its files and exits 0 with a board that needs work;
    fabrication has its own gates (``phase_kicad_pcb_drc``, ``phase_routing_metrics``)."""
    if state.skip_layout or not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.board_check import check_board, detail_lines
    from openhac.compiler.compile_manifest import merge_constraint_rules

    pcb = Path(state.pcb_path)
    try:
        merge_constraint_rules(pcb.parent, state.project_name, state.board)
        state.board_check = check_board(pcb, pcb.with_name(f"{state.project_name}.openhac-drc.json"))
    except Exception as e:  # noqa: BLE001 - "not checked" is itself reported, never a pass
        _note_suppressed(state, "Board check failed: %s", e)
        state.board_check = {"checked": False, "why": str(e)}
    from openhac.compiler.hv_checks import HAZARDOUS_V, net_working_voltages

    volts = max(net_working_voltages(state.board).values(), default=0.0)
    if volts >= HAZARDOUS_V:
        state.board_check["high_voltage_v"] = volts
    _stamp_board(state.board, "_last_board_check", dict(state.board_check))
    for line in detail_lines(state.board_check, routed=board_was_routed(state.board)):
        logger.warning("Board check: %s", line)


def phase_catalog_lock(state: CompileState) -> None:
    """LOCK-001: fail-closed when a lock is present under fabrication / --require-lock."""
    from openhac.database.catalog_lock import discover_lock_path, enforce_lock
    from openhac.core.exceptions import CatalogLockError

    require = bool(getattr(state, "require_lock", False)) or bool(
        getattr(state.board, "_require_lock", False)
    )
    fab = str(getattr(state, "compile_goal", "") or "").strip().lower() in ("fabrication", "fab")
    lock = discover_lock_path(
        script_path=state.source_script_path,
        output_dir=state.output_dir,
        project_name=state.project_name,
        explicit=getattr(state, "lock_file", None),
    )
    if lock is not None and not Path(lock).is_file():
        lock = None
    if require and lock is None:
        raise CatalogLockError(
            "LOCK-001: --require-lock set but no openhac.lock "
            f"(or {{project}}.openhac-lock.json) found for {state.project_name}"
        )
    if lock is None:
        profile = str(getattr(state, "compile_profile", "") or "")
        preview = profile in ("preview", "preview_pcb", "preview-pcb", "logic")
        if preview or bool(getattr(state, "lean_manifest", False)):
            return
        logger.warning(
            "LOCK-001: no catalog lockfile next to the board; handoff continues. "
            "Pass --require-lock to fail closed, or run `openhac lock`."
        )
        try:
            state.board._lock_missing_warning = True
        except Exception as _exc:
            _note_suppressed(state, "phase_catalog_lock: %s", _exc)
        return
    fail_closed = bool(require or fab)
    msgs = enforce_lock(state.board, lock, fail_closed=fail_closed)
    try:
        state.board._lock_mismatch = list(msgs)
        state.board._lock_path = str(lock)
    except Exception as _exc:
        _note_suppressed(state, "phase_catalog_lock: %s", _exc)


def phase_placement_intent(state: CompileState) -> None:
    """PLC-001: overlay pose vs outline / courtyard when freeze or --placement-intent."""
    keep = bool(getattr(state, "keep_kicad_artwork", False))
    intent = bool(getattr(state, "placement_intent", False)) or bool(
        getattr(state.board, "_placement_intent", False)
    )
    if not (keep or intent):
        return
    overlay = getattr(state, "artwork_overlay", None) or getattr(state.board, "_kicad_artwork_overlay", None)
    if overlay is None:
        return
    from openhac.compiler.placement_intent import check_overlay_placement

    check_overlay_placement(overlay, state.board, fail=True)


def phase_pose_delta(state: CompileState) -> None:
    """PRO-021: write overlay vs fresh-place pose delta after layout when keep-artwork."""
    keep = bool(getattr(state, "keep_kicad_artwork", False))
    if not keep and not getattr(state.board, "_kicad_artwork_overlay", None):
        return
    from openhac.compiler.placement_intent import flush_pose_delta_report

    try:
        flush_pose_delta_report(
            Path(state.output_dir) if state.output_dir is not None else None,
            state.project_name,
            board=state.board,
        )
    except Exception as e:
        _note_suppressed(state, 'PRO-021 pose-delta flush skipped: %s', e)


def phase_eco(state: CompileState) -> None:
    """ECO-001: graph diff vs previous snapshot in the output dir."""
    profile = str(getattr(state, "compile_profile", "") or "")
    overlay = getattr(state, "artwork_overlay", None) or getattr(state.board, "_kicad_artwork_overlay", None)
    preview = profile in ("preview", "preview_pcb", "preview-pcb")
    if preview and (overlay is None or not getattr(overlay, "merged", False)):
        return
    from openhac.compiler.eco import write_eco_report

    try:
        path = write_eco_report(
            Path(state.output_dir) if state.output_dir is not None else None,
            state.project_name,
            board=state.board,
            overlay=overlay,
        )
        try:
            state.board._last_eco_path = str(path)
        except Exception as _exc:
            _note_suppressed(state, "phase_eco: %s", _exc)
    except Exception as e:
        logger.warning("ECO-001: failed to write eco report: %s", e)


def phase_source_parts(state: CompileState) -> None:
    """Fill missing assembler part numbers (LCSC) from evidence; report every decision."""
    if not state.bom_path:
        return
    if (os.environ.get("OPENHAC_SOURCING") or "1").strip().lower() in ("0", "false", "no", "off"):
        return
    from openhac.compiler.sourcing import source_board

    try:
        source_board(state.board, state.output_dir, state.project_name)
    except Exception as e:  # noqa: BLE001 - sourcing never blocks a build; the BOM shows the gap
        logger.warning("Part sourcing skipped: %s", e)


def phase_elaborate(state: CompileState) -> None:
    """Freeze the design graph once (CircuitIR). ERC, netlist, BOM and the PCB parity gate
    all read this snapshot, so they cannot disagree about which parts and nets exist."""
    from openhac.compiler.elaborator import elaborate

    state.cir = elaborate(board=state.board)


def _design(state: CompileState) -> CircuitIR:
    if state.cir is None:
        raise RuntimeError("the design graph has not been frozen yet (phase_elaborate)")
    return state.cir


def _settle_envelope(state: CompileState) -> None:
    """Write the envelope report; under fabrication refuse a board beyond a limit."""
    from openhac.compiler.envelope import OutOfEnvelopeError, refusal, write_report

    rep = state.envelope
    write_report(rep, state.output_dir, state.project_name)
    _stamp_board(state.board, "_last_envelope", rep.as_dict())
    recorded = {w["rule_id"] for w in state.used_waivers}
    for r in rep.results:
        if r.waived and r.rule not in recorded:
            _record_used_waiver(state, r.rule, source="Board.waive", reason=r.message())
    if not rep.broken:
        return
    if state.compile_goal == "fabrication":
        raise OutOfEnvelopeError(refusal(rep))
    for r in rep.broken:
        logger.warning("Outside the supported range, so fabrication would refuse this board: %s", r.message())


def phase_envelope_design(state: CompileState) -> None:
    """L4-MEA-001 / L4-STD-006: size, voltage, current and mains, before any layout work."""
    from openhac.compiler.envelope import check_design

    state.envelope = check_design(state.board, _design(state))
    for note in state.envelope.not_checked:
        logger.info("Envelope: not checked: %s", note)
    _settle_envelope(state)


def phase_envelope_layout(state: CompileState) -> None:
    """L4-MEA-001: density, pitch, outline and chip size on the placed board, before routing."""
    if state.skip_layout or state.envelope is None or not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.envelope import check_layout

    check_layout(state.envelope, state.board, _design(state), state.pcb_path)
    _settle_envelope(state)


def phase_programmability(state: CompileState) -> None:
    """L4-INT-002: every processor can be given its first firmware."""
    from dataclasses import asdict

    from openhac.compiler.programmability import RULE, check_processors
    from openhac.compiler.rule_check import DRCViolationError

    results = check_processors(_design(state))
    state.programmability = [asdict(r) for r in results]
    _stamp_board(state.board, "_last_programmability", list(state.programmability))
    bad = [r.message() for r in results if r.state != "pass"]
    if not bad:
        return
    if state.compile_goal == "fabrication":
        if not state.board.has_waiver(RULE):
            err = DRCViolationError("\n".join(bad) + f"\nor accept it with board.waive({RULE!r}, reason).")
            err.retryable = False  # a wiring fault: laying the board out again cannot fix it
            raise err
        _record_used_waiver(state, RULE, source="Board.waive", reason="; ".join(bad))
    for msg in bad:
        logger.warning("%s", msg)


def phase_erc_drc(state: CompileState) -> None:
    logger.info("Executing Pre-Compilation Rule Verification...")
    from openhac.compiler.rule_check import run_drc, run_erc

    run_erc(state.board, cir=state.cir)
    run_drc(state.board)

    fab = state.compile_goal == "fabrication"
    # THM / EMI / HV / impedance / design report (audit remediation).
    try:
        from openhac.compiler.electrical_context import build_electrical_context
        from openhac.compiler.thermal import check_thermal
        from openhac.compiler.emi_rules import run_emi_checks
        from openhac.compiler.impedance import emit_impedance_netclasses
        from openhac.compiler.hv_checks import check_hv_declarations
        from openhac.compiler.context_gen import auto_decoupling_intents

        spice_audit = getattr(state.board, "_spice_signoff_audit", None)
        ctx = build_electrical_context(state.board, spice_audit=spice_audit)
        state.board._electrical_context = ctx  # type: ignore[attr-defined]
        auto_decoupling_intents(state.board)
        emit_impedance_netclasses(state.board)
        check_thermal(state.board, ctx, fabrication=fab)
        check_hv_declarations(state.board, fabrication=fab)
        emi = run_emi_checks(state.board, fabrication=fab)
        for msg in emi:
            if fab and msg.startswith(("SIG-012", "SIG-016")):
                from openhac.core.base import OpenHaCError

                # Only hard-fail SIG-012/016 under fab when explicitly required.
                qg = getattr(state.board, "quality_gates", None) or {}
                if qg.get("require_decoupling_distance") or msg.startswith("SIG-016"):
                    if not (
                        hasattr(state.board, "has_waiver")
                        and state.board.has_waiver(msg.split(":", 1)[0])
                    ):
                        if msg.startswith("SIG-016") and not qg.get("require_agnd_dgnd_tie", fab):
                            logger.warning("%s", msg)
                        else:
                            raise OpenHaCError(msg)
            else:
                logger.warning("%s", msg)
    except Exception as e:
        from openhac.core.base import OpenHaCError

        if isinstance(e, OpenHaCError) and fab:
            raise
        logger.warning("Extended physics/EMI checks: %s", e)


def phase_design_report(state: CompileState) -> None:
    """DOC-001: write EE design report beside other compile artifacts."""
    try:
        from openhac.compiler.design_report import generate_design_report

        out_dir = Path(state.output_dir) if state.output_dir is not None else Path(".")
        name = str(getattr(state.board, "name", None) or "board")
        path = out_dir / f"{name}.design-report.md"
        generate_design_report(
            state.board,
            output_path=path,
            electrical_context=getattr(state.board, "_electrical_context", None),
            spice_audit=getattr(state.board, "_spice_signoff_audit", None),
            thermal_results=getattr(state.board, "_thermal_results", None),
        )
        state.board._design_report_path = str(path)  # type: ignore[attr-defined]
    except Exception as e:
        logger.warning("DOC-001 design report skipped: %s", e)


def phase_pinout_coverage(state: CompileState) -> None:
    """Fail early when named-pin access will break due to missing pinout_json.

    In fabrication mode we treat missing explicit pinout as build-stopping: designs
    using named pins (e.g. `part['VIN']`) cannot be trusted when pin names are
    synthesized from footprint heuristics. Implicit/invented pins from
    ``Component.__getitem__`` also fail closed (FAB-001).
    """
    if state.compile_goal == "fabrication":
        try:
            from openhac.core.base import invented_pin_events, invented_pin_part_count

            n_inv = invented_pin_part_count()
            if n_inv:
                sample = invented_pin_events()[:8]
                detail = "; ".join(
                    f"{e.get('generic_name') or '?'}[{e.get('pin_name') or '?'}]" for e in sample
                )
                raise RuntimeError(
                    f"FAB-001: {n_inv} part(s) used invented/implicit pins under fabrication "
                    f"(examples: {detail}). Enrich pinout_json or wire only known pads."
                )
        except RuntimeError:
            raise
        except Exception as _exc:
            _note_suppressed(state, "phase_pinout_coverage: %s", _exc)

    # Allow opting out of the missing-pinout_json scan explicitly.
    gate = state.quality_gates.get("require_explicit_pinout_json", None)
    if gate is False:
        return
    if state.compile_goal != "fabrication" and gate is not True:
        return

    missing: list[str] = []
    try:
        for mod in state.board._get_all_modules():
            for comp in getattr(mod, "components", []) or []:
                try:
                    cd = getattr(comp, "_comp_data", {})  # if cached
                    pinout_json = (cd or {}).get("pinout_json")
                    symbol_data = (cd or {}).get("symbol_data")
                    explicit = getattr(comp, "_explicit_pins", None)
                except Exception:
                    pinout_json = None
                    symbol_data = None
                    explicit = None
                if explicit:
                    continue
                if pinout_json:
                    continue
                if symbol_data:
                    continue
                # Component stores DB row in ctor local; fall back to DB lookup.
                try:
                    row = comp.db.get_component(getattr(comp, "generic_name", ""))  # type: ignore[attr-defined]
                except Exception:
                    row = None
                if not row or not (row.get("pinout_json") or row.get("symbol_data")):
                    gn = getattr(comp, "generic_name", "?")
                    missing.append(str(gn))
    except Exception:
        # If inspection fails, do not block by accident.
        return

    if not missing:
        return
    msg = (
        "Pinout coverage gate failed: components missing explicit pinout_json in DB:\n"
        + "\n".join(f"  - {m}" for m in sorted(set(missing)))
        + "\n\nFix: run `python3 -m openhac.database.sync_jlc --skus-file PATH.json` to enrich pinouts "
        "for these parts, or seed them via `--seed-file`."
    )
    raise RuntimeError(msg)


def phase_interface_validation(state: CompileState) -> None:
    state.board._validate_interfaces()


def phase_netlist_bom(state: CompileState) -> None:
    from openhac.compiler.netlist_gen import generate_logic_and_bom

    generate_logic_and_bom(
        state.net_path,
        bom_path=state.bom_path,
        bom_profile=getattr(state.board, "bom_profile", None),
        cir=state.cir,
    )


def phase_catalog_overlay_info(state: CompileState) -> None:
    """Log active JSON catalog overlay sources (bundled always; user via env / CLI / Board.compile)."""
    try:
        from openhac.database import catalog_overlay as co

        co.log_active_overlay_sources()
    except Exception as _exc:
        _note_suppressed(state, "phase_catalog_overlay_info: %s", _exc)


def phase_footprint_pin_pad(state: CompileState) -> None:
    """PCB-002: optional strict pin↔footprint pad check before pcbnew (fail fast)."""
    if state.skip_layout:
        return
    from openhac.compiler.layout_gen import assert_footprint_pin_pad_or_raise

    assert_footprint_pin_pad_or_raise(state.board)


def _maybe_set_defer_copper_pours(state: CompileState) -> None:
    """ABC-002 / CODE-001: defer pours for autoroute; restore in run_compile_phases."""
    if state.skip_layout or not state.auto_route:
        return
    if (os.environ.get("OPENHAC_DEFER_COPPER_POURS") or "").strip():
        return
    if not state._owned_defer_pours:
        state._prev_defer_pours = os.environ.get("OPENHAC_DEFER_COPPER_POURS")
        os.environ["OPENHAC_DEFER_COPPER_POURS"] = "1"
        state._owned_defer_pours = True


def restore_owned_defer_pours(state: CompileState) -> None:
    """CODE-001: put OPENHAC_DEFER_COPPER_POURS back after compile."""
    if not getattr(state, "_owned_defer_pours", False):
        return
    prev = getattr(state, "_prev_defer_pours", None)
    if prev is None:
        os.environ.pop("OPENHAC_DEFER_COPPER_POURS", None)
    else:
        os.environ["OPENHAC_DEFER_COPPER_POURS"] = prev
    state._owned_defer_pours = False


def phase_layout(state: CompileState) -> None:
    if state.skip_layout:
        logger.warning(
            "OPENHAC_SKIP_LAYOUT is set: skipping PCB layout generation and autoroute "
            "(headless CI / logic-only builds; SW-006)."
        )
        return
    try:
        from openhac.compiler.placement_profile import apply_named_placement_profile

        apply_named_placement_profile()
    except Exception as _exc:
        _note_suppressed(state, "phase_layout: %s", _exc)
    _maybe_set_defer_copper_pours(state)
    if not bool(getattr(state.board, "_size_mm_unspecified", False)):
        logger.info(
            "Applying geometric layout constraints. Target: %sx%smm, %s layers",
            state.board.size_mm[0],
            state.board.size_mm[1],
            state.board.layers,
        )
    else:
        logger.info(
            "Applying geometric layout constraints. Target: <unspecified>, %s layers",
            state.board.layers,
        )

    # Auto-calculate module bounding boxes from component footprints
    for mod in state.board._get_all_modules():
        mod.recalculate_bbox_from_components()

    # pcbnew / SKiDL resolve ``Library:Footprint`` via fp-lib-table in the project directory.
    # Schematic phase used to write this *after* layout; without it, placement warns and pad
    # discovery can fail. Write the same table early next to the upcoming .kicad_pcb.
    try:
        from pathlib import Path

        from openhac.compiler.project_gen import footprint_library_names_from_board, write_fp_lib_table

        pcb_parent = str(Path(state.pcb_path).resolve().parent)
        fp_libs = footprint_library_names_from_board(state.board)
        if fp_libs:
            write_fp_lib_table(output_dir=pcb_parent, footprint_libs=fp_libs)
            logger.info(
                "Wrote fp-lib-table (%s footprint libraries) before PCB layout.",
                len(fp_libs),
            )
    except Exception as e:
        logger.warning("Early fp-lib-table write failed (continuing): %s", e)

    try:
        from openhac.compiler.fab_design_settings import apply_routability_env_defaults

        # Apply densify defaults *before* layout so packing/clearance affect Z3/autosize.
        apply_routability_env_defaults()
    except Exception as e:
        _note_suppressed(state, 'routability env defaults (pre-layout) skipped: %s', e)

    try:
        from openhac.compiler.pcb_placement import apply_pcbnew_pack_to_module_bboxes

        n_pack = apply_pcbnew_pack_to_module_bboxes(state.board)
        if n_pack:
            logger.info("Module bbox refinement (pcbnew footprint pack): %s module(s) enlarged.", n_pack)
    except Exception as e:
        _note_suppressed(state, 'pcbnew module bbox pack skipped: %s', e)

    # After pack sizes are known: merge IC↔LocalCaps into hierarchical Z3 rooms.
    try:
        from openhac.compiler.cluster_affinity import apply_cluster_affinity

        apply_cluster_affinity(state.board)
    except Exception as e:
        logger.warning("Cluster affinity skipped: %s", e)

    # If the user left board size unspecified, auto-size now that module bboxes are refined.
    try:
        from openhac.compiler.autosize_board import maybe_autosize_board

        maybe_autosize_board(state.board)
    except Exception as e:
        _note_suppressed(state, 'Auto board sizing skipped: %s', e)

    from openhac.compiler.layout_gen import generate_layout

    generate_layout_result = generate_layout(state.net_path, state.pcb_path, state.board)
    if generate_layout_result is not None:
        state.pcbnew_board = generate_layout_result

    # Persist IPC netclasses into .kicad_pro even when schematic export is skipped.
    try:
        from openhac.compiler.project_gen import (
            footprint_library_names_from_board,
            generate_project_file,
        )
        from openhac.core.board import _artifact_path

        pro_path = _artifact_path(state.project_name, ".kicad_pro", state.output_dir)
        state.pro_path = pro_path
        generate_project_file(
            pro_path,
            footprint_libs=footprint_library_names_from_board(state.board),
            board=state.board,
        )
        logger.info("Wrote .kicad_pro with IPC netclasses (layout phase): %s", pro_path)
    except Exception as e:
        _note_suppressed(state, 'Early .kicad_pro write skipped: %s', e)

    try:
        from openhac.compiler.pcb_placement import drain_omitted_footprint_refs

        omitted = drain_omitted_footprint_refs()
        state.omitted_footprint_refs = list(omitted)
        try:
            _stamp_board(state.board, "_last_omitted_footprint_refs", list(omitted))
        except Exception as _exc:
            _note_suppressed(state, "phase_layout: %s", _exc)
        pad_w = getattr(state.board, "_last_pad_pin_warnings", None)
        if isinstance(pad_w, list):
            state.pad_pin_warnings = list(pad_w)
    except Exception as e:
        _note_suppressed(state, 'omitted footprint drain skipped: %s', e)
    if state.compile_goal == "fabrication" and state.omitted_footprint_refs:
        from openhac.core.base import LayoutGenerationError

        raise LayoutGenerationError(
            "FAB-003: omitted footprints in fabrication mode:\n"
            + "\n".join(f"  - {r}" for r in state.omitted_footprint_refs)
        )


def _dsn_ipc_width_args(state: CompileState) -> tuple[dict | None, bool | None]:
    """IPC-2221 class/net widths to patch into Specctra DSN (autoroute or --no-route)."""
    req_w: dict = dict(getattr(state.board, "_last_ipc_netclass_widths_mm", None) or {})
    net_currents = dict(getattr(state.board, "_last_ipc_net_currents_a", None) or {})
    if net_currents:
        from openhac.core.physics import ipc2221_width_mm

        req_w["__net_widths_mm__"] = {n: ipc2221_width_mm(a) for n, a in net_currents.items()}
    gates = dict(getattr(state.board, "quality_gates", None) or {})
    require_dsn = gates.get("require_dsn_ipc_widths")
    if require_dsn is None and state.compile_goal == "fabrication" and net_currents:
        require_dsn = True
    return (req_w or None, bool(require_dsn) if require_dsn is not None else None)


def phase_autoroute(state: CompileState) -> None:
    """Route, keeping the compile-time board rules in the project file.

    pcbnew rewrites ``design_settings.rules`` with KiCad defaults every time it saves the board
    (SES import, deferred pours). Without a later project rewrite (``--no-schematic``) the
    delivered project then carried 0.2 mm min track / 0 clearance, failing deliberate
    fine-pitch tracks and loosening clearance."""
    if state.skip_layout:
        return
    pcb = Path(state.pcb_path)
    rules = _project_rules_snapshot(pcb) if pcb.is_file() else {}
    try:
        _phase_autoroute(state)
        if pcb.is_file():
            if state.auto_route:
                try:
                    from openhac.compiler.pcb_postprocess import clean_dead_ends

                    clean_dead_ends(pcb)
                except Exception as e:  # noqa: BLE001 - the DRC still reports the stub
                    logger.warning("Dead-end track cleanup skipped: %s", e)
            try:
                from openhac.compiler.pcb_postprocess import relieve_starved_thermals

                relieve_starved_thermals(pcb)
            except Exception as e:  # noqa: BLE001 - leaves the DRC error visible, never hides it
                logger.warning("Starved thermal relief fix skipped: %s", e)
            if state.auto_route:
                try:
                    from openhac.compiler.length_tune import tune_lengths

                    tune_lengths(str(pcb), state.board)
                except Exception as e:  # noqa: BLE001 - the skew rule still reports the mismatch
                    logger.warning("Length tuning skipped: %s", e)
    finally:
        if rules and pcb.is_file():
            _restore_project_rules(pcb, rules)


def _phase_autoroute(state: CompileState) -> None:
    if Path(state.pcb_path).is_file():
        try:
            import pcbnew
            from openhac.compiler.pcb_physics import apply_physics_net_classes
            from openhac.compiler.pcb_postprocess import apply_high_current_polygons

            board_obj = getattr(state, "pcbnew_board", None)
            if board_obj is None:
                board_obj = pcbnew.LoadBoard(str(state.pcb_path))
            if board_obj is None:
                raise RuntimeError(f"pcbnew failed to load board from {state.pcb_path}")

            try:
                apply_physics_net_classes(board_obj, state.board, pcbnew)
                from openhac.compiler.pcb_physics import apply_fab_via_floor

                apply_fab_via_floor(board_obj, state.board, pcbnew)
            except Exception as e:
                if state.compile_goal == "fabrication":
                    raise
                logger.warning("Failed to apply physics constraints: %s", e)
            # CODE-001: pcbnew.SaveBoard SIGSEGV is not catchable in-process.
            # Zone fill already runs in a child process; we reuse state.pcbnew_board
            # (PERF-008) and restore OPENHAC_DEFER_COPPER_POURS in run_compile_phases.

            from openhac.compiler.fab_design_settings import (
                apply_fab_design_settings,
                apply_routability_env_defaults,
                audit_footprint_min_drills,
                fill_copper_zones,
            )

            apply_routability_env_defaults()
            apply_fab_design_settings(board_obj, state.board, pcbnew)
            try:
                from openhac.compiler.pcb_postprocess import sync_duplicate_pad_nets

                sync_duplicate_pad_nets(board_obj, pcbnew)
            except Exception as e:
                _note_suppressed(state, 'ABC-005 duplicate pad sync skipped: %s', e)
            drill_viols = audit_footprint_min_drills(board_obj, state.board, pcbnew)
            if drill_viols:
                for msg in drill_viols[:12]:
                    logger.warning("%s", msg)
                if state.compile_goal == "fabrication" and os.environ.get(
                    "OPENHAC_FAB_STRICT_FP_DRILL", "1"
                ).strip().lower() not in ("0", "false", "no", "off"):
                    # Soft by default for stock RF modules; hard-fail when OPENHAC_FAB_STRICT_FP_DRILL=force
                    if os.environ.get("OPENHAC_FAB_STRICT_FP_DRILL", "").strip().lower() in (
                        "force",
                        "2",
                        "error",
                    ):
                        from openhac.compiler.rule_check import DRCViolationError

                        raise DRCViolationError(
                            "ABC-005 footprint min-drill audit failed:\n"
                            + "\n".join(f"  • {v}" for v in drill_viols[:24])
                        )

            defer_pours = (os.environ.get("OPENHAC_DEFER_COPPER_POURS") or "").strip().lower() in (
                "1",
                "true",
                "yes",
                "on",
            )
            if defer_pours:
                # Board-wide pours before FreeRouting leave plane nets unrouted and
                # thrash (ABC-002). Inject after tracks exist.
                logger.info("ABC-002: deferring high-current copper zones until after autoroute.")
                pcbnew.SaveBoard(str(state.pcb_path), board_obj)
                logger.info(
                    "Physics-Based Layout: Persisted NetClasses to %s (zones deferred).",
                    Path(state.pcb_path).name,
                )
            else:
                n_zones = apply_high_current_polygons(board_obj, state.board, pcbnew)
                if n_zones:
                    logger.info("Physics-Based Layout: Injected %d high-current copper zone(s).", n_zones)
                fill_copper_zones(board_obj, pcbnew)
                pcbnew.SaveBoard(str(state.pcb_path), board_obj)
                from openhac.compiler.fab_design_settings import fill_copper_zones_file

                fill_copper_zones_file(str(state.pcb_path))
                logger.info(
                    "Physics-Based Layout: Persisted NetClasses and Polygons to %s.",
                    Path(state.pcb_path).name,
                )
            try:
                from openhac.compiler.project_gen import (
                    footprint_library_names_from_board,
                    generate_project_file,
                )

                generate_project_file(
                    str(Path(state.pcb_path).with_suffix(".kicad_pro")),
                    footprint_libs=footprint_library_names_from_board(state.board),
                    board=state.board,
                )
            except Exception as pro_e:
                _note_suppressed(state, 'KiCad 9 net_settings rewrite after physics skipped: %s', pro_e)
            state.pcbnew_board = board_obj
        except Exception as e:
            logger.warning("Failed to apply physics constraints: %s", e)

    if not Path(state.pcb_path).is_file():
        logger.warning(
            "PCB autoroute skipped: PCB file was not generated at %s (layout phase failed or was mocked).",
            state.pcb_path,
        )
        return
    from openhac.compiler.autoroute_cli import (
        export_dsn_with_ipc_widths,
        run_freerouting,
    )
    from openhac.core.base import FreeRoutingNotFoundError, AutorouterFailedError

    req_w, require_dsn = _dsn_ipc_width_args(state)

    if not state.auto_route:
        # Placement-only: still write Specctra DSN with IPC widths for KiCad / FreeRouting later.
        try:
            blocked = list(getattr(state.board, "_no_autoroute_net_names", None) or [])
            dsn_path = export_dsn_with_ipc_widths(
                state.pcb_path,
                required_netclass_widths_mm=req_w,
                require_dsn_widths=require_dsn,
                no_autoroute_nets=blocked or None,
            )
            state.board._last_autoroute_path = "dsn_only"
            logger.info(
                "Skipping FreeRouting (--no-route); Specctra DSN written at %s",
                dsn_path,
            )
        except AutorouterFailedError as e:
            if state.compile_goal == "fabrication":
                raise
            logger.warning("Specctra DSN export failed (--no-route): %s", e)
            state.board._last_autoroute_path = "skipped"
        return

    logger.info("Running auto-router...")
    blocked = list(getattr(state.board, "_no_autoroute_net_names", None) or [])
    if blocked:
        logger.info(
            "PRO-002: FreeRouting will exclude locked net(s) %s (other nets still route).",
            blocked,
        )
    # Declared differential pairs first, coupled and locked (ADR 0001); FreeRouting routes
    # around them and joins any other pads on those nets. OPENHAC_PAIR_PREROUTE=0 turns it off.
    if (os.environ.get("OPENHAC_PAIR_PREROUTE") or "1").strip().lower() not in ("0", "false", "no", "off") and \
            getattr(state.board, "_diff_pairs", None):
        try:
            from openhac.compiler.pair_route import preroute_pairs

            state.board._pair_route_records = preroute_pairs(  # type: ignore[attr-defined]
                state.pcb_path, state.board)
        except Exception as e:  # noqa: BLE001 - FreeRouting still routes the pair
            logger.warning("Pair pre-routing skipped: %s", e)

    from openhac.compiler.autoroute_cli import freerouting_jars, resolve_router

    jars = freerouting_jars()
    attempt_no = [0]

    def route_once() -> str:
        # pcbroute when installed (OPENHAC_ROUTER=auto), else FreeRouting; FreeRouting attempts
        # cycle through the listed jars (ADR 0001); the best is kept.
        router = resolve_router()
        attempt_no[0] += 1
        jar = None
        if router == "freerouting":
            jar = jars[(attempt_no[0] - 1) % len(jars)] if jars else None
            if jar and len(jars) > 1:
                logger.info("Routing attempt %d with %s", attempt_no[0], Path(jar).name)
        return run_freerouting(
            state.pcb_path,
            required_netclass_widths_mm=req_w,
            require_dsn_widths=require_dsn,
            no_autoroute_nets=blocked or None,
            freerouting_jar_path=jar,
            router=router,
        )

    try:
        path_label = _route_best_of(state.pcb_path, route_once)
        state.board._last_autoroute_path = path_label or "freerouting"
    except FreeRoutingNotFoundError as e:
        if state.compile_goal == "fabrication":
            raise AutorouterFailedError(
                f"Fabrication mode routing gate failed: {str(e).strip()} "
                "(install/configure FreeRouting or switch compile_goal=handoff)."
            ) from e
        # Leave the board unrouted (KiCad shows the ratsnest). A former fallback drew
        # straight pad-to-pad tracks so the board "looked routed"; those tracks cross
        # other nets, i.e. they were shorts presented as routing.
        logger.warning(
            "%s Board left UNROUTED: route it in KiCad or set FREEROUTING_JAR and recompile.",
            str(e).strip(),
        )
        state.board._last_autoroute_path = "unrouted"

    # ABC-002: apply deferred copper pours after tracks exist, then safe-fill.
    if (os.environ.get("OPENHAC_DEFER_COPPER_POURS") or "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ) and Path(state.pcb_path).is_file():
        try:
            import pcbnew
            from openhac.compiler.pcb_postprocess import apply_copper_pour_intents
            from openhac.compiler.fab_design_settings import fill_copper_zones_file

            board_obj = pcbnew.LoadBoard(str(state.pcb_path))
            n = apply_copper_pour_intents(board_obj, state.board, pcbnew, layers="outer")
            from openhac.compiler.pcb_postprocess import apply_high_current_polygons

            n_hi = apply_high_current_polygons(board_obj, state.board, pcbnew)
            pcbnew.SaveBoard(str(state.pcb_path), board_obj)
            fill_copper_zones_file(str(state.pcb_path))
            logger.info(
                "ABC-002: applied %s deferred copper pour(s) and %s high-current zone(s) after autoroute.",
                n,
                n_hi,
            )
        except Exception as e:
            logger.warning("ABC-002 deferred copper pours failed: %s", e)


def route_attempts() -> int:
    raw = (os.environ.get("OPENHAC_ROUTE_ATTEMPTS") or "").strip()
    try:
        return max(1, min(20, int(raw))) if raw else 3
    except ValueError:
        return 3


# KiCad DRC error types a routing attempt can cause. Others (e.g. drill_out_of_range before
# the fab rules are applied, silk) are identical across attempts and must not force retries.
_ROUTING_DRC_TYPES = frozenset({
    "clearance", "shorting_items", "tracks_crossing", "hole_clearance", "copper_edge_clearance",
    "hole_to_hole", "track_width", "via_diameter", "annular_width", "track_dangling",
    "via_dangling", "solder_mask_bridge", "diff_pair_gap_out_of_range",
})


def _route_score(pcb_path) -> tuple | None:
    """(unconnected, routing DRC errors, vias) from KiCad's DRC; lower is better. None if unavailable."""
    from openhac.compiler.board_metrics import pcb_drc_metrics, pcb_file_metrics

    try:
        # pcbnew's save after the SES import can write Default-only net settings; DRC would then
        # judge fine-pitch (narrower) tracks against the wrong class and every attempt would
        # look broken. Score against the compile-time classes.
        from openhac.compiler.project_gen import restore_kicad_pro_net_settings

        restore_kicad_pro_net_settings(pcb_path)
    except Exception as e:  # noqa: BLE001
        logger.debug("net settings restore before route scoring skipped: %s", e)
    try:
        # Planes connect only once zones are refilled after the SES import; unfilled, every
        # plane connection on a 4-layer board scored as unconnected (82 vs 39 on the RP2040).
        from openhac.compiler.fab_design_settings import fill_copper_zones_file

        fill_copper_zones_file(str(pcb_path))
    except Exception as e:  # noqa: BLE001
        logger.debug("zone refill before route scoring skipped: %s", e)
    drc = pcb_drc_metrics(pcb_path)
    if not drc.get("drc_ran"):
        return None
    types = drc.get("drc_error_types") or {}
    routing_errors = sum(n for t, n in types.items() if t in _ROUTING_DRC_TYPES)
    if types:
        logger.info("Routing attempt DRC errors by type: %s", types)
    return (int(drc.get("unconnected", 0)), routing_errors, int(pcb_file_metrics(pcb_path).get("vias", 0)))


def _project_rules_snapshot(pcb: Path) -> dict:
    """The compile-time board rules and custom DRC file, taken before routing."""
    snap: dict = {}
    pro, dru = pcb.with_suffix(".kicad_pro"), pcb.with_suffix(".kicad_dru")
    try:
        data = json.loads(pro.read_text(encoding="utf-8"))
        snap["rules"] = ((data.get("board") or {}).get("design_settings") or {}).get("rules")
    except Exception as e:  # noqa: BLE001
        logger.debug("project rules snapshot skipped: %s", e)
    if dru.is_file():
        snap["dru"] = dru.read_text(encoding="utf-8")
    return snap


def _restore_project_rules(pcb: Path, snap: dict) -> None:
    """pcbnew's save after the SES import rewrites ``design_settings.rules`` with KiCad
    defaults (edge clearance 0.5, hole 0.3, track 0.2 mm); attempts were then scored against
    rules the delivered project does not use. Put the compile-time rules back."""
    pro, dru = pcb.with_suffix(".kicad_pro"), pcb.with_suffix(".kicad_dru")
    if snap.get("rules") and pro.is_file():
        try:
            data = json.loads(pro.read_text(encoding="utf-8"))
            data.setdefault("board", {}).setdefault("design_settings", {})["rules"] = snap["rules"]
            pro.write_text(json.dumps(data, indent=2), encoding="utf-8")
        except Exception as e:  # noqa: BLE001
            logger.debug("project rules restore skipped: %s", e)
    if "dru" in snap:
        dru.write_text(snap["dru"], encoding="utf-8")


def _route_best_of(pcb_path, route_once) -> str:
    """Route, and while the result is incomplete or has DRC errors, re-route from the placed board.

    FreeRouting 2.x shuffles its net order with an unseeded ``java.util.Random``, so the same
    DSN routes differently on each run (observed: 0 vs 2 unconnected on an unchanged board).
    Re-running is therefore a real second chance; the best attempt is kept.
    """
    import shutil

    pcb = Path(pcb_path)
    placed = pcb.with_name(pcb.name + ".placed")
    shutil.copy2(pcb, placed)
    rules = _project_rules_snapshot(pcb)
    best: tuple | None = None
    best_attempt = 0
    best_copy = pcb.with_name(pcb.name + ".best")
    label = ""
    try:
        for attempt in range(1, route_attempts() + 1):
            if attempt > 1:
                shutil.copy2(placed, pcb)
            label = str(route_once() or "")
            _restore_project_rules(pcb, rules)
            score = _route_score(pcb)
            if score is None:  # no kicad-cli: cannot compare, keep the first result
                return label
            logger.info("Routing attempt %d: unconnected=%d routing_drc_errors=%d vias=%d", attempt, *score)
            if best is None or score < best:
                best = score
                best_attempt = attempt
                shutil.copy2(pcb, best_copy)
            if best[:2] == (0, 0):
                break
            if label == "pcbroute":  # same DSN, same session at any thread count: no second chance
                break
        if best_copy.is_file():
            shutil.copy2(best_copy, pcb)
            logger.info("Routing: kept attempt %d (unconnected=%d routing_drc_errors=%d vias=%d)",
                        best_attempt, *best)  # type: ignore[misc]
        return label
    finally:
        for f in (placed, best_copy):
            f.unlink(missing_ok=True)


def phase_routing_metrics(state: CompileState) -> None:
    """Collect routing metrics and enforce minimal quality thresholds."""
    if state.skip_layout:
        return
    if not Path(state.pcb_path).is_file():
        return
    from openhac.compiler.pcb_metrics import compute_pcb_metrics
    from openhac.compiler.routing_policy import effective_routing_quality_thresholds
    from openhac.core.base import AutorouterFailedError

    metrics = compute_pcb_metrics(state.pcb_path)
    state.pcb_metrics = dict(metrics or {})
    try:
        _stamp_board(state.board, "_last_pcb_metrics", dict(state.pcb_metrics))
    except Exception as _exc:
        _note_suppressed(state, "phase_routing_metrics: %s", _exc)

    if not state.auto_route:
        return
    if state.compile_goal != "fabrication":
        return

    thr = effective_routing_quality_thresholds(state.board)
    tc = int(state.pcb_metrics.get("track_count", 0) or 0)
    vc = int(state.pcb_metrics.get("via_count", 0) or 0)
    if state.pcb_metrics.get("unrouted_net_count_unknown"):
        raise AutorouterFailedError(
            "ABC-006/FAB-021: unrouted_net_count unavailable "
            f"({state.pcb_metrics.get('unrouted_net_count_error')}); refusing silent pass."
        )
    if tc < int(thr["min_track_count"]):
        raise AutorouterFailedError(
            f"Fabrication mode routing gate: track_count={tc} below min_track_count={thr['min_track_count']}."
        )
    if vc > int(thr["max_via_count"]):
        raise AutorouterFailedError(
            f"Fabrication mode routing gate: via_count={vc} exceeds max_via_count={thr['max_via_count']}."
        )
    # FAB-021 / FAB-062: unrouted connectivity fails fabrication unless allow + named waiver.
    from openhac.core.base import OpenHaCError

    allow_unrouted = bool(state.quality_gates.get("allow_unrouted_nets", False))
    ur = int(state.pcb_metrics.get("unrouted_net_count", 0) or 0)
    if ur <= 0:
        return
    qg_waivers = dict(state.quality_gates.get("waivers") or {})
    qg_fab021 = qg_waivers.get("FAB-021")
    board_waived = bool(hasattr(state.board, "has_waiver") and state.board.has_waiver("FAB-021"))
    has_named_waiver = board_waived or bool(qg_fab021)
    if allow_unrouted and has_named_waiver:
        reason = ""
        source = ""
        if board_waived:
            source = "Board.waive(FAB-021)"
            for w in getattr(state.board, "_waivers", None) or []:
                if str((w or {}).get("rule_id") or "") == "FAB-021":
                    reason = str((w or {}).get("reason") or "")
                    break
        else:
            source = "quality_gates.waivers.FAB-021"
            reason = str(qg_fab021) if not isinstance(qg_fab021, bool) else ""
        logger.warning(
            "FAB-021: allowing unrouted_net_count=%s via waiver %s%s",
            ur,
            source,
            f" ({reason})" if reason else "",
        )
        _record_used_waiver(state, "FAB-021", source=source, reason=reason)
        return
    if allow_unrouted and not has_named_waiver:
        raise OpenHaCError(
            f"FAB-021: allow_unrouted_nets=True but no named waiver (unrouted_net_count={ur}). "
            "Call Board.waive('FAB-021', reason='...') or set "
            "Board.quality_gates['waivers']['FAB-021'] = '<reason>'."
        )
    raise AutorouterFailedError(
        f"FAB-021: fabrication mode routing gate: unrouted_net_count={ur} "
        "(set Board.quality_gates['allow_unrouted_nets']=True and Board.waive('FAB-021', reason=...) "
        "for intentional open nets)."
    )


def phase_schematic(state: CompileState) -> None:
    if not state.export_schematic:
        return
    from openhac.compiler.project_gen import generate_project_file
    from openhac.compiler.schematic_gen import generate_schematic, write_generated_symbol_library
    from openhac.core.board import _artifact_path

    state.sch_path = _artifact_path(state.project_name, ".kicad_sch", state.output_dir)
    state.pro_path = _artifact_path(state.project_name, ".kicad_pro", state.output_dir)
    pinpos_report = _artifact_path(state.project_name, ".openhac-sch-pinpos-report.json", state.output_dir)

    # Generate project-local symbol library for board parts so KiCad renders them.
    gen_sym_path = _artifact_path(state.project_name, ".openhac-generated.kicad_sym", state.output_dir)
    sym_path = None
    embed_syms: str | None = None
    # Use board-derived parts, not SKiDL default_circuit.
    parts: list[object] = []
    try:
        seen: set[int] = set()
        # Use recursive traversal to find ALL parts, including nested modules
        try:
            all_mods = state.board._get_all_modules()
        except Exception:
            all_mods = getattr(state.board, "modules", []) or []
            
        for mod in all_mods:
            for child in getattr(mod, "components", []) or []:
                p = getattr(child, "part", None)
                if p is None and not isinstance(child, type(None)):
                    from openhac.core.base import Component as _Comp

                    if not isinstance(child, _Comp) and hasattr(child, "pins"):
                        p = child
                if p is None:
                    continue
                pid = id(p)
                if pid in seen:
                    continue
                seen.add(pid)
                parts.append(p)
        sym_path, embed_syms = write_generated_symbol_library(
            gen_sym_path, parts, nickname="OpenHaC",
            signoff=bool(state.schematic_signoff),
        )
    except Exception:
        logger.exception("OpenHaC generated symbol library failed; schematic may show missing symbols (?)")
        sym_path, embed_syms = None, None

    def _needs_synth_symbols() -> bool:
        # Nothing to write when every part has a KiCad library symbol: not a failure.
        from openhac.schematic.resolve import resolve_part_symbol

        try:
            return any(
                resolve_part_symbol(p, signoff=bool(state.schematic_signoff)).source == "synth" for p in parts
            )
        except Exception:
            return True

    if sym_path is None and parts and _needs_synth_symbols():
        logger.warning(
            "No project-local .kicad_sym was produced; schematic symbols may show as '?' in KiCad. "
            "Check component pin data and prior errors."
        )

    hierarchical_mode = bool(getattr(state.board, "hierarchical_schematic", False))
    sch_ir = generate_schematic(
        state.sch_path,
        state.board,
        pinpos_report_path=pinpos_report,
        generated_symbol_lib_path=sym_path,
        embedded_lib_symbols=embed_syms,
        signoff=bool(state.schematic_signoff),
        project_name=state.project_name,
        hierarchical=hierarchical_mode or None,
        # The emitter walks the live graph (verified by SSO-001 parity). Its circuit_ir
        # sheet-merge branch has never been exercised (state.cir did not exist before), so
        # it is not switched on implicitly here.
        circuit_ir=None,
    )

    if state.schematic_signoff:
        from openhac.schematic.collect import collect_parts_and_nets
        from openhac.schematic.parity import assert_graph_schematic_parity

        _parts, nets = collect_parts_and_nets(state.board)
        assert_graph_schematic_parity(nets, sch_ir, include_power=True)

    from openhac.compiler.project_gen import footprint_library_names_from_board

    generate_project_file(
        state.pro_path,
        # Only the generated OpenHaC nick — system symbols are cached in lib_symbols.
        # Listing Device/MCU/… here makes KiCad prefer the stock copy over a flattened
        # embed and yields lib_symbol_mismatch + pin/NC misses.
        sym_lib_path=sym_path or getattr(sch_ir, "generated_sym_path", None),
        sym_lib_nick="OpenHaC",
        footprint_libs=footprint_library_names_from_board(state.board),
        board=state.board,
        schematic_ir=sch_ir,
    )

    if not state.kicad_sch_erc:
        return
    from openhac.compiler.kicad_erc_report import summarize_kicad_erc_report
    from openhac.compiler.kicad_sch_erc import run_kicad_schematic_erc
    from openhac.core.exceptions import KiCadSchErcError

    fmt = (state.kicad_sch_erc_format or "report").strip().lower()
    signoff = bool(state.schematic_signoff)
    if signoff:
        fmt = "json"
    if fmt == "json":
        state.erc_report_name = f"{state.project_name}.kicad_sch.erc.json"
        erc_suffix = ".kicad_sch.erc.json"
    else:
        state.erc_report_name = f"{state.project_name}.kicad_sch.erc.txt"
        erc_suffix = ".kicad_sch.erc.txt"
    erc_report_path = _artifact_path(state.project_name, erc_suffix, state.output_dir)
    run_kicad_schematic_erc(
        state.sch_path,
        output_report=erc_report_path,
        report_format="json" if fmt == "json" else "report",
        strict=not signoff,
    )
    if signoff:
        summary = summarize_kicad_erc_report(erc_report_path)
        err_n = int(summary.get("error_count") or 0)
        if err_n:
            raise KiCadSchErcError(
                f"KiCad schematic ERC reported {err_n} error(s). See {erc_report_path}"
            )


def phase_manifest(state: CompileState) -> None:
    from openhac.compiler.compile_manifest import write_compile_manifest
    from openhac.compiler.post_report import write_compile_post_report

    try:
        from openhac.compiler.advanced_board_policy import (
            write_fanout_constraints_json,
            write_hs_netclass_handoff,
            write_rf_emc_checklist,
        )

        out_dir = Path(state.output_dir or ".")
        write_fanout_constraints_json(state.board, out_dir, state.project_name)
        write_hs_netclass_handoff(state.board, out_dir, state.project_name)
        write_rf_emc_checklist(state.board, out_dir, state.project_name)
    except Exception as e:
        _note_suppressed(state, 'ABC handoff artifacts skipped: %s', e)

    sidecar = bool(getattr(state.board, "write_manifest_sha256_sidecar", False))
    if os.environ.get("OPENHAC_MANIFEST_SHA256_SIDECAR", "").lower() in ("1", "true", "yes"):
        sidecar = True

    # Compile post-report: best-effort diagnostics summary for review/follow-up.
    try:
        write_compile_post_report(state)
    except Exception as e:
        _note_suppressed(state, 'Post-report generation failed (continuing): %s', e)

    try:
        _stamp_board(state.board, "_last_enrich_metrics", dict(state.enrich_metrics or {}))
        _stamp_board(state.board, "_last_enrich_failures", list(state.enrich_failures or []))
        _stamp_board(state.board, "_last_omitted_footprint_refs", list(state.omitted_footprint_refs or []))
        _stamp_board(state.board, "_last_pcb_parity", dict(state.pcb_parity or {}))
        _stamp_board(state.board, "_last_suppressed_errors", list(state.suppressed_errors))
        _stamp_board(state.board, "_last_pad_pin_warnings", list(state.pad_pin_warnings or []))
        _stamp_board(state.board, "_last_network_allowed", state.network_allowed_at_compile)
        _stamp_board(state.board, "_last_kicad_pcb_drc_report", state.kicad_pcb_drc_report)
        _stamp_board(state.board, "_last_phase_ms", dict(state.phase_ms or {}))
        _stamp_board(state.board, "_lean_manifest", bool(state.lean_manifest))
        _stamp_board(state.board, "_compile_profile", str(getattr(state, "compile_profile", "") or ""))
    except Exception as _exc:
        _note_suppressed(state, "phase_manifest: %s", _exc)

    write_compile_manifest(
        state.project_name,
        state.board,
        generate_bom=state.generate_bom,
        export_schematic=state.export_schematic,
        extra_outputs=[state.erc_report_name] if state.erc_report_name else None,
        source_script_path=state.source_script_path,
        output_dir=state.output_dir,
        write_sha256_sidecar=sidecar,
        auto_route=state.auto_route,
        skip_layout=state.skip_layout,
        release_zip_path=state.release_zip_path,
    )


def phase_release_zip(state: CompileState) -> None:
    if not state.release_zip_path:
        return
    omitted = list(state.omitted_footprint_refs or []) or list(
        getattr(state.board, "_last_omitted_footprint_refs", None) or []
    )
    if omitted and state.compile_goal == "fabrication":
        raise RuntimeError(
            "FAB-003: refusing --zip-release in fabrication mode with omitted footprints:\n"
            + "\n".join(f"  - {r}" for r in omitted)
        )
    from openhac.compiler.compile_manifest import patch_manifest_release_zip_sha256
    from openhac.compiler.release_bundle import zip_project_outputs

    base = Path(state.output_dir).resolve() if state.output_dir is not None else Path.cwd().resolve()
    out = zip_project_outputs(base, state.project_name, Path(state.release_zip_path))
    # Deterministic mode: avoid patching the manifest and rebuilding the zip.
    # The normal two-pass flow intentionally creates a self-reference mismatch (see mfg005_release_zip_sha256_note).
    if os.environ.get("OPENHAC_DETERMINISTIC", "").strip().lower() in ("1", "true", "yes", "on"):
        return
    sidecar = bool(getattr(state.board, "write_manifest_sha256_sidecar", False))
    if os.environ.get("OPENHAC_MANIFEST_SHA256_SIDECAR", "").lower() in ("1", "true", "yes"):
        sidecar = True
    patch_manifest_release_zip_sha256(
        base,
        state.project_name,
        out,
        write_sha256_sidecar=sidecar,
    )
    zip_project_outputs(base, state.project_name, Path(state.release_zip_path))


DEFAULT_COMPILE_PHASES: tuple[Callable[[CompileState], None], ...] = (
    phase_audit_database,
    phase_warn_multilayer_stackup,
    phase_enrich_parts,
    phase_catalog_lock,
    phase_propagate_currents,
    phase_groom_metadata,
    phase_fixup_power_flags,  # Must run after phase_groom_metadata so net types are set (CODE-005)
    phase_placement_intent,
    phase_source_parts,
    phase_elaborate,
    phase_envelope_design,
    phase_erc_drc,
    phase_programmability,
    phase_design_report,
    phase_pinout_coverage,
    phase_interface_validation,
    phase_netlist_bom,
    phase_catalog_overlay_info,
    phase_footprint_pin_pad,
    phase_layout,
    phase_pose_delta,
    phase_envelope_layout,
    phase_post_layout_checks,
    phase_autoroute,
    phase_routing_metrics,
    phase_kicad_pcb_drc,
    phase_independent_rules,
    phase_verify_constraints,
    phase_pcb_parity,
    phase_schematic,
    phase_eco,
    phase_board_check,
    phase_manifest,
    phase_release_zip,
    phase_completeness_gate,
)

# Stable ordered names for manifest / audit (STR-002 / SW-006).
COMPILE_PIPELINE_PHASE_NAMES: tuple[str, ...] = tuple(fn.__name__ for fn in DEFAULT_COMPILE_PHASES)

#: Phases that read the design only (no layout) and that the delivered-board gates depend on.
DESIGN_STATE_PHASES: tuple[Callable[[CompileState], None], ...] = (
    phase_propagate_currents,
    phase_groom_metadata,
    phase_fixup_power_flags,
    phase_elaborate,
)

#: Gates that judge the delivered ``.kicad_pcb`` against the design, in compile order. Under
#: fabrication each raises on a board that must not be made. The seeded-defect runner
#: (``openhac.compiler.fault_inject``) runs exactly these on mutated boards.
DELIVERED_BOARD_GATES: tuple[Callable[[CompileState], None], ...] = (
    phase_routing_metrics,
    phase_kicad_pcb_drc,
    phase_independent_rules,
    phase_verify_constraints,
    phase_pcb_parity,
    phase_board_check,
)


PREVIEW_COMPILE_PHASES: tuple[Callable[[CompileState], None], ...] = (
    phase_groom_metadata,
    phase_fixup_power_flags,
    phase_placement_intent,
    phase_schematic,
    phase_eco,
    phase_manifest,
)

# LIVE-007: schematic + place-only layout; no enrich, ERC, autoroute, or DRC stamp.
PREVIEW_PCB_COMPILE_PHASES: tuple[Callable[[CompileState], None], ...] = (
    phase_groom_metadata,
    phase_fixup_power_flags,
    phase_placement_intent,
    phase_netlist_bom,
    phase_layout,
    phase_pose_delta,
    phase_schematic,
    phase_eco,
    phase_manifest,
)


def phases_for_profile(profile: str) -> tuple[Callable[[CompileState], None], ...]:
    """PERF-006: preview skips enrich/layout/route/ERC; logic uses skip-layout default phases.

    LIVE-007 ``preview_pcb``: schematic + layout, skip autoroute and ERC.
    """
    p = (profile or "").strip().lower()
    if p == "preview":
        return PREVIEW_COMPILE_PHASES
    if p in ("preview_pcb", "preview-pcb"):
        return PREVIEW_PCB_COMPILE_PHASES
    return DEFAULT_COMPILE_PHASES


def run_compile_phases(state: CompileState, phases: tuple[Callable[[CompileState], None], ...]) -> None:
    try:
        for fn in phases:
            t0 = time.perf_counter()
            try:
                fn(state)
            finally:
                state.phase_ms[fn.__name__] = int((time.perf_counter() - t0) * 1000)
    finally:
        restore_owned_defer_pours(state)


def run_compile_loop(
    state: CompileState,
    *,
    generate_phases: tuple[Callable[[CompileState], None], ...] = DEFAULT_COMPILE_PHASES,
    max_attempts: int = 1,
) -> None:
    """Explicit generate→gate→repair scaffold.

    Phase-0 behavior is intentionally conservative: run the existing phase list once.
    Later todos will split phases into generate vs gate and add repair/backtracking.
    """
    if max_attempts < 1:
        max_attempts = 1
    last_err: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            run_compile_phases(state, generate_phases)
            return
        except Exception as e:
            last_err = e
            # Repair hook (Phase-0/2 foundation): apply small, safe mutations and retry.
            if attempt >= max_attempts or not getattr(e, "retryable", True):
                raise
            try:
                _repair_after_failure(state, e)
            except Exception as repair_e:
                logger.warning("Repair hook failed (continuing): %s", repair_e)
            try:
                _reset_layout_transients_for_retry(state)
            except Exception as reset_e:
                logger.warning("Layout-state reset before retry failed: %s", reset_e)
            logger.warning("Compile attempt %s/%s failed; retrying after repair hook: %s", attempt, max_attempts, e)
            continue
    if last_err is not None:
        raise last_err


def _reset_layout_transients_for_retry(state: CompileState) -> None:
    """Drop compiler placement so pre-layout DRC cannot see leftover coords.

    Fabrication runs ``max_attempts=2``. Attempt 1 layout (and the repair hook)
    assign ``placed_x`` / lock ``size_mm``. Attempt 2 starts at ERC/DRC, which
    then aborts on those transients before FreeRouting can export a Specctra DSN
    with IPC netclass widths.
    """
    board = state.board
    try:
        mods = board._get_all_modules() if hasattr(board, "_get_all_modules") else list(getattr(board, "modules", []) or [])
    except Exception:
        mods = list(getattr(board, "modules", []) or [])
    n = 0
    for mod in mods:
        if getattr(mod, "placed_x", None) is not None or getattr(mod, "placed_y", None) is not None:
            n += 1
        mod.placed_x = None
        mod.placed_y = None
        # Drop hierarchical merge state so cluster_affinity can rebuild cleanly.
        # Keep ``_cluster_parent`` from ``Module.cluster_with`` (design intent).
        if hasattr(mod, "_z3_skip"):
            mod._z3_skip = False
        if hasattr(mod, "_placement_anchor"):
            mod._placement_anchor = None
        if hasattr(mod, "_placement_offset_mm"):
            mod._placement_offset_mm = (0.0, 0.0)
        core = getattr(mod, "_cluster_core_wh", None)
        if core is not None:
            try:
                mod.width = float(core[0])
                mod.height = float(core[1])
            except Exception as _exc:
                _note_suppressed(state, "_reset_layout_transients_for_retry: %s", _exc)
    if getattr(state, "started_with_autosize", False):
        board._size_mm_unspecified = True
        board.size_mm = (1.0, 1.0)
    if n:
        logger.info("Retry: cleared placement on %s module(s); autosize=%s", n, bool(getattr(state, "started_with_autosize", False)))


RETRY_HEADROOM = 1.12  # a quarter more area


def _parts_overlap(msg: str) -> bool:
    return "PCB fit: footprints " in msg and " overlap" in msg


def _repair_after_failure(state: CompileState, err: Exception) -> None:
    """Best-effort repair actions before retrying the compile loop."""
    from openhac.core.base import AutorouterFailedError

    if isinstance(err, AutorouterFailedError) and getattr(state, "started_with_autosize", False):
        # The same board would route the same way. Its size is the compiler's to choose: allow more.
        state.board._outline_headroom = RETRY_HEADROOM * float(getattr(state.board, "_outline_headroom", 1.0) or 1.0)
        logger.info("Routing did not finish; laying the board out again with %.0f%% more length and width",
                    (state.board._outline_headroom - 1) * 100)

    # Optional: auto-expand board outline on fit violations (useful for early iterations).
    try:
        from openhac.compiler.rule_check import DRCViolationError

        msg = str(err)
        gates = dict(getattr(state.board, "quality_gates", None) or {})
        expand = float(gates.get("auto_expand_board_mm", 0.0) or 0.0)
        if expand <= 0:
            # Leftover nets / unconnected DRC are not a too-small-outline bug.
            # Footprint legalize grows Edge.Cuts when courtyards need room.
            pass
        if isinstance(err, DRCViolationError) and "outside Edge.Cuts" in msg:
            expand = max(expand, float(gates.get("auto_expand_board_mm", 5.0) or 5.0))
        if isinstance(err, DRCViolationError) and (
            _parts_overlap(msg) or "overlaps keepout" in msg.lower()
        ):
            # ABC-007: nudge FP gap; prefer re-autosize over locking a too-small outline.
            # Keep pack inflate stable — growing it while freezing size_mm is counterproductive.
            try:
                gap = float(os.environ.get("OPENHAC_PLACEMENT_FP_GAP_MM", "4") or 4)
                os.environ["OPENHAC_PLACEMENT_FP_GAP_MM"] = str(gap + 1.0)
                clr = float(os.environ.get("OPENHAC_MODULE_CLEARANCE_MM", "5") or 5)
                os.environ["OPENHAC_MODULE_CLEARANCE_MM"] = str(clr + 1.0)
                # Keep pack inflate stable — growing it while freezing size_mm is counterproductive.
                # Do NOT setdefault PACK_INFLATE=2.2 (that permanently sparsifies subsequent boards).
            except Exception as _exc:
                _note_suppressed(state, "_repair_after_failure: %s", _exc)
            try:
                # Re-enable autosize so the next attempt can grow the outline.
                _stamp_board(state.board, "_size_mm_unspecified", True)
                state.board.size_mm = (1.0, 1.0)
                expand = 0.0
            except Exception:
                expand = max(expand, float(os.environ.get("OPENHAC_REPAIR_EXPAND_BOARD_MM", "15") or 15))

        # Cap cumulative repair expansion so boards don't ratchet forever.
        try:
            max_expand_total = float(os.environ.get("OPENHAC_REPAIR_EXPAND_BOARD_MAX_MM", "40") or 40)
        except Exception:
            max_expand_total = 40.0
        already = float(getattr(state.board, "_repair_expand_mm_total", 0.0) or 0.0)
        if expand > 0 and already + expand > max_expand_total:
            expand = max(0.0, max_expand_total - already)
            if expand <= 0:
                logger.warning(
                    "ABC-007 repair: expand capped (already +%.1f mm of max %.1f); skipping further growth.",
                    already,
                    max_expand_total,
                )

        if expand > 0 and (
            "outside Edge.Cuts" in msg
            or _parts_overlap(msg)
            or "overlaps keepout" in msg.lower()
        ):
            w, h = getattr(state.board, "size_mm", (0.0, 0.0))
            state.board.size_mm = (float(w) + expand, float(h) + expand)
            try:
                _stamp_board(state.board, "_size_mm_unspecified", False)
                _stamp_board(state.board, "_repair_expand_mm_total", already + expand)
            except Exception as _exc:
                _note_suppressed(state, "_repair_after_failure: %s", _exc)
            # Nudge placement gaps for retry
            import os as _os

            try:
                gap = float(_os.environ.get("OPENHAC_PLACEMENT_FP_GAP_MM", "2") or 2)
                _os.environ["OPENHAC_PLACEMENT_FP_GAP_MM"] = str(gap + 0.5)
            except Exception as _exc:
                _note_suppressed(state, "_repair_after_failure: %s", _exc)
            logger.warning(
                "ABC-007 repair: expanded board size to %sx%smm (expand=%s, cumulative=%.1f).",
                *state.board.size_mm,
                expand,
                getattr(state.board, "_repair_expand_mm_total", expand),
            )
    except Exception as _exc:
        _note_suppressed(state, "_repair_after_failure: %s", _exc)
