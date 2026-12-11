from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from openhac.core.net import Net, Bus  # noqa: F401 — public re-export
from .base import Module, UnconnectedInterfaceError

logger = logging.getLogger("openhac.board")


def _artifact_path(project_name: str, suffix: str, output_dir: str | os.PathLike[str] | None) -> str:
    stem = f"{project_name}{suffix}"
    if output_dir is None:
        return stem
    p = Path(output_dir)
    p.mkdir(parents=True, exist_ok=True)
    return str(p / stem)


def _normalize_compile_goal(v: str | None) -> str:
    from openhac.core.policy import normalize_compile_goal

    return normalize_compile_goal(v)


class Board:
    def __init__(
        self,
        size_mm: tuple[float, float] | None,
        layers: int = 2,
        *,
        board_class: str | None = None,
        quality_gates: dict | None = None,
        strict: bool = True,  # Default to strict mode - require real components only
        strict_kicad: bool = True,  # Require real KiCad symbols
        fab_profile: str | None = None,
        require_passive_voltage_ratings: bool = False,
        require_passive_power_ratings: bool = False,
        strict_jit_lookups: bool = False,
        strict_passive_catalog_fields: bool = False,
        min_test_points: int | None = None,
        release_tag: str | None = None,
        build_profile: str | None = None,
        compile_goal: str | None = None,
        bom_profile: str | None = None,
        strict_footprint_pin_pad_match: bool = False,
        max_jlc_extended_parts: int | None = None,
        warn_jlc_extended_parts: bool = False,
        write_manifest_sha256_sidecar: bool = False,
        declared_supply_voltages_v: dict[str, float] | None = None,
        require_cap_voltage_derating_ratio: float | None = None,
        ambient_operating_temp_c: float | None = None,
        cap_voltage_rating_reference_temp_c: float = 85.0,
        cap_voltage_temp_derating_percent_per_c: float | None = None,
        require_inductor_voltage_ratings: bool = False,
        require_test_point_on_nets: tuple[str, ...] | list[str] | None = None,
        test_point_min_count_by_net: dict[str, int] | None = None,
        strict_passive_attributes_json: bool = False,
        require_resistor_voltage_ratings: bool = False,
        max_jlc_basic_parts: int | None = None,
        jlc_class_line_limits: dict[str, int] | None = None,
        power_net_prefixes: tuple[str, ...] | list[str] | None = None,
        variant: str | None = None,
        hierarchical_schematic: bool = False,
        target_kicad: int | str | None = None,
    ):
        # Strict mode enforces real components only - no synthetic parts allowed
        if strict:
            strict_kicad = True
            strict_jit_lookups = True
            require_passive_voltage_ratings = True
            # NOTE: strict_passive_catalog_fields and strict_passive_attributes_json are
            # intentionally NOT set here; they require explicit opt-in because they need
            # a fully populated parts database with tolerance and attributes_json fields.
        # Board outline size. If unspecified (None), compile may auto-size later
        # once module bboxes are refined (before Z3 placement / pcbnew layout).
        self._size_mm_unspecified: bool = size_mm is None
        #: The outline the user wrote (``size_mm`` is rewritten by floorplanning and autosize).
        #: Layout keeps parts inside it and only grows it, with a warning, when they cannot fit.
        self._declared_size_mm: tuple[float, float] | None = (
            None if size_mm is None else (float(size_mm[0]), float(size_mm[1]))
        )
        self.size_mm: tuple[float, float] = (
            # Use a tiny positive placeholder to avoid early DRC failures before autosize runs.
            (1.0, 1.0) if size_mm is None else (float(size_mm[0]), float(size_mm[1]))
        )
        self.layers = layers
        #: Target board class/profile (future: drives placement/routing policies and strict gates).
        #: Examples: ``digital_2layer``, ``power_motor``, ``highspeed``, ``rf``, ``mixedsignal``.
        self.board_class: str = str(board_class or "generic").strip() or "generic"
        #: Quality gate config (compiler loop scaffold). Keys are intentionally free-form in Phase 0.
        #: Later phases will standardize schema and surface it in CLI/manifest.
        self.quality_gates: dict = dict(quality_gates) if quality_gates else {}
        # Merge profile defaults (explicit gates override defaults).
        try:
            from openhac.compiler.board_profiles import resolve_board_profile

            prof = resolve_board_profile(self.board_class)
            merged = dict(prof.default_quality_gates or {})
            merged.update(self.quality_gates)
            self.quality_gates = merged
        except Exception:
            pass
        self.modules: list = []
        self.constraints: list = []
        #: When True, :attr:`strict_kicad` and :attr:`strict_jit_lookups` were both enabled (LIB-003 umbrella).
        self.strict: bool = bool(strict)
        #: Optional fab pack name (e.g. ``"jlc"``) merged into DRC geometry defaults (MFG-004).
        self.fab_profile = fab_profile
        #: When True, :func:`run_drc` requires DB ``voltage_rating`` for capacitor-class parts (REL-001).
        self.require_passive_voltage_ratings = require_passive_voltage_ratings
        #: Optional map **net name (case-insensitive)** → nominal DC volts for REL-001 derating (see :attr:`require_cap_voltage_derating_ratio`).
        self.declared_supply_voltages_v: dict[str, float] | None = (
            dict(declared_supply_voltages_v) if declared_supply_voltages_v else None
        )
        #: When set (>0), :func:`run_drc` requires cap ``voltage_rating`` ≥ ratio × nominal rail for caps on declared nets (REL-001).
        self.require_cap_voltage_derating_ratio: float | None = (
            float(require_cap_voltage_derating_ratio)
            if require_cap_voltage_derating_ratio is not None
            else None
        )
        #: Optional ambient for REL-001 cap derating (used only with :attr:`cap_voltage_temp_derating_percent_per_c`).
        self.ambient_operating_temp_c: float | None = (
            float(ambient_operating_temp_c) if ambient_operating_temp_c is not None else None
        )
        #: Catalog voltage-rating reference temperature (°C) for MLCC-style parts; default 85°C.
        self.cap_voltage_rating_reference_temp_c: float = float(cap_voltage_rating_reference_temp_c)
        #: Percent added to required derated voltage per °C above :attr:`cap_voltage_rating_reference_temp_c`
        #: when :attr:`ambient_operating_temp_c` is set (REL-001 temperature margin). ``None`` disables.
        self.cap_voltage_temp_derating_percent_per_c: float | None = (
            float(cap_voltage_temp_derating_percent_per_c)
            if cap_voltage_temp_derating_percent_per_c is not None
            else None
        )
        #: When True, :func:`run_drc` requires DB ``power_watts`` for resistor-class parts (REL-001).
        self.require_passive_power_ratings = require_passive_power_ratings
        #: When True, :func:`run_drc` requires positive DB ``voltage_rating`` for inductor-class parts (REL-001).
        self.require_inductor_voltage_ratings = bool(require_inductor_voltage_ratings)
        #: When True, medium-confidence JIT parts raise unless risky lookups are allowed (LIB-003).
        self.strict_jit_lookups = strict_jit_lookups
        #: When True, :func:`run_drc` requires DB ``tolerance`` for resistor-class parts (LIB-006).
        self.strict_passive_catalog_fields = strict_passive_catalog_fields
        #: When True, :func:`run_drc` requires parseable JSON in DB ``attributes_json`` for R/C/L-class parts (LIB-006).
        self.strict_passive_attributes_json = bool(strict_passive_attributes_json)
        #: When True, :func:`run_drc` requires positive DB ``voltage_rating`` for resistor-class parts (REL-001).
        self.require_resistor_voltage_ratings = bool(require_resistor_voltage_ratings)
        #: When set (>= 0), :func:`run_drc` requires at least this many test-point components (REL-003).
        self.min_test_points: int | None = min_test_points
        #: Optional release label for compile manifest (STR-002); env ``OPENHAC_RELEASE_TAG`` overrides if set in manifest writer.
        self.release_tag: str | None = release_tag
        #: Optional profile name for manifest (e.g. ``production``); env ``OPENHAC_BUILD_PROFILE`` also supported.
        self.build_profile: str | None = build_profile
        #: Compile gating policy: ``handoff`` (reviewable KiCad artifacts) vs ``fabrication`` (stricter pass/fail).
        #: Env ``OPENHAC_COMPILE_GOAL`` overrides when set for the run.
        _cg_env = os.environ.get("OPENHAC_COMPILE_GOAL", "").strip()
        self.compile_goal: str = _normalize_compile_goal(_cg_env or compile_goal)
        # Stamp design-level goal so construction-time gates see Board(compile_goal=...)
        # without requiring the CLI to set env first (FAB policy split-brain fix).
        from openhac.core.policy import set_design_compile_goal

        set_design_compile_goal(self.compile_goal)
        _sso_env = os.environ.get("OPENHAC_SCHEMATIC_SIGNOFF", "").strip().lower() in ("1", "true", "yes", "on")
        self.schematic_signoff: bool = bool((quality_gates or {}).get("schematic_signoff")) or _sso_env
        _sps_env = os.environ.get("OPENHAC_SPICE_SIGNOFF", "").strip().lower() in ("1", "true", "yes", "on")
        self.spice_signoff: bool = bool((quality_gates or {}).get("spice_signoff")) or _sps_env
        self._spice_rails: dict[str, float] = {}
        self._spice_probes: list[dict] = []
        self._spice_island_names: list[str] = []
        self._spice_ground_nets: list[str] = []
        self._spice_signoff_audit: dict | None = None
        #: Optional BOM labeling profile: ``prod`` / ``production`` / ``cm`` strips internal & alternate columns from CSV (LIB-004).
        _bp = bom_profile
        if isinstance(_bp, str):
            _bp = _bp.strip() or None
        else:
            _bp = None
        self.bom_profile: str | None = _bp
        tpm = test_point_min_count_by_net
        self.test_point_min_count_by_net: dict[str, int] | None = None
        self.hierarchical_schematic: bool = bool(
            hierarchical_schematic
            or os.environ.get("OPENHAC_SCHEMATIC_HIERARCHICAL", "").strip().lower() in ("1", "true", "yes", "on")
        )
        from openhac.core.kicad_version import resolve_target_kicad_version
        self.target_kicad_version = resolve_target_kicad_version(explicit_target=target_kicad, board=self)
        if tpm:
            parsed_tpm: dict[str, int] = {}
            for k, v in tpm.items():
                ks = str(k).strip().lower()
                if not ks:
                    continue
                try:
                    parsed_tpm[ks] = int(v)
                except (TypeError, ValueError) as e:
                    raise ValueError(
                        f"test_point_min_count_by_net[{k!r}] must be an integer, got {v!r}"
                    ) from e
            if parsed_tpm:
                self.test_point_min_count_by_net = parsed_tpm
        rtp = require_test_point_on_nets
        if not rtp:
            self.require_test_point_on_nets: tuple[str, ...] = ()
        else:
            self.require_test_point_on_nets = tuple(
                str(x).strip().lower() for x in rtp if str(x).strip()
            )
        #: Copper pour intent for manifest / PCB handoff (PCB-009): ``net``, ``layer``, ``purpose``.
        self._copper_pour_intents: list[dict] = []
        #: Mounting hole intent (PCB-010): ``x_mm``, ``y_mm``, ``diameter_mm``, optional ``note``.
        self._mounting_hole_intents: list[dict] = []
        #: Footprints pinned by :meth:`place_at`: ``{"part", "x_mm", "y_mm", "rotation_deg"}``.
        self._fixed_part_intents: list[dict] = []
        #: External DFM checklist paths (MFG-004): ``path``, ``role``, optional ``documentation_note``.
        self._dfm_references: list[dict] = []
        #: Optional net roles for documentation / manifest (SIG-006): list of ``{"net", "role"}``.
        self._net_roles: list[dict] = []
        #: Optional length-match groups for manifest (SIG-005): list of ``{"name", "nets"}``.
        self._length_match_groups: list[dict] = []
        #: Optional stackup / dielectric handoff paths for manifest (PCB-004 / SIG-001): ``{"path", "role"}``.
        self._stackup_references: list[dict] = []
        self._power_entries: dict[str, list] = {}
        #: Optional analog/mixed-signal merge handoff for manifest (SIG-006): ``{"net_a", "net_b", "via"}``.
        self._net_merge_hints: list[dict] = []
        #: Keepout intent records (PCB keepout stretch): ``{"x_mm","y_mm","w_mm","h_mm","layers","purpose"}``.
        self._keepout_rect_intents: list[dict] = []
        #: Net-tie intents (SIG-006 / PCB): ``{"net_a","net_b","x_mm","y_mm","footprint","note"}``.
        self._net_tie_intents: list[dict] = []
        #: ABC-028 fanout intents: ``{"nets": [...], "note": ...}``.
        self._fanout_intents: list[dict] = []
        #: ABC-040 length-match intents (alias-friendly list).
        self._length_match_intents: list[dict] = []
        #: Diff-pair intents with Z0 for ABC-037.
        self._diff_pair_intents: list[dict] = []
        #: Net object identities (`id(net)`) that require PWR_FLAG in ERC (SCH-004).
        self._explicit_power_net_ids: set[int] = set()
        #: Optional power rail documentation records for manifest / handoff (SCH-004): ``{"rail_name", "net"}``.
        self._power_rail_intents: list[dict] = []
        #: Optional rail conversion intents for ERC power propagation (PWR-002).
        #: Records ``{"input_rail", "output_rail", "efficiency"}`` with rails as provided (case-sensitive).
        self._rail_conversions: list[dict] = []
        #: Callables ``fn(board) -> list[str]`` appended to ERC violations (SCH-005).
        self._erc_hooks: list = []
        #: Net names that must not be autorouted (PCB-007 / PRO-001); FreeRouting still runs for other nets (PRO-002).
        self._no_autoroute_net_names: list[str] = []
        #: PRO-001: net name → route role (``autoroute_ok`` / ``manual`` / ``critical``).
        self._net_route_roles: dict[str, str] = {}
        #: PRO-003: last autoroute backend path (``freerouting`` / ``unrouted`` / ``skipped`` / ``dsn_only``).
        self._last_autoroute_path: str | None = None
        #: High-current net annotations for IPC-2221 netclasses / pours: ``net_name → {current_a, …}``.
        self._high_current_nets: dict[str, dict] = {}
        #: Ambient temperature (°C) for thermal / IPC current-capacity context (CTX-001).
        self.ambient_c: float = (
            float(ambient_operating_temp_c) if ambient_operating_temp_c is not None else 25.0
        )
        #: Rule waivers recorded via :meth:`waive` (rule_id / reason / optional nets).
        self._waivers: list[dict] = []
        #: If set, DRC IPC check uses this as the design minimum trace width (mm) instead of the global default.
        self.min_trace_width_mm: float | None = None
        #: Alias used by Specctra leftover-class fab floor (mm); falls back to :attr:`min_trace_width_mm`.
        self.min_track_width_mm: float | None = None
        #: If set, :func:`run_drc` fails when the BOM/SKiDL graph has more than this many **Extended** JLC
        #: assembly-class line items (``JLC_Class`` field, case-insensitive) — LIB-005 optional policy.
        self.max_jlc_extended_parts: int | None = max_jlc_extended_parts
        #: If set, DRC fails when BOM lines with **Basic** JLC class exceed this count (LIB-005).
        self.max_jlc_basic_parts: int | None = max_jlc_basic_parts
        #: Optional per-``JLC_Class`` line budgets (LIB-005): keys are normalized lowercase (``\"basic\"``,
        #: ``\"extended\"``, any other assembly label, or ``\"unset\"`` for empty field). Overrides
        #: :attr:`max_jlc_basic_parts` / :attr:`max_jlc_extended_parts` for keys present in this dict.
        _jcl = jlc_class_line_limits
        self.jlc_class_line_limits: dict[str, int] | None = None
        if _jcl:
            parsed_jcl: dict[str, int] = {}
            for _k, _v in _jcl.items():
                _nk = str(_k).strip().lower() or "unset"
                parsed_jcl[_nk] = int(_v)
            self.jlc_class_line_limits = parsed_jcl
        #: When True, :func:`generate_layout` raises if any SKiDL pin number is missing from the footprint
        #: ``.kicad_mod`` pad list (PCB-002 strict pin↔pad parity).
        self.strict_footprint_pin_pad_match = bool(strict_footprint_pin_pad_match)
        #: When True, :func:`run_drc` logs a warning if any BOM line has JLC_Class Extended (LIB-005).
        self.warn_jlc_extended_parts = bool(warn_jlc_extended_parts)
        #: When True (or env ``OPENHAC_MANIFEST_SHA256_SIDECAR``), emit ``*.openhac-manifest.json.sha256``.
        self.write_manifest_sha256_sidecar = bool(write_manifest_sha256_sidecar)
        #: When True, KiCad symbol load failures raise instead of synthetic parts (LIB-004). Does **not** mutate
        #: :class:`Component` class attributes; use :meth:`Module.add_part` or CLI/env so construction sees policy.
        self.strict_kicad = strict_kicad
        pnp = power_net_prefixes
        if pnp:
            self.power_net_prefixes: tuple[str, ...] = tuple(str(x).strip().lower() for x in pnp if str(x).strip())
        else:
            self.power_net_prefixes = ()
        self.variant: str | None = str(variant).strip() if variant else None
        #: Assembler profile name or JSON path (openhac/assembler_profiles); drives part-class
        #: preference in catalog search and the assembly export. None = assembler-neutral.
        self.assembler: str | None = None
        self._power_tree = None
        self._declared_testpoints: list[str] = []
        self._testpoint_module: Module | None = None
        # Intent records and compile stamps (previously created lazily / by setattr).
        self._diff_pairs: list[dict] = []
        self._controlled_impedance: list[dict] = []
        self._fiducial_intents: list[dict] = []
        self._electrical_context: Any = None
        self._lock_path: str | None = None
        self._last_eco_path: str | None = None
        self._require_testpoints: bool = False
        self._require_lock: bool = False
        self._placement_intent: bool = False
        self._lock_mismatch: list[str] = []
        self._lock_missing_warning: bool = False

    def effective_compile_goal(self) -> str:
        """Return the compile goal, honoring env override."""
        from openhac.core.policy import resolve_compile_goal

        return resolve_compile_goal(board=self)

    def _propagate_board_ref(self, module):
        """Stamp *module* and nested :class:`Module` children with ``_openhac_host_board`` (this board)."""
        from openhac.core.base import Module

        module._openhac_host_board = self
        for c in module:
            if isinstance(c, Module):
                self._propagate_board_ref(c)

    def connect(self, intf1, intf2):
        from openhac.core.base import InterfaceNotFoundError
        if intf1 is None or intf2 is None:
            raise InterfaceNotFoundError("Cannot connect a missing or None interface. Ensure both interfaces exist on the modules.")
        if hasattr(intf1, 'connect') and hasattr(intf2, 'connect'):
            intf1.connect(intf2)
        else:
            intf1 += intf2

    def add_module(self, module):
        self._propagate_board_ref(module)
        self.modules.append(module)
        return module

    def set_schematic_sheet(self, sheet_name: str, *modules) -> "Board":
        """Put one or more modules on the same schematic page (SCH-002).

        PCB clustering is unchanged. Call after modules exist so child parts
        pick up ``OpenHaC_SchSheet``.
        """
        for m in modules:
            if hasattr(m, "set_schematic_sheet"):
                m.set_schematic_sheet(sheet_name)
        return self

    def set_artwork_role(self, role: str, *modules) -> "Board":
        """PRO-020: mark modules as ``auto`` or ``hand`` for LIVE overlay merge."""
        for m in modules:
            if hasattr(m, "set_artwork_role"):
                m.set_artwork_role(role)
        return self

    def declare_spice_rail(self, net, voltage_v: float):
        """Declare a SPICE independent voltage source from *net* to ground (SPS-020)."""
        name = str(getattr(net, "name", net))
        self._spice_rails[name] = float(voltage_v)
        return net

    def set_variant(self, name: str | None) -> "Board":
        """VAR-001: select which modules/parts are included vs DNP for this compile."""
        self.variant = str(name).strip() if name else None
        return self

    def declare_power_tree(self):
        """PWR-010: first-class named rails (voltage + optional max_amp). No efficiency claim."""
        from openhac.core.power_tree import PowerTree

        if self._power_tree is None:
            self._power_tree = PowerTree(self)
        return self._power_tree

    def declare_rail(self, name: str, voltage_v: float, max_amp: float | None = None):
        """PWR-010: ``declare_rail('3V3', voltage_v=3.3, max_amp=0.5)``."""
        return self.declare_power_tree().declare_rail(name, voltage_v, max_amp=max_amp)

    def declare_testpoint(self, net, *, footprint: str = "TestPoint:TestPoint_Pad_D1.5mm"):
        """TST-001: ensure a TP footprint exists on *net*."""
        import json

        from openhac.core.base import Component, Module

        name = str(getattr(net, "name", net)).strip()
        if not name:
            raise ValueError("declare_testpoint requires a net")
        key = name.lower()
        if key not in {n.lower() for n in self._declared_testpoints}:
            self._declared_testpoints.append(name)
        existing = tuple(self.require_test_point_on_nets or ())
        if key not in existing:
            self.require_test_point_on_nets = existing + (key,)
        if self._testpoint_module is None:
            self._testpoint_module = Module("OpenHaC_Testpoints")
            self.add_module(self._testpoint_module)
        n_tp = sum(
            1
            for c in getattr(self._testpoint_module, "components", []) or []
            if str(getattr(c, "generic_name", "")).upper().startswith("TP_")
        )
        gn = f"TP_{name}_{n_tp + 1}"
        pins = [{"num": "1", "name": "1", "type": "passive"}]
        tp = Component(
            gn,
            {
                "generic_name": gn,
                "category": "testability",
                "kicad_symbol": "Connector_Generic:Conn_01x01",
                "kicad_footprint": footprint,
                "pinout_json": json.dumps(pins),
            },
            pins={"1": ("1", "passive")},
            footprint=footprint,
        )
        try:
            tp.part.ref_prefix = "TP"
        except Exception:
            pass
        tp["1"] += net
        self._testpoint_module.add(tp)
        return tp

    def keep_together(self, parent, *satellites, max_center_mm: float | None = None):
        """PLC-001: alias for module clustering (existing Z3 cluster_with)."""
        for sat in satellites:
            self.cluster_modules(parent, sat, max_center_mm=max_center_mm)
        return parent

    def declare_spice_probe(self, net, vmin: float, vmax: float):
        """Declare an operating-point voltage window for spice_signoff (SPS-022)."""
        name = str(getattr(net, "name", net))
        self._spice_probes.append({"net": name, "vmin": float(vmin), "vmax": float(vmax)})
        return net

    def declare_spice_ground(self, *nets) -> "Board":
        """Extra Kirchhoff references mapped to SPICE node ``0`` (SPS-001).

        Use for isolated analog returns (``GND3``, ``AGND``) when simulating an
        analog island that does not contain primary ``GND``. Primary names
        (``GND`` / ``VSS`` / …) still map to ``0``.
        """
        for net in nets:
            name = str(getattr(net, "name", net)).strip()
            if name and name not in self._spice_ground_nets:
                self._spice_ground_nets.append(name)
        return self

    def declare_spice_island(self, *modules) -> "Board":
        """Restrict spice_signoff to these modules (SPS-043).

        *modules* may be :class:`Module` instances or names. Parts on other
        modules are omitted from the analog deck (coverage ``out_of_island``).
        Digital cores and connectors are omitted even inside the island unless
        they carry an explicit ``Spice_Subckt``. Analog ICs still fail SPS-005
        if they have no vendor/physics model.
        """
        from openhac.core.base import Module

        for m in modules:
            if isinstance(m, Module):
                name = str(m.name).strip()
            else:
                name = str(m).strip()
            if name and name not in self._spice_island_names:
                self._spice_island_names.append(name)
        return self

    def _expanded_spice_island_names(self, extra: list[str] | tuple[str, ...] | None = None) -> frozenset[str] | None:
        declared: list[str] = list(self._spice_island_names)
        qg = dict(getattr(self, "quality_gates", None) or {})
        for x in qg.get("spice_islands") or ():
            if str(x).strip():
                declared.append(str(x).strip())
        for x in extra or ():
            if str(x).strip():
                declared.append(str(x).strip())
        wanted = {n for n in declared if n}
        if not wanted:
            return None
        from openhac.core.base import Module

        out = set(wanted)
        try:
            mods = self._get_all_modules()
        except Exception:
            return frozenset(out)

        def _walk(mod):
            out.add(str(mod.name))
            for child in mod:
                if isinstance(child, Module):
                    _walk(child)

        for mod in mods:
            if str(mod.name) in wanted:
                _walk(mod)
        return frozenset(out)

    def declare_power_rail(self, rail_name: str, net):
        """Mark *net* as a power rail for ERC (SCH-004). *rail_name* is for documentation only.

        Nets registered here are subject to the same PWR_FLAG requirement as prefix-named rails.
        """
        rn = str(rail_name or "").strip()
        nn = str(getattr(net, "name", net))
        self._power_rail_intents.append({"rail_name": rn or nn, "net": nn})
        self._explicit_power_net_ids.add(id(net))
        return net

    def declare_stackup(self, layers: list[tuple], *, source: str = "declared on the board"):
        """The board's layer stackup, top to bottom, as the fab will build it:
        ``("F.Cu", 0.035)`` for copper, ``("prepreg", 0.2, 4.4)`` or ``("core", 1.065, 4.6, 0.02)``
        for dielectric (thickness mm, eps_r, optional loss tangent). Used for the board file,
        impedance and the signal-integrity check."""
        from openhac.compiler.stackup import StackLayer, Stackup

        out, k = [], 0
        for row in layers:
            name = str(row[0])
            if name.endswith(".Cu"):
                out.append(StackLayer(name, "copper", float(row[1])))
            else:
                k += 1
                out.append(StackLayer(f"dielectric {k}", "dielectric", float(row[1]), float(row[2]),
                                      float(row[3]) if len(row) > 3 else 0.02, name))
        self._stackup = Stackup(out, source=source)
        return self._stackup

    def declare_rail_conversion(
        self,
        input_rail: str,
        output_rail: str,
        *,
        efficiency: float | None = None,
    ) -> dict:
        """Declare a rail conversion (e.g. buck) for ERC power budgeting (PWR-002).

        This is an **intent** hint: ERC will treat the output rail supply as being sourced from the input rail
        (subject to declared rail voltages and efficiency).
        """
        rec = {
            "input_rail": str(input_rail),
            "output_rail": str(output_rail),
            # ERC budgeting keeps its 0.9 default; the power-integrity check only uses a declared value.
            "efficiency": float(efficiency) if efficiency is not None else 0.9,
            "efficiency_declared": efficiency is not None,
        }
        self._rail_conversions.append(rec)
        return rec

    def register_erc_hook(self, fn):
        """Register ``fn(board) -> list[str]``; returned messages become ERC failures (SCH-005)."""
        self._erc_hooks.append(fn)

    def apply_erc_plugin(self, name: str, *args, **kwargs):
        """Apply a named ERC pack or custom plugin from :mod:`openhac.stdlib.erc_plugin_registry` (SCH-005)."""
        from openhac.stdlib.erc_plugin_registry import apply_erc_plugin

        apply_erc_plugin(self, name, *args, **kwargs)

    def declare_net_role(self, net, role: str):
        """Record a semantic role for *net* (e.g. ``analog_ground``) for the compile manifest (SIG-006)."""
        self._net_roles.append({"net": str(getattr(net, "name", "?")), "role": str(role)})
        return net

    def declare_net_merge_hint(self, net_a, net_b, via: str):
        """Document intended star-point / ferrite merge between two nets (SIG-006).

        Stretch: if *via* indicates a net-tie, OpenHaC also records a ``declare_net_tie`` intent so the
        generated PCB can include a physical net-tie footprint when pcbnew is available.
        """
        rec = {
            "net_a": str(getattr(net_a, "name", net_a)),
            "net_b": str(getattr(net_b, "name", net_b)),
            "via": str(via),
        }
        self._net_merge_hints.append(rec)

        via_s = str(via or "").strip().lower()
        if "net_tie" in via_s or "nett ie" in via_s or "net-tie" in via_s:
            try:
                self.declare_net_tie(net_a, net_b, note=f"from declare_net_merge_hint(via={via!r})")
            except Exception:
                pass
        return (net_a, net_b)

    def register_length_match_group(self, name: str, nets: list):
        """Declare nets intended for length matching; emitted in manifest only (SIG-005)."""
        self._length_match_groups.append(
            {
                "name": str(name),
                "nets": [str(getattr(n, "name", "?")) for n in nets],
            }
        )

    def declare_stackup_reference(
        self,
        path: str | os.PathLike[str],
        *,
        role: str = "stackup_documentation",
        documentation_note: str | None = None,
    ):
        """Record a human-edited stackup or fab dielectric file for the compile manifest (PCB-004 / SIG-001)."""
        rec: dict = {"path": str(Path(path)), "role": str(role)}
        if documentation_note is not None and str(documentation_note).strip():
            rec["documentation_note"] = str(documentation_note).strip()
        self._stackup_references.append(rec)
        return path

    def declare_power_entry(self, net, component):
        """Where current enters *net* (L4-ANA-008): a connector, or a regulator without a model.

        Only needed when the voltage-drop check cannot tell: a net driven by a modelled regulator,
        or with exactly one connector on it, finds its entry by itself.
        """
        name = str(getattr(net, "name", net)).strip()
        self._power_entries.setdefault(name, []).append(component)
        return net

    def _power_entry_refs(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for net, comps in (getattr(self, "_power_entries", None) or {}).items():
            refs = []
            for c in comps:
                part = getattr(c, "part", c)
                ref = str(getattr(part, "refdes", None) or getattr(part, "ref", None) or c)
                refs.append(ref)
            out[net] = refs
        return out

    def power_integrity(
        self,
        pcb_path: str | os.PathLike[str],
        *,
        project_name: str = "power_integrity",
        output_dir: str | os.PathLike[str] | None = None,
        pitch_mm: float = 0.25,
        temp_c: float = 25.0,
        via_plating_mm: float = 0.02,
        thermal: bool = True,
        ambient_c: float = 25.0,
        surface_h_w_m2k: float = 10.0,
    ) -> dict:
        """DC voltage drop on the routed power nets of *pcb_path* (L4-ANA-008), and the board
        temperature those dissipations give (``thermal``).

        Currents come from a SPICE operating point of this design (per pin); the copper of each
        power net becomes a resistor mesh solved with ngspice. Writes
        ``<project>.openhac-power-integrity.json`` / ``.md`` and returns the report.
        """
        import json

        from openhac.compiler.pcb_physics import collect_net_currents_a
        from openhac.compiler.elaborator import elaborate
        from openhac.compiler.ir_erc import _refined_pin_type
        from openhac.compiler.power_mesh import (
            PartInfo,
            analyze,
            extract_copper,
            ground_nets_from_pins,
            report_markdown,
            series_kind,
            skipped_parts,
        )
        from openhac.compiler.spice_nodes import ground_alias_set
        from openhac.compiler.spice_gen import spice_circuit_parts
        from openhac.compiler.spice_generated import try_generate

        out = Path(output_dir) if output_dir is not None else Path(pcb_path).parent
        work = out / f"{project_name}.power-integrity"
        work.mkdir(parents=True, exist_ok=True)
        self.simulate(project_name, output_dir=str(work), spice_analysis_lines=[".op"])
        cir_text = (work / f"{project_name}.cir").read_text(encoding="utf-8", errors="replace")
        skipped = skipped_parts(cir_text)
        cir = elaborate(board=self)
        ptype = {(ref, num): _refined_pin_type(pin) for ref, comp in cir.components.items() if not comp.virtual
                 for num, pin in comp.pins.items()}
        parts: dict[str, PartInfo] = {}
        for part in spice_circuit_parts()[1]:
            ref = str(getattr(part, "refdes", None) or getattr(part, "ref", "") or "")
            if not ref:
                continue
            gm, _why = try_generate(part)
            comp = cir.components.get(ref)
            fields = getattr(part, "fields", None) or {}
            kind = series_kind(comp.symbol if comp else str(fields.get("kicad_symbol") or ""),
                               comp.value if comp else str(getattr(part, "value", "") or ""),
                               str(fields.get("category") or fields.get("Category") or ""))
            parts[ref] = PartInfo(ref, gm, skipped.get(ref, ""), kind=kind,
                                  power_out=tuple(n for (r, n), t in ptype.items() if r == ref and t == "power_out"),
                                  power_in=tuple(n for (r, n), t in ptype.items() if r == ref and t == "power_in"))
        rails = dict(getattr(self, "_spice_rails", None) or {})
        for k, v in (getattr(self, "declared_supply_voltages_v", None) or {}).items():
            rails.setdefault(str(k), float(v))
        cu = extract_copper(Path(pcb_path))
        net_pins = {net.name: [(pn.pin_type or "", pn.name or "") for r, n in
                               (path.rsplit(".", 1) for path in net.connected_pin_paths if "." in path)
                               if r in cir.components and not cir.components[r].virtual
                               and (pn := cir.components[r].pins.get(n)) is not None]
                    for net in cir.nets.values()}
        ground = ground_nets_from_pins(net_pins)
        ground_note = ""
        if not ground:
            ground = {p.net for p in cu.pads if p.net.upper() in ground_alias_set()}
            if ground:
                ground_note = (f"ground net {', '.join(sorted(ground))} taken from its name: no part pin on the "
                               "board marks a ground")
        ground |= {str(k) for k, v in rails.items() if float(v) == 0.0}
        ground |= set(getattr(self, "_spice_ground_nets", None) or [])
        board_nets = {p.net for p in cu.pads}
        ground &= board_nets
        rails = {k: v for k, v in rails.items() if k not in ground}
        conv: dict[tuple[str, str], float | None] = {}
        for rec in getattr(self, "_rail_conversions", None) or []:
            conv[(str(rec["input_rail"]), str(rec["output_rail"]))] = (
                float(rec["efficiency"]) if rec.get("efficiency_declared", True) else None)
        rep = analyze(cu, cir_text, rails=rails, ground_nets=ground, budgets=collect_net_currents_a(self),
                      parts=parts, work=work, entries=self._power_entry_refs(), pitch_mm=pitch_mm, temp_c=temp_c,
                      via_plating_mm=via_plating_mm, conversions=conv)
        rep["pcb"] = str(pcb_path)
        if ground_note:
            rep.setdefault("assumptions", []).append(ground_note)
        if thermal and rep.get("power_w"):
            from openhac.compiler.board_thermal import (
                ThermalParams,
                board_outline,
                solve_board_thermal,
                thermal_records,
            )

            tp = ThermalParams(ambient_c=ambient_c, h=surface_h_w_m2k, via_plating_mm=via_plating_mm)
            th = solve_board_thermal(cu, board_outline(Path(pcb_path)), rep["power_w"], work / "thermal", params=tp,
                                     records=thermal_records(parts))
            for row in th.parts:
                row["power_basis"] = (rep.get("power_basis") or {}).get(row["ref"], "")
            rep["thermal"] = {"total_w": round(th.total_w, 5), "hottest": th.hottest, "parts": th.parts,
                              "assumptions": th.notes,
                              "state": "fail" if any(r.get("ok") is False for r in th.parts) else "pass"}
            if rep["thermal"]["state"] == "fail":
                rep["state"] = "fail"
        (out / f"{project_name}.openhac-power-integrity.json").write_text(json.dumps(rep, indent=2) + "\n",
                                                                          encoding="utf-8")
        (out / f"{project_name}.openhac-power-integrity.md").write_text(report_markdown(rep), encoding="utf-8")
        logger.info("Power integrity (%s): %s", project_name, rep.get("state"))
        return rep

    def signal_integrity(
        self,
        pcb_path: str | os.PathLike[str],
        *,
        project_name: str = "signal_integrity",
        output_dir: str | os.PathLike[str] | None = None,
    ) -> dict:
        """Signal integrity and interference pre-compliance of the routed board *pcb_path*
        (``openhac.compiler.si_check``). Writes ``<project>.openhac-signal-integrity.json`` /
        ``.md`` and returns the report."""
        import json

        from openhac.compiler.board_thermal import board_outline
        from openhac.compiler.elaborator import elaborate
        from openhac.compiler.net_roles import net_roles
        from openhac.compiler.power_mesh import extract_copper, ground_nets_from_pins
        from openhac.compiler.si_check import SiInputs, analyze_si, report_markdown
        from openhac.compiler.spice_nodes import ground_alias_set
        from openhac.compiler.stackup import board_stackup, parse_kicad_stackup

        from openhac.compiler.compile_pipeline import groom_board_metadata
        from openhac.compiler.rule_check import ensure_power_flags

        out = Path(output_dir) if output_dir is not None else Path(pcb_path).parent
        out.mkdir(parents=True, exist_ok=True)
        # The designators compile gave the board (groom, then power flags): the IR's U1 is the PCB's U1.
        groom_board_metadata(self)
        ensure_power_flags(self)
        cir = elaborate(board=self)
        net_pins = {net.name: [(pn.pin_type or "", pn.name or "") for r, n in
                               (path.rsplit(".", 1) for path in net.connected_pin_paths if "." in path)
                               if r in cir.components and not cir.components[r].virtual
                               and (pn := cir.components[r].pins.get(n)) is not None]
                    for net in cir.nets.values()}
        cu = extract_copper(Path(pcb_path))
        ground = ground_nets_from_pins(net_pins) or {p.net for p in cu.pads if p.net.upper() in ground_alias_set()}
        rails = dict(getattr(self, "_spice_rails", None) or {})
        for k, v in (getattr(self, "declared_supply_voltages_v", None) or {}).items():
            rails.setdefault(str(k), float(v))
        for rec in getattr(self, "_power_rail_intents", None) or []:
            rails.setdefault(str(rec.get("net")), rails.get(str(rec.get("net")), 0.0))
        ground |= {k for k, v in rails.items() if v == 0.0 and k in {p.net for p in cu.pads}}
        # Supply nets: declared rails, plus any net with a power pin on it (pin data, not names).
        power = (set(rails) | {n for n, pins in net_pins.items()
                               if any(t in ("power_in", "power_out") for t, _ in pins)}) - ground
        roles = net_roles(cir, ground=ground, power=power)
        pin_net = {path: net.name for net in cir.nets.values() for path in net.connected_pin_paths}
        # Logic swing of a net: the highest rail (<= 5.5 V) feeding a part that has a pin on it.
        supply_of: dict[str, float] = {}
        for ref, comp in cir.components.items():
            vs = [rails[pn_net] for pn in comp.pins.values()
                  if (pn.pin_type or "") in ("power_in", "power") and (pn_net := pin_net.get(f"{ref}.{pn.number}"))
                  and pn_net in rails and 0 < rails[pn_net] <= 5.5]
            if vs:
                supply_of[ref] = max(vs)
        swing: dict[str, float] = {}
        for net in cir.nets.values():
            vs = [supply_of[r] for r, _n in (p.rsplit(".", 1) for p in net.connected_pin_paths if "." in p)
                  if r in supply_of]
            if vs:
                swing[net.name] = max(vs)
        edge_s: dict[str, float] = {}
        for n, d in (getattr(self, "_signal_intents", None) or {}).items():
            if d.get("role"):
                roles[n] = d["role"]
            if d.get("edge_ns"):
                edge_s[n] = float(d["edge_ns"]) * 1e-9
            if d.get("swing_v"):
                swing[n] = float(d["swing_v"])
        connectors = {r for r, c in cir.components.items() if (c.symbol or "").lower().startswith("connector")}
        protection: dict[str, str] = {}
        for r, c in cir.components.items():
            sym = (c.symbol or "").lower()
            nets = [pin_net.get(f"{r}.{n}") for n in c.pins]
            if any(k in sym for k in ("tvs", "esd", "varistor", "zener", "protection")):
                protection[r] = "tvs/esd"
            elif sym.split(":")[-1].startswith("r") and sym.startswith("device:") and len(c.pins) == 2 and \
                    not any(n in power or n in ground for n in nets if n):
                protection[r] = "series resistor"
            elif sym.split(":")[-1].startswith("c") and sym.startswith("device:") and len(c.pins) == 2 and \
                    any(n in ground for n in nets if n) and not any(n in power for n in nets if n):
                protection[r] = "capacitor to ground"
        # Driver of each net, from pin types: an output pin; else, on a bidirectional bus, the
        # part with the most pins (the controller). Series resistors in signal paths: two-pin
        # resistors of 100 ohm or less with neither end on a supply.
        from openhac.compiler.power_mesh import parse_ohms

        drivers: dict[str, tuple[str, str]] = {}
        for net in cir.nets.values():
            outs, bidir = [], []
            for path in net.connected_pin_paths:
                if "." not in path:
                    continue
                r, num = path.rsplit(".", 1)
                part_ir = cir.components.get(r)
                if part_ir is None or part_ir.virtual or r in connectors:
                    continue
                pn = part_ir.pins.get(num)
                t = (pn.pin_type or "").lower() if pn is not None else ""
                if t in ("output", "tri_state"):
                    outs.append((r, num))
                elif t == "bidirectional":
                    bidir.append((len(part_ir.pins), r, num))
            if len(outs) == 1:
                drivers[net.name] = outs[0]
            elif not outs and bidir:
                _, r, num = max(bidir)
                drivers[net.name] = (r, num)
        series_r: dict[str, float] = {}
        for r, c in cir.components.items():
            sym = (c.symbol or "").lower()
            if not (sym.startswith("device:r") and len(c.pins) == 2):
                continue
            ohms = parse_ohms(c.value or "") or parse_ohms(str((c.attributes or {}).get("Description") or ""))
            nets = [pin_net.get(f"{r}.{n}") for n in c.pins]
            if ohms is not None and ohms <= 100.0 and not any(n in power or n in ground for n in nets if n):
                series_r[r] = ohms
        text = Path(pcb_path).read_text(encoding="utf-8", errors="replace")
        st = getattr(self, "_stackup", None) or parse_kicad_stackup(text) or board_stackup(self)
        pairs = [{"name": d.get("name"), "p": d.get("pos") or d.get("a"), "n": d.get("neg") or d.get("b"),
                  "zdiff": d.get("zdiff"), "length_match_mm": d.get("length_match_mm"), "standard": d.get("standard")}
                 for d in getattr(self, "_diff_pairs", None) or []]
        inp = SiInputs(cu=cu, stackup=st, ground=ground, power=power, roles=roles, pairs=pairs, swing_v=swing, edge_s=edge_s,
                       outline=board_outline(Path(pcb_path)), connectors=connectors, protection=protection,
                       drivers=drivers, series_r=series_r)
        rep = analyze_si(inp)
        rep["pcb"] = str(pcb_path)
        (out / f"{project_name}.openhac-signal-integrity.json").write_text(json.dumps(rep, indent=2) + "\n",
                                                                           encoding="utf-8")
        (out / f"{project_name}.openhac-signal-integrity.md").write_text(report_markdown(rep), encoding="utf-8")
        logger.info("Signal integrity (%s): %s", project_name, rep.get("state"))
        return rep

    def declare_signal(self, net, *, role: str | None = None, edge_ns: float | None = None,
                       swing_v: float | None = None):
        """What a net carries, where the pins cannot say: *role* (``clock``, ``fast``, ``crystal``,
        ``analog``, ``reset``, ``i2c``, ``digital``), the driver's 10-90 % *edge_ns* from its
        datasheet, and the logic *swing_v*. Overrides what the signal-integrity check infers."""
        from openhac.compiler.net_roles import DEFAULT_EDGE_S

        name = str(getattr(net, "name", net)).strip()
        if role is not None and role not in DEFAULT_EDGE_S:
            raise ValueError(f"declare_signal: role must be one of {sorted(DEFAULT_EDGE_S)}, got {role!r}")
        if not hasattr(self, "_signal_intents"):
            self._signal_intents: dict[str, dict] = {}
        self._signal_intents[name] = {"role": role, "edge_ns": edge_ns, "swing_v": swing_v}
        return net

    def declare_net_route_role(self, net, role: str):
        """PRO-001: set route role for *net* (``autoroute_ok`` / ``manual`` / ``critical``).

        ``manual`` and ``critical`` join the no-autoroute set (PRO-002: FreeRouting excludes them
        but still routes other nets). ``autoroute_ok`` clears a prior lock for that net name.
        """
        name = str(getattr(net, "name", net)).strip()
        if not name:
            return net
        r = str(role or "").strip().lower()
        if r not in ("autoroute_ok", "manual", "critical"):
            raise ValueError(
                f"declare_net_route_role: role must be autoroute_ok|manual|critical, got {role!r}"
            )
        self._net_route_roles[name] = r
        if r in ("manual", "critical"):
            if name not in self._no_autoroute_net_names:
                self._no_autoroute_net_names.append(name)
        else:
            self._no_autoroute_net_names = [n for n in self._no_autoroute_net_names if n != name]
        return net

    def declare_no_autoroute_net(self, net):
        """Mark *net* as off-limits to OpenHaC FreeRouting (PCB-007 / PRO-001 ``manual``).

        FreeRouting still runs for other nets (PRO-002); blocked nets are excluded via DSN
        marking and post-import strip.
        """
        return self.declare_net_route_role(net, "manual")

    def set_net_current(self, net, current_a: float, *, note: str | None = None):
        """Annotate *net* with load current (A) for IPC-2221 netclasses → FreeRouting DSN widths."""
        name = str(getattr(net, "name", net))
        amps = float(current_a)
        rec: dict = {"current_a": amps}
        if note:
            rec["note"] = str(note)
        self._high_current_nets[name] = rec
        try:
            if hasattr(net, "set_current"):
                net.set_current(amps)
        except Exception:
            pass
        return net

    def declare_diff_pair(
        self,
        a,
        b,
        *,
        zdiff: float = 90.0,
        length_match_mm: float = 0.1,
        name: str | None = None,
        standard: str | None = None,
    ):
        """SIG-011: declare a differential pair for impedance / length-match intent.

        *standard* names the interface (``usb2-fs``, ``usb2-hs``, ``100base-tx``, ``can``,
        ``rs485``, ``lvds``): its edge time decides whether the routed pair is electrically long
        enough for impedance to matter (``openhac.compiler.si_check.STANDARDS``)."""
        rec = {
            "name": name or f"{getattr(a, 'name', a)}_{getattr(b, 'name', b)}",
            "a": str(getattr(a, "name", a)),
            "b": str(getattr(b, "name", b)),
            "pos": str(getattr(a, "name", a)),
            "neg": str(getattr(b, "name", b)),
            "zdiff": float(zdiff),
            "length_match_mm": float(length_match_mm),
            "standard": standard,
        }
        if standard is not None:
            from openhac.compiler.si_check import STANDARDS

            if standard not in STANDARDS:
                raise ValueError(f"declare_diff_pair: standard must be one of {sorted(STANDARDS)}, got {standard!r}")
        self._diff_pairs.append(rec)
        self.__dict__.pop("_diff_pair_rules_cache", None)
        return rec

    def declare_controlled_impedance(self, *nets, z0: float = 50.0, geometry: str = "microstrip"):
        """SIG-010: declare single-ended controlled-impedance nets."""
        rec = {
            "nets": [str(getattr(n, "name", n)) for n in nets],
            "z0": float(z0),
            "geometry": str(geometry),
        }
        self._controlled_impedance.append(rec)
        return rec

    def add_fiducials(
        self,
        *,
        count: int = 3,
        inset_mm: float = 5.0,
        local_for_fine_pitch: bool = True,
    ):
        """FAB-068: record global (and optional local) fiducial intents."""
        w, h = (getattr(self, "size_mm", None) or getattr(self, "size", None) or (100, 80))[:2]
        # Three corners by default (JLCPCB-style).
        pts = [
            (inset_mm, inset_mm),
            (float(w) - inset_mm, inset_mm),
            (inset_mm, float(h) - inset_mm),
        ]
        for i, (x, y) in enumerate(pts[: max(1, int(count))]):
            self._fiducial_intents.append(
                {"kind": "global", "x_mm": x, "y_mm": y, "index": i}
            )
        if local_for_fine_pitch:
            self._fiducial_intents.append(
                {"kind": "local_policy", "for": "fine_pitch", "enabled": True}
            )
        return list(self._fiducial_intents)

    def waive(
        self, rule_id: str, reason: str, nets: list[str] | tuple[str, ...] | None = None
    ) -> "Board":
        """Record a named fabrication / quality-gate waiver (FAB-062)."""
        rid = str(rule_id or "").strip()
        if not rid:
            raise ValueError("waive() requires a non-empty rule_id")
        why = str(reason or "").strip()
        if not why:
            raise ValueError(f"waive({rid!r}) requires a non-empty reason")
        if not hasattr(self, "_waivers") or self._waivers is None:
            self._waivers = []
        self._waivers.append(
            {
                "rule_id": rid,
                "reason": why,
                "nets": [str(n).strip() for n in (nets or []) if str(n).strip()],
            }
        )
        return self

    def has_waiver(self, rule_id: str) -> bool:
        """Return True if :meth:`waive` was called for *rule_id*."""
        rid = str(rule_id or "").strip()
        if not rid:
            return False
        for w in getattr(self, "_waivers", None) or []:
            if isinstance(w, dict) and str(w.get("rule_id") or "").strip() == rid:
                return True
        return False

    def declare_fanout_intent(self, *nets, note: str | None = None, package: str | None = None):
        """ABC-028: declare BGA/dense fanout nets for handoff + autoroute exclusion."""
        names = [str(getattr(n, "name", n)) for n in nets]
        rec: dict = {"nets": names}
        if note:
            rec["note"] = str(note)
        if package:
            rec["package"] = str(package)
        self._fanout_intents.append(rec)
        for n in names:
            if n not in self._no_autoroute_net_names:
                self._no_autoroute_net_names.append(n)
            self._net_route_roles.setdefault(n, "critical")
        return rec

    def declare_length_match_intent(self, name: str, *nets, tolerance_mm: float | None = None):
        """ABC-040: record length-match intent (no automatic tuning)."""
        rec: dict = {
            "name": str(name),
            "nets": [str(getattr(n, "name", n)) for n in nets],
        }
        if tolerance_mm is not None:
            rec["tolerance_mm"] = float(tolerance_mm)
        self._length_match_intents.append(rec)
        try:
            self._length_match_groups.append({"name": str(name), "nets": rec["nets"]})
        except Exception:
            pass
        return rec

    def declare_rf_module_keepout(
        self,
        x_mm: float,
        y_mm: float,
        w_mm: float,
        h_mm: float,
        *,
        note: str | None = "ABC-049 RF module courtyard",
    ) -> dict:
        """ABC-049: convenience wrapper for RF keepout rectangles."""
        return self.declare_keepout_rect(
            x_mm, y_mm, w_mm, h_mm, layers=("F.Cu", "B.Cu"), purpose="rf_module_courtyard", note=note
        )

    def declare_copper_pour_intent(self, net, *, layer: str = "F.Cu", purpose: str = "ground"):
        """Record GND/pour intent for KiCad zone authoring (PCB-009); documentation handoff only."""
        self._copper_pour_intents.append(
            {
                "net": str(getattr(net, "name", net)),
                "layer": str(layer),
                "purpose": str(purpose),
            }
        )
        return net

    def place_at(self, part, x_mm: float, y_mm: float, rotation_deg: float = 0.0) -> dict:
        """Pin a part's footprint origin to board coordinates (mm from the top-left corner of
        the declared outline, y down) at *rotation_deg* (KiCad orientation, counter-clockwise).

        For mechanical fits the layout must not choose: shield headers, connectors that line
        up with an enclosure, an LED under a light pipe. The footprint is placed there and
        locked; automatic placement works around it. Needs ``Board(size_mm=...)``: an outline
        sized to fit the parts has no fixed origin to measure from.
        """
        size = getattr(self, "_declared_size_mm", None)
        if size is None:
            raise ValueError("place_at needs a declared outline: Board(size_mm=(w, h)).")
        target = getattr(part, "part", None) or part
        if not hasattr(target, "pins") and not hasattr(target, "ref"):
            raise TypeError(f"place_at expects a component or part, got {type(part).__name__}")
        w, h = size
        if not (0.0 <= float(x_mm) <= w and 0.0 <= float(y_mm) <= h):
            raise ValueError(f"place_at ({x_mm}, {y_mm}) mm is outside the {w} x {h} mm outline.")
        rec = {"part": target, "x_mm": float(x_mm), "y_mm": float(y_mm), "rotation_deg": float(rotation_deg) % 360.0}
        self._fixed_part_intents = [r for r in self._fixed_part_intents if r["part"] is not target] + [rec]
        return rec

    def declare_mounting_hole(self, x_mm: float, y_mm: float, diameter_mm: float, *, note: str | None = None):
        """Record mechanical hole intent for fab drawing / KiCad (PCB-010); no geometry emitted yet."""
        rec: dict = {
            "x_mm": float(x_mm),
            "y_mm": float(y_mm),
            "diameter_mm": float(diameter_mm),
        }
        if note is not None and str(note).strip():
            rec["note"] = str(note).strip()
        self._mounting_hole_intents.append(rec)
        return rec

    def declare_keepout_rect(
        self,
        x_mm: float,
        y_mm: float,
        w_mm: float,
        h_mm: float,
        *,
        layers: tuple[str, ...] = ("F.Cu", "B.Cu"),
        purpose: str = "copper_tracks_vias",
        note: str | None = None,
    ) -> dict:
        """Record a rectangular keepout intent (stretch).

        This is used for pcbnew rule areas / keepout zones in the generated PCB when pcbnew is available.
        """
        rec: dict = {
            "x_mm": float(x_mm),
            "y_mm": float(y_mm),
            "w_mm": float(w_mm),
            "h_mm": float(h_mm),
            "layers": [str(x) for x in layers] if layers else ["F.Cu", "B.Cu"],
            "purpose": str(purpose),
        }
        if note is not None and str(note).strip():
            rec["note"] = str(note).strip()
        self._keepout_rect_intents.append(rec)
        return rec

    def declare_net_tie(
        self,
        net_a,
        net_b,
        *,
        x_mm: float | None = None,
        y_mm: float | None = None,
        footprint: str = "NetTie:NetTie-2_SMD_Pad2.0mm",
        note: str | None = None,
    ) -> dict:
        """Declare a net-tie footprint intent bridging *net_a* and *net_b* (stretch).

        This is primarily used for mixed-signal ground tying (SIG-006) and will be emitted to the PCB
        when pcbnew is available.
        """
        rec: dict = {
            "net_a": str(getattr(net_a, "name", net_a)),
            "net_b": str(getattr(net_b, "name", net_b)),
            "footprint": str(footprint),
        }
        if x_mm is not None and y_mm is not None:
            rec["x_mm"] = float(x_mm)
            rec["y_mm"] = float(y_mm)
        if note is not None and str(note).strip():
            rec["note"] = str(note).strip()
        self._net_tie_intents.append(rec)
        return rec

    def declare_dfm_reference(
        self,
        path: str | os.PathLike[str],
        *,
        role: str = "dfm_checklist",
        documentation_note: str | None = None,
    ):
        """Link an external DFM / fab checklist file (MFG-004); manifest handoff only."""
        rec: dict = {"path": str(Path(path)), "role": str(role)}
        if documentation_note is not None and str(documentation_note).strip():
            rec["documentation_note"] = str(documentation_note).strip()
        self._dfm_references.append(rec)
        return path

    def add_constraint(self, constraint: Any):
        """Add a first-class Constraint or legacy constraint dict to the board."""
        self.constraints.append(constraint)
        return constraint

    def constrain_distance_min(self, item_a, item_b, min_distance_mm):
        self.constraints.append({'type': 'distance_min', 'args': (item_a, item_b, min_distance_mm)})

    def constrain_exact_center(self, item):
        self.constraints.append({'type': 'exact_center', 'args': (item,)})

    def route_differential_pair(self, p_net, n_net, target_impedance_ohms=90):
        self.constraints.append({
            'type': 'diff_pair', 
            'args': (p_net, n_net, target_impedance_ohms)
        })
        # ABC-037: structured intent with Z0
        self._diff_pair_intents.append(
            {
                "net_p": str(getattr(p_net, "name", p_net)),
                "net_n": str(getattr(n_net, "name", n_net)),
                "z0_ohm": float(target_impedance_ohms),
            }
        )
        # ABC-038: exclude HS pairs from FreeRouting unless waived
        gates = dict(getattr(self, "quality_gates", None) or {})
        if str(getattr(self, "board_class", "") or "").lower() == "highspeed" and not gates.get(
            "allow_hs_autoroute"
        ):
            self.declare_no_autoroute_net(p_net)
            self.declare_no_autoroute_net(n_net)

    def constrain_distance_max(self, mod_a, mod_b, max_mm):
        self.constraints.append({'type': 'distance_max', 'args': (mod_a, mod_b, max_mm)})

    def cluster_modules(self, parent, satellite, *, max_center_mm: float | None = None, merge: bool | None = None):
        """Declare *satellite* as placement-clustered with *parent* (IC + LocalCaps).

        By default satellites are merged into the parent Z3 AABB at layout time
        (``OPENHAC_PLACEMENT_MERGE_CLUSTERS``). Pass ``merge=False`` to only add
        ``constrain_distance_max``.
        """
        try:
            satellite.cluster_with(parent, max_center_mm=max_center_mm)
        except Exception:
            satellite._cluster_parent = parent
            satellite._cluster_max_mm = max_center_mm
        if merge is False:
            # Force distance_max path for this pair even when merge-default is on.
            satellite._force_distance_max_only = True
            if max_center_mm is not None:
                self.constrain_distance_max(parent, satellite, float(max_center_mm))
        return satellite

    def constrain_edge(self, mod, edge):
        self.constraints.append({'type': 'edge', 'args': (mod, edge)})

    def _validate_interfaces(self):
        """Check that every net in every required interface has >= 2 pins attached.

        Counts pins from both the SKiDL world (net.get_pins()) and the native
        OpenHaC circuit (pins whose .net is this net object), because cross-world
        connections via Pin.__add__ are not visible to SKiDL's internal pin list.
        """
        for module in self.modules:
            for iface_name, interface in module.required_interfaces.items():
                for net in interface.signals:
                    # Traverse absorbed nets
                    while getattr(net, "merged_into", None) is not None:
                        net = net.merged_into
                    
                    try:
                        if hasattr(net, "get_pins"):
                            pins = list(net.get_pins())
                        elif hasattr(net, "pins"):
                            pins = list(getattr(net, "pins") or [])
                        else:
                            pins = [net]
                    except Exception:
                        pins = []

                    # Also count native OpenHaC pins connected to this net cross-world.
                    seen_ids = {id(p) for p in pins}
                    try:
                        from openhac.core.circuit import default_circuit as _nc
                        for part in getattr(_nc, "parts", []):
                            try:
                                raw = part.pins
                                pin_iter = list(raw.values()) if isinstance(raw, dict) else list(raw or [])
                            except Exception:
                                pin_iter = []
                            for pin in pin_iter:
                                if id(pin) not in seen_ids and getattr(pin, "net", None) is net:
                                    pins.append(pin)
                                    seen_ids.add(id(pin))
                    except Exception:
                        pass

                    if len(pins) < 2:
                        raise UnconnectedInterfaceError(
                            f"Module '{module.name}', interface '{iface_name}': "
                            f"net '{getattr(net, 'name', '?')}' has fewer than 2 pins attached."
                        )

    def _get_all_modules(self):
        """Recursively gather all unique Module instances in the design."""
        all_mods = []
        seen = set()

        def _walk(mod):
            if id(mod) in seen:
                return
            seen.add(id(mod))
            all_mods.append(mod)
            for child in mod:
                if isinstance(child, Module):
                    _walk(child)

        for m in self.modules:
            _walk(m)
        return all_mods

    def check_semantics(self, strict: bool = False) -> list[str]:
        """Run headless semantic design rule checks (Phase 1: Logic Level & Voltage validation).
        
        This can be called in a pytest suite to verify logic level matching
        across all connected nets before routing or compilation happens.
        """
        from openhac.compiler.semantic_drc import check_semantic_rules
        return check_semantic_rules(self, strict=strict)
        
    def export_bsp(self, output_path: str) -> None:
        """Export a Firmware Board Support Package (C/C++ Header) from the hardware graph.
        
        This maps MCU GPIO pins to peripheral interfaces so the firmware team
        doesn't have to manually track pin assignments.
        """
        from openhac.compiler.export_bsp import generate_c_header
        generate_c_header(self, output_path)

    def export_ir(self, output_path: str | None = None) -> str:
        """Export the compiled hardware graph as a strict JSON Intermediate Representation (IR).
        
        This formal JSON schema replaces the internal Python objects, acting as the 
        standardized handoff to backend physical layout engines.
        """
        from openhac.compiler.ir_export import export_hardware_ir
        return export_hardware_ir(self, output_path)

    def export_webview(self, output_path: str) -> None:
        """Deprecated Cytoscape HTML explorer (FAB-041). Prefer ``openhac preview`` SVG."""
        import warnings

        warnings.warn(
            "Board.export_webview is deprecated (FAB-041). Use openhac preview for KiCad SVG; "
            "ERC stamp remains --schematic-signoff. Hardware IR JSON: export_ir().",
            DeprecationWarning,
            stacklevel=2,
        )
        from openhac.webview.exporter import generate_interactive_webview
        generate_interactive_webview(self, output_path)

    def compile(
        self,
        project_name: str = "board",
        generate_bom: bool = True,
        auto_route: bool = True,
        export_schematic: bool = False,
        *,
        allow_risky_part_lookups: bool = False,
        kicad_sch_erc: bool = False,
        kicad_sch_erc_format: str = "report",
        bbox_padding_mm: float = 0.5,
        module_clearance_mm: float = 0.0,
        deoverlap_max_iters: int = 200,
        deoverlap_step_mm: float = 0.75,
        source_script_path: str | os.PathLike[str] | None = None,
        output_dir: str | os.PathLike[str] | None = None,
        release_zip_path: str | os.PathLike[str] | None = None,
        catalog_overlay_paths: list[str | os.PathLike[str]] | tuple[str | os.PathLike[str], ...] | None = None,
        schematic_signoff: bool = False,
        compile_profile: str | None = None,
        keep_kicad_artwork: bool = False,
        regenerate_artwork: bool = False,
        require_lock: bool = False,
        lock_file: str | os.PathLike[str] | None = None,
        placement_intent: bool = False,
        require_testpoints: bool = False,
        variant: str | None = None,
        target_kicad: int | str | None = None,
        allow_incomplete_pcb: bool = False,
    ):
        if target_kicad is not None:
            from openhac.core.kicad_version import resolve_target_kicad_version
            self.target_kicad_version = resolve_target_kicad_version(explicit_target=target_kicad, board=self)
        if schematic_signoff:
            self.schematic_signoff = True
            export_schematic = True
            kicad_sch_erc = True
        if variant is not None:
            self.set_variant(variant)
        if require_testpoints:
            self._require_testpoints = True
        if require_lock:
            self._require_lock = True
        if placement_intent:
            self._placement_intent = True
        from openhac.core.variant import apply_board_variant
        from openhac.core.power_tree import sync_spice_rails_from_power_tree

        apply_board_variant(self)
        sync_spice_rails_from_power_tree(self)
        if kicad_sch_erc and not export_schematic:
            raise ValueError("kicad_sch_erc=True requires export_schematic=True")
        self.all_modules = self._get_all_modules()

        from openhac.core.compile_context import OpenHaCCompileContext, compile_context_reset, compile_context_set
        from openhac.compiler.compile_pipeline import (
            CompileState,
            phases_for_profile,
            run_compile_loop,
        )

        # Deterministic mode: seed Python RNG for stable runs
        try:
            det = os.environ.get("OPENHAC_DETERMINISTIC", "").strip().lower() in ("1", "true", "yes", "on")
            if det:
                import hashlib
                import random

                seed = int(hashlib.sha256(str(project_name).encode("utf-8")).hexdigest()[:8], 16)
                random.seed(seed)
        except Exception:
            pass

        co_paths: tuple[Path, ...] = ()
        if catalog_overlay_paths:
            co_paths = tuple(Path(p) for p in catalog_overlay_paths)
        ctx = OpenHaCCompileContext(
            self,
            allow_risky_part_lookups=allow_risky_part_lookups,
            catalog_overlay_paths=co_paths,
        )
        tok = compile_context_set(ctx)
        from openhac.core.policy import restore_compile_goal_env, sync_compile_goal_env

        _goal_owned, _goal_prev = sync_compile_goal_env(self.effective_compile_goal())
        try:
            try:
                self.bbox_padding_mm = float(bbox_padding_mm or 0.0)
            except Exception:
                self.bbox_padding_mm = 0.5
            try:
                self.module_clearance_mm = float(module_clearance_mm or 0.0)
            except Exception:
                self.module_clearance_mm = 0.0
            try:
                self.deoverlap_max_iters = int(deoverlap_max_iters or 0)
            except Exception:
                self.deoverlap_max_iters = 200
            try:
                self.deoverlap_step_mm = float(deoverlap_step_mm or 0.0)
            except Exception:
                self.deoverlap_step_mm = 0.75
            state = CompileState(
                board=self,
                project_name=project_name,
                generate_bom=generate_bom,
                auto_route=auto_route,
                export_schematic=export_schematic,
                allow_risky_part_lookups=allow_risky_part_lookups,
                kicad_sch_erc=kicad_sch_erc,
                kicad_sch_erc_format=kicad_sch_erc_format,
                bbox_padding_mm=float(bbox_padding_mm or 0.0),
                module_clearance_mm=float(getattr(self, "module_clearance_mm", 0.0) or 0.0),
                source_script_path=source_script_path,
                output_dir=output_dir,
                release_zip_path=release_zip_path,
                keep_kicad_artwork=keep_kicad_artwork,
                regenerate_artwork=regenerate_artwork,
                require_lock=bool(self._require_lock),
                lock_file=lock_file,
                placement_intent=bool(self._placement_intent),
                require_testpoints=bool(self._require_testpoints),
                allow_incomplete_pcb=bool(allow_incomplete_pcb),
            )
            
            # Phase 3: Resolve Parametric Modules dynamically before generating the netlist
            from openhac.core.parametric import ParametricModule
            for mod in self.all_modules:
                if isinstance(mod, ParametricModule):
                    mod.resolve()
                    
            max_attempts = int(getattr(self, "quality_gates", {}).get("max_attempts", 1) or 1)
            # ABC-007: one repair retry under fabrication when not explicitly set
            if max_attempts < 2 and str(getattr(self, "compile_goal", "") or "") == "fabrication":
                if "max_attempts" not in (getattr(self, "quality_gates", None) or {}):
                    max_attempts = 2
            profile = (compile_profile or "").strip().lower()
            prev_skip = os.environ.get("OPENHAC_SKIP_LAYOUT")
            try:
                from openhac.compiler.kicad_artwork import attach_overlay_to_state

                attach_overlay_to_state(state)
                if profile == "preview":
                    os.environ["OPENHAC_SKIP_LAYOUT"] = "1"
                    state.skip_layout = True
                    state.export_schematic = True
                    state.kicad_sch_erc = False
                    state.schematic_signoff = False
                    state.lean_manifest = True
                    state.generate_bom = False
                    state.auto_route = False
                elif profile in ("preview_pcb", "preview-pcb"):
                    os.environ.pop("OPENHAC_SKIP_LAYOUT", None)
                    state.skip_layout = False
                    state.export_schematic = True
                    state.kicad_sch_erc = False
                    state.schematic_signoff = False
                    state.lean_manifest = True
                    state.generate_bom = False
                    state.auto_route = False
                elif profile == "logic":
                    os.environ["OPENHAC_SKIP_LAYOUT"] = "1"
                    state.skip_layout = True
                    state.lean_manifest = True
                    state.auto_route = False
                state.compile_profile = profile or (
                    "fabrication" if state.compile_goal == "fabrication" else "handoff"
                )
                if profile in ("preview_pcb", "preview-pcb"):
                    state.compile_profile = "preview_pcb"
                phases = phases_for_profile(profile)
                run_compile_loop(state, generate_phases=phases, max_attempts=max_attempts)
            finally:
                if profile in ("preview", "logic", "preview_pcb", "preview-pcb"):
                    if prev_skip is None:
                        os.environ.pop("OPENHAC_SKIP_LAYOUT", None)
                    else:
                        os.environ["OPENHAC_SKIP_LAYOUT"] = prev_skip
        except Exception as e:
            logger.error("COMPILER ABORTED DUE TO PHYSICS RULES OR PIPELINE ERROR: %s", e)
            raise
        finally:
            try:
                from openhac.core.base import clear_implicit_pin_events

                clear_implicit_pin_events()
            except Exception:
                pass
            restore_compile_goal_env(_goal_owned, _goal_prev)
            compile_context_reset(tok)

    def simulate(
        self,
        project_name: str = "simulation",
        *,
        allow_risky_part_lookups: bool = False,
        spice_analysis_lines: list[str] | None = None,
        spice_analysis_json_path: str | os.PathLike[str] | None = None,
        output_dir: str | os.PathLike[str] | None = None,
        run_ngspice: bool = False,
        ngspice_log_path: str | os.PathLike[str] | None = None,
        require_spice_models: bool = False,
        spice_signoff: bool = False,
        allow_behavioral_spice_models: bool = False,
        require_vendor_models: bool = False,
        run_model_benches: bool | None = None,
        spice_islands: list[str] | tuple[str, ...] | None = None,
    ):
        logger.info(f"Preparing to simulate analog hardware graph: {project_name}")

        from openhac.core.compile_context import OpenHaCCompileContext, compile_context_reset, compile_context_set
        from openhac.core.base import OpenHaCError

        qg = dict(getattr(self, "quality_gates", None) or {})
        signoff = bool(spice_signoff) or bool(getattr(self, "spice_signoff", False)) or bool(
            qg.get("spice_signoff")
        )
        if os.environ.get("OPENHAC_SPICE_SIGNOFF", "").strip().lower() in ("1", "true", "yes", "on"):
            signoff = True
        allow_beh = bool(allow_behavioral_spice_models) or bool(
            qg.get("allow_behavioral_spice_models")
        )
        if os.environ.get("OPENHAC_ALLOW_BEHAVIORAL_SPICE_MODELS", "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        ):
            allow_beh = True
        req_vendor = bool(require_vendor_models) or bool(qg.get("require_vendor_models"))
        if signoff:
            self.spice_signoff = True
            run_ngspice = True
            require_spice_models = True
        if run_model_benches is None:
            run_model_benches = signoff

        ctx = OpenHaCCompileContext(self, allow_risky_part_lookups=allow_risky_part_lookups)
        tok = compile_context_set(ctx)
        try:
            from openhac.compiler.spice_models import vendor_dir

            if req_vendor and vendor_dir() is None:
                raise OpenHaCError(
                    "SPS-034: --require-vendor-models set but OPENHAC_SPICE_VENDOR_DIR is unset."
                )
            from openhac.compiler.compile_pipeline import groom_board_metadata
            from openhac.compiler.rule_check import ensure_power_flags, run_erc

            # Same designators and net types as ``compile``, in the same order (groom, then
            # power flags): the deck's U1 is the board's U1.
            groom_board_metadata(self)
            ensure_power_flags(self)
            run_erc(self)
            from openhac.compiler.spice_gen import generate_spice, spice_circuit_parts

            analysis_lines = spice_analysis_lines
            if analysis_lines is None and spice_analysis_json_path is not None:
                from openhac.compiler.spice_analysis_config import (
                    load_spice_analysis_raw,
                    resolve_spice_analysis_from_mapping,
                )

                raw = load_spice_analysis_raw(Path(spice_analysis_json_path))
                al2, preset_name = resolve_spice_analysis_from_mapping(raw)
                if al2 is not None:
                    analysis_lines = al2
                else:
                    from openhac.compiler.spice_presets import preset_analysis_lines

                    assert preset_name is not None
                    analysis_lines = preset_analysis_lines(preset_name)

            rails = dict(getattr(self, "_spice_rails", None) or {})
            supplies = getattr(self, "declared_supply_voltages_v", None) or {}
            for k, v in supplies.items():
                rails.setdefault(str(k), float(v))
            probes = list(getattr(self, "_spice_probes", None) or [])

            cir_path = _artifact_path(project_name, ".cir", output_dir)
            island_names = self._expanded_spice_island_names(spice_islands)
            from openhac.compiler.spice_models import collect_spice_coverage

            coverage = collect_spice_coverage(
                list(spice_circuit_parts()[1]),
                island_names=island_names,
            )
            if require_spice_models and not signoff:
                from openhac.compiler.spice_gen import spice_model_coverage_summary

                s = spice_model_coverage_summary(
                    spice_circuit_parts()[0], island_names=island_names
                )
                need = int(s.get("parts_requiring_models", 0) or 0)
                have = int(s.get("parts_with_models", 0) or 0)
                if need > have:
                    raise ValueError(
                        f"SPICE model coverage gate failed: {have}/{need} model-required parts "
                        f"have Spice_Subckt annotations."
                    )
            audit: dict = {
                "schema": "openhac.spice_signoff_audit.v1",
                "project_name": project_name,
                "spice_signoff": signoff,
                "cir": cir_path,
                "allow_behavioral_spice_models": allow_beh,
                "spice_islands": sorted(island_names) if island_names else [],
                "coverage": coverage,
                "passed": True,
                "probes": [],
                "benches": [],
                "models": [],
            }

            def _write_signoff_audit(payload: dict) -> None:
                if not signoff:
                    return
                import json

                audit_path = Path(
                    _artifact_path(project_name, ".openhac-spice-signoff-audit.json", output_dir)
                )
                audit_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
                payload["audit_path"] = str(audit_path)

            try:
                generate_spice(
                    cir_path,
                    analysis_lines=analysis_lines,
                    signoff=signoff,
                    ground_net_names=list(getattr(self, "_spice_ground_nets", None) or []),
                    merge_hints=list(getattr(self, "_net_merge_hints", None) or []),
                    rails=rails,
                    probes=probes,
                    allow_behavioral=allow_beh,
                    require_rail_sources=signoff,
                    island_names=island_names,
                )
            except OpenHaCError as e:
                audit["passed"] = False
                audit["error"] = str(e)
                self._spice_signoff_audit = audit
                _write_signoff_audit(audit)
                raise

            if run_ngspice:
                from openhac.compiler.ngspice_runner import (
                    floating_nodes_in_netlist,
                    parse_ngspice_op_currents,
                    parse_ngspice_op_voltages,
                    run_ngspice_headless,
                )
                from openhac.compiler.spice_physics import assert_probe_window

                # SPS-058: sign-off refuses floating nodes. Handoff may be electrically
                # unsolvable by design (ICs without a model are left out, so e.g. a bus
                # termination floats): warn, record, and let ngspice solve the rest through a
                # 1 TOhm shunt on every node.
                cir_text = Path(cir_path).read_text(encoding="utf-8", errors="replace")
                floating = floating_nodes_in_netlist(cir_text)
                audit["floating_nodes"] = floating
                if floating and signoff:
                    raise OpenHaCError(
                        f"SPS-058: floating SPICE node(s) with no DC path to 0: {floating}"
                    )
                if floating:
                    logger.warning(
                        "SPS-058: floating SPICE node(s) with no DC path to 0: %s "
                        "(handoff: solving with .options rshunt=1e12; values on these nodes are not meaningful)",
                        floating,
                    )
                    lines = cir_text.splitlines()
                    at = next((i + 1 for i, ln in enumerate(lines) if ln.lower().startswith(".options")), 1)
                    lines.insert(at, ".options rshunt=1e12")
                    Path(cir_path).write_text("\n".join(lines) + "\n", encoding="utf-8")

                lp = ngspice_log_path
                if lp is None and output_dir is not None:
                    lp = _artifact_path(project_name, ".cir.ngspice.log", output_dir)
                log_path = run_ngspice_headless(cir_path, log_path=Path(lp) if lp is not None else None)
                audit["ngspice_log"] = log_path
                text = Path(log_path).read_text(encoding="utf-8", errors="replace")
                from openhac.compiler.ngspice_runner import op_did_not_converge

                bad = op_did_not_converge(text)
                if bad:
                    raise OpenHaCError(
                        f"SPS-062: ngspice operating point did not converge ({bad}); "
                        f"the printed node voltages are not a solution. See {log_path}."
                    )
                volts = parse_ngspice_op_voltages(text)
                audit["op_voltages"] = volts
                # SPS-061: feed currents/power into ElectricalContext consumers.
                currents = parse_ngspice_op_currents(text)
                audit["op_currents_a"] = currents
                audit["device_power_w"] = {}
                for pr in probes:
                    val = assert_probe_window(volts, str(pr["net"]), float(pr["vmin"]), float(pr["vmax"]))
                    audit["probes"].append({**pr, "value": val, "passed": True})
            if run_model_benches:
                from openhac.compiler.spice_models import (
                    lookup_registry,
                    record_from_part_fields,
                    spice_omit_reason,
                )
                from openhac.compiler.spice_physics import run_record_physics_checks

                work = Path(output_dir) if output_dir is not None else Path(cir_path).parent
                seen_keys: set[str] = set()
                audit.setdefault("skipped_benches", [])
                for part in spice_circuit_parts()[1]:
                    ref = str(getattr(part, "refdes", None) or getattr(part, "ref", "") or "")
                    if spice_omit_reason(part, ref, island_names=island_names):
                        continue
                    fields = getattr(part, "fields", None) or {}
                    rec = record_from_part_fields(part)
                    if rec is None or rec.kind not in ("vendor", "physics"):
                        gn = str(fields.get("Value") or getattr(part, "name", "") or "")
                        mpn = str(fields.get("MPN") or "")
                        rec = lookup_registry(generic_name=gn, mpn=mpn)
                    if rec is None or rec.kind not in ("vendor", "physics"):
                        continue
                    key = rec.mpn or rec.generic_name or rec.subckt
                    if key in seen_keys:
                        continue
                    seen_keys.add(key)
                    audit["models"].append(
                        {
                            "generic_name": rec.generic_name,
                            "mpn": rec.mpn,
                            "kind": rec.kind,
                            "include": rec.include,
                            "sha256": rec.sha256,
                            "pin_map_hash": rec.pin_map_hash(),
                        }
                    )
                    if rec.kind == "vendor" and vendor_dir() is None:
                        # SPS-053: missing vendor dir must fail sign-off; handoff audits the skip.
                        skip_rec = {
                            "generic_name": rec.generic_name,
                            "mpn": rec.mpn,
                            "kind": rec.kind,
                            "reason": "OPENHAC_SPICE_VENDOR_DIR unset",
                            "code": "SPS-053",
                            "skipped": True,
                        }
                        if signoff:
                            raise OpenHaCError(
                                f"SPS-053: vendor model {key!r} requires OPENHAC_SPICE_VENDOR_DIR "
                                "to run physics benches."
                            )
                        audit["skipped_benches"].append(skip_rec)
                        audit["benches"].append(skip_rec)
                        continue
                    audit["benches"].extend(run_record_physics_checks(rec, work_dir=work))
            self._spice_signoff_audit = audit
            _write_signoff_audit(audit)
        except Exception as e:
            logger.error("SIMULATION ABORTED DUE TO PHYSICS RULES!")
            raise e
        finally:
            compile_context_reset(tok)
