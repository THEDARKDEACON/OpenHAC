"""The env-var registry must match what the code reads, so the CLI typo warning is trustworthy."""

from __future__ import annotations

import re
from pathlib import Path

from openhac.core.env_registry import KNOWN_ENV_PREFIXES, KNOWN_ENV_VARS, unknown_openhac_env

_PKG = Path(__file__).resolve().parents[1] / "openhac"
_NAME = re.compile(r"OPENHAC_[A-Z0-9_]+")


def _names_in_source() -> set[str]:
    names: set[str] = set()
    for path in _PKG.rglob("*.py"):
        if path.name == "env_registry.py":
            continue
        names.update(_NAME.findall(path.read_text(encoding="utf-8")))
    return names


def test_registry_matches_source():
    found = _names_in_source()
    full = {n for n in found if not n.endswith("_")}
    prefixes = {n for n in found if n.endswith("_")}
    assert full - KNOWN_ENV_VARS == set(), "code reads variables missing from env_registry"
    assert KNOWN_ENV_VARS - full == set(), "env_registry lists variables nothing reads"
    assert prefixes == set(KNOWN_ENV_PREFIXES)


def test_unknown_vars_are_reported():
    env = {"OPENHAC_NO_NETWORK": "1", "OPENHAC_NO_NETWROK": "1", "OPENHAC_FREEROUTING_JAR_X": "1", "PATH": "/x"}
    assert unknown_openhac_env(env) == ["OPENHAC_NO_NETWROK"]
