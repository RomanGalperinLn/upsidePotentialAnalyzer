"""CSV export (§13.3): one row per holding, full precision, provider + timestamps + status."""
from __future__ import annotations

import csv
import io

from spyglass.models import FundReport

COLUMNS = ["fund", "rank", "raw_symbol", "symbol", "name", "asset_class", "weight",
           "price", "quote_currency", "quote_as_of", "target_mean", "target_median",
           "target_high", "target_low", "n_analysts", "target_provider", "target_as_of",
           "upside_pct", "status", "flags"]


def to_csv(reports: list[FundReport]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for rep in reports:
        for i, r in enumerate(rep.rows, 1):
            h, q, t = r.holding, r.quote, r.target
            w.writerow({
                "fund": rep.fund_symbol, "rank": i,
                "raw_symbol": h.raw_symbol or "", "symbol": h.symbol or "",
                "name": h.name, "asset_class": h.asset_class, "weight": h.weight,
                "price": q.price if q else "", "quote_currency": q.currency if q else "",
                "quote_as_of": q.as_of.isoformat() if q else "",
                "target_mean": t.mean if t else "",
                "target_median": t.median if (t and t.median is not None) else "",
                "target_high": t.high if (t and t.high is not None) else "",
                "target_low": t.low if (t and t.low is not None) else "",
                "n_analysts": t.n_analysts if (t and t.n_analysts is not None) else "",
                "target_provider": t.provider if t else "",
                "target_as_of": t.as_of.isoformat() if t else "",
                "upside_pct": r.upside_pct if r.upside_pct is not None else "",
                "status": r.status, "flags": ";".join(r.flags),
            })
    return buf.getvalue()


def write_csv(reports: list[FundReport], path) -> None:
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_csv(reports))
