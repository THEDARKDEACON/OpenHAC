"""Check every catalog LCSC code against JLC and quarantine the rows JLC contradicts (L4-PRT-001).

The bundled catalog maps MPNs to LCSC codes, and some mappings are wrong (C14663 listed as
Samsung CL10B104KB8NNNC when JLC lists it as Yageo CC0603KRX7R9BB104; a 120 R terminator mapped
to a 220 k part). Online, sourcing already re-checks a code before using it; offline it cannot,
so this audit records the contradictions in ``openhac/database/catalog_quarantine.json`` (tracked
in git), and sourcing never uses a quarantined (code, MPN) pair.

    python scripts/audit_catalog_codes.py            # needs network; ~1 lookup per second
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
QUARANTINE = ROOT / "openhac" / "database" / "catalog_quarantine.json"


def main() -> int:
    from openhac.compiler.sourcing import _catalog, _jlc_info, _norm_mpn

    rows = _catalog(include_quarantined=True)  # audit every row, not only the ones still trusted
    codes: dict[str, list[dict]] = {}
    for r in rows:
        codes.setdefault(str(r["supplier_sku"]).strip(), []).append(r)
    bad: dict[str, dict] = {}
    unknown: list[str] = []
    checked = 0
    for code, recs in sorted(codes.items()):
        info = _jlc_info(code)
        checked += 1
        if info is None or not getattr(info, "mpn", ""):
            unknown.append(code)
            continue
        listed = str(info.mpn)
        for r in recs:
            if _norm_mpn(r.get("mpn")) != _norm_mpn(listed):
                bad.setdefault(code, {"jlc_mpn": listed, "jlc_package": str(getattr(info, "package", "") or ""),
                                      "catalog_mpns": []})["catalog_mpns"].append(str(r.get("mpn") or ""))
        if checked % 50 == 0:
            print(f"  {checked}/{len(codes)} codes checked, {len(bad)} contradicted")
    data = {
        "schema": "openhac.catalog_quarantine.v1",
        "checked": dt.date.today().isoformat(),
        "codes_checked": checked,
        "codes_unknown_to_jlc": unknown,
        "quarantined": dict(sorted(bad.items())),
    }
    QUARANTINE.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    n_rows = sum(len(v["catalog_mpns"]) for v in bad.values())
    print(f"{checked} codes checked: {len(bad)} code(s) / {n_rows} row(s) contradicted by JLC, "
          f"{len(unknown)} not found; wrote {QUARANTINE.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
