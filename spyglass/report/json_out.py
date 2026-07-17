"""JSON export (§13.3): serialized FundReport list, full precision, schema in README."""
from __future__ import annotations

import json

from spyglass.cache import to_jsonable
from spyglass.models import FundReport

SCHEMA_VERSION = 1


def to_json(reports: list[FundReport]) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "disclaimer": ("Upside = distance to analyst consensus targets; NOT expected "
                       "return. Coverage is partial; weighted figures are renormalized "
                       "over covered weight only. Not investment advice."),
        "funds": [to_jsonable(r) for r in reports],
    }
    return json.dumps(payload, indent=2, allow_nan=False)


def write_json(reports: list[FundReport], path) -> None:
    from pathlib import Path
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(to_json(reports))
