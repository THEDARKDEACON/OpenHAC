"""
Shared pytest fixtures for the OpenHaC test suite.

Provides isolated database instances and SKiDL circuit teardown
to prevent test pollution.
"""

import os
import sqlite3

import pytest

from openhac.core.dotenv_load import apply_kicad_env_aliases

apply_kicad_env_aliases()

@pytest.fixture(scope="session")
def _hermetic_catalog_path(tmp_path_factory):
    """One empty catalog for the whole run, as in CI.

    Without this, unit tests fell back to the developer's ``openhac/database/openhac.db``
    and passed or failed depending on whatever that machine had cached.
    """
    return str(tmp_path_factory.mktemp("catalog") / "openhac.db")


def pytest_collection_modifyitems(config, items):
    """Skip ``@pytest.mark.network`` tests unless OPENHAC_TEST_NETWORK=1."""
    if os.environ.get("OPENHAC_TEST_NETWORK") == "1":
        return
    skip = pytest.mark.skip(reason="live part-API test; set OPENHAC_TEST_NETWORK=1 to run")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _isolate_machine_openhac_env(request, monkeypatch, _hermetic_catalog_path):
    """CODE-002: unit tests do not inherit machine OPENHAC_*, repo .env, or the local catalog."""
    for key in list(os.environ):
        if key.startswith("OPENHAC_"):
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("OPENHAC_DB_PATH", _hermetic_catalog_path)
    # Offline by default (CI sets OPENHAC_NO_NETWORK=1, but the loop above used to strip it,
    # so the suite queried live part APIs). Tests of the network policy delenv this.
    if request.node.get_closest_marker("network") is None:
        monkeypatch.setenv("OPENHAC_NO_NETWORK", "1")
    # The router is chosen per test: a pcbroute in ~/.cache/openhac must not take over tests
    # written against FreeRouting. pcbroute tests set OPENHAC_ROUTER=pcbroute themselves.
    monkeypatch.setenv("OPENHAC_ROUTER", "freerouting")
    yield
    from openhac.core.base import Component, _SharedCatalogDb

    Component.db = _SharedCatalogDb()


_LEGACY_SKIDL_SHEET_TESTS = {
    "test_schematic_gen.py",
    "test_schematic_layout.py",
    "test_kicad_sym_pinpos.py",
    "test_architecture_roadmap.py",
    "test_sch001_golden_connectivity_graph.py",
    "test_sch002_multisheet_export.py",
    "test_generated_symbol_lib.py",
    "test_spice_gen.py",
    "test_sso_schematic.py",
    "test_schematic_hierarchy_pins.py",
    "test_audit_gates.py",
    "test_sso_no_hardcoded_graphics.py",
    "test_sps_spice_signoff.py",
    "test_hierarchical_schematic.py",
}


@pytest.fixture(autouse=True)
def _legacy_skidl_for_skidl_sheet_tests(request, monkeypatch):
    """SKiDL Part/Net sheet tests opt into OPENHAC_LEGACY_SKIDL (FAB-004)."""
    fn = os.path.basename(str(getattr(request, "fspath", "") or ""))
    if fn in _LEGACY_SKIDL_SHEET_TESTS:
        monkeypatch.setenv("OPENHAC_LEGACY_SKIDL", "1")


@pytest.fixture()
def tmp_db(tmp_path):
    """Create an isolated SQLite database with the OpenHaC schema applied.

    Returns (db_path, DatabaseManager) so tests can inspect the raw file
    *and* use the ORM.
    """
    db_path = str(tmp_path / "test_openhac.db")
    schema_path = os.path.join(
        os.path.dirname(__file__), "..", "openhac", "database", "schema.sql"
    )

    # Apply schema manually so we control the path
    with sqlite3.connect(db_path) as conn:
        with open(schema_path) as f:
            conn.executescript(f.read())

    from openhac.database.db_manager import DatabaseManager
    dm = DatabaseManager(db_path=db_path)
    return db_path, dm


@pytest.fixture()
def sample_component_data():
    """Return a minimal valid component dict for insertion."""
    return {
        "generic_name": "R_10k_0805",
        "kicad_symbol": "Device:R",
        "kicad_footprint": "Resistor_SMD:R_0805_2012Metric",
        "manufacturer": "Yageo",
        "mpn": "RC0805FR-0710KL",
        "supplier_sku": "C17513",
        "description": "10k 1% 0805",
        "category": "Resistor",
        "jlc_class": "Extended",
        "pinout_json": '[{"num": "1", "name": "~", "type": "passive"}, {"num": "2", "name": "~", "type": "passive"}]'
    }


def pytest_configure(config):
    """SKiDL opens ``<script>.erc`` / ``<script>.log`` in the working directory when imported
    (``__main__``, ``conftest``, ... under pytest). Import it once from a scratch directory and
    turn its file logging off, so test runs leave nothing in the repository."""
    import tempfile

    cwd = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="openhac_skidl_") as tmp:
        os.chdir(tmp)
        try:
            import skidl.logger as _skidl_logger

            _skidl_logger.stop_log_file_output()
        except Exception:
            pass
        finally:
            os.chdir(cwd)


@pytest.fixture(autouse=True)
def _reset_skidl_circuit():
    """Reset the SKiDL default circuit between tests.

    SKiDL accumulates parts/nets into a global circuit object.
    Without reset, tests bleed state into each other.

    Also resets the native OpenHaC core circuit which tracks Component parts.
    """
    def _do_reset():
        try:
            import skidl
            skidl.reset()
        except Exception:
            pass
        try:
            from openhac.core.base import Component

            Component.allow_risky_part_lookups = False
            Component.require_kicad_symbols = False
            Component.strict_jit_lookups = False
        except Exception:
            pass
        # Reset the native OpenHaC core circuit so Component parts don't bleed across tests.
        try:
            from openhac.core.circuit import reset_default_circuit
            reset_default_circuit()
        except Exception:
            pass

    _do_reset()
    yield
    _do_reset()
