"""Record JLC supplier rows for unsourced MPNs into openhac/database/supplier_snapshot.json.

Offline builds (the benchmark, CI, ``--production``) cannot search JLC, so sourcing consults
this versioned snapshot between the catalog and a live search (L4-PRT-007). Run it online after
a compile or benchmark run:

    python scripts/refresh_supplier_snapshot.py bench-out/          # MPNs from sourcing reports
    python scripts/refresh_supplier_snapshot.py --mpn BMP280 24LC256

Each entry keeps the exact and ordering-variant rows JLC returned (code, MPN, maker, package,
stock, basic) and the date checked; an MPN JLC does not carry is recorded with no rows, so offline
builds report it instead of guessing. Sourcing still applies its package and stock checks.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SNAPSHOT = ROOT / "openhac" / "database" / "supplier_snapshot.json"
_NOTE_MPN = re.compile(r"^MPN (\S+) not in the catalog")


def values_from_reports(paths: list[Path]) -> list[str]:
    """Generic-passive keys (``C:1e-06:0603``) still unsourced in the reports."""
    out: list[str] = []
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.openhac-sourcing.json"))
        for f in files:
            for p in json.loads(f.read_text()).get("parts") or []:
                key = p.get("query_value") or ""
                if key and not p.get("code") and key not in out:
                    out.append(key)
    return out


def mpns_from_reports(paths: list[Path]) -> list[str]:
    out: list[str] = []
    for root in paths:
        files = [root] if root.is_file() else sorted(root.rglob("*.openhac-sourcing.json"))
        for f in files:
            for p in json.loads(f.read_text()).get("parts") or []:
                if p.get("code"):
                    continue
                mpn = p.get("query_mpn") or ""
                if not mpn:
                    m = _NOTE_MPN.match(str(p.get("note") or ""))
                    mpn = m.group(1) if m else ""
                if mpn and mpn not in out:
                    out.append(mpn)
    return out


def main(argv: list[str] | None = None) -> int:
    from openhac.compiler.sourcing import _jlc_by_mpn, _jlc_passives, _norm_mpn

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("reports", nargs="*", type=Path, help="compile / benchmark output dirs or sourcing JSON files")
    ap.add_argument("--mpn", nargs="*", default=[], help="MPNs to look up directly")
    args = ap.parse_args(argv)
    mpns = list(dict.fromkeys([*args.mpn, *mpns_from_reports(args.reports)]))
    values = values_from_reports(args.reports)
    if not mpns and not values:
        print("nothing to look up")
        return 0
    data = json.loads(SNAPSHOT.read_text()) if SNAPSHOT.is_file() else {}
    data.setdefault("schema", "openhac.supplier_snapshot.v1")
    data["source"] = "JLCPCB PCBA parts search (exact MPN and ordering variants)"
    entries = data.setdefault("entries", {})
    today = dt.date.today().isoformat()
    for mpn in mpns:
        try:
            rows = _jlc_by_mpn(mpn)
        except Exception as e:  # noqa: BLE001 - report and keep going
            print(f"  {mpn}: lookup failed ({e}); not recorded")
            continue
        entries[_norm_mpn(mpn)] = {"query": mpn, "checked": today, "rows": rows}
        best = ", ".join(f"{r['code']} {r['mpn']} {r['package']} ({r['stock']})" for r in rows[:3]) or "none"
        print(f"  {mpn}: {len(rows)} row(s): {best}")
    for key in values:
        kind, val, size = key.split(":")
        try:
            rows = _jlc_passives(kind, float(val), size)
        except Exception as e:  # noqa: BLE001
            print(f"  {key}: lookup failed ({e}); not recorded")
            continue
        entries[key] = {"query": key, "checked": today, "rows": rows}
        print(f"  {key}: {len(rows)} row(s)")
    data["entries"] = dict(sorted(entries.items()))
    SNAPSHOT.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {SNAPSHOT.relative_to(ROOT)} ({len(entries)} MPNs)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
