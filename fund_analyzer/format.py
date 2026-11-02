"""Single source of truth for how a number becomes text (§2.4).

Before this module the same four helpers (``_pct``/``_num``/``_mult``/``_money``)
were copy-pasted into ``stock_sections``, ``stock_eval``, ``stock_checklist`` and
``report.stock_builder``. The copies had drifted: the checklist's money helper
lacked the trillions branch, so a $3.28T market cap rendered ``$3280.00B`` there
and ``$3.28T`` three lines above it in the same report.

The conventions, fixed per *metric type* rather than per magnitude:

======================  ===================  ==============================
kind                    example              rule
======================  ===================  ==============================
:func:`pct`             ``24.7%``            1 decimal
:func:`pct` (signed)    ``+4.2%`` ``−1.8%``  explicit sign, typographic minus
:func:`price`           ``$96.09`` ``$151.20``  always 2 decimals — a price
                                             column must align on its point
:func:`money`           ``$3.28T`` ``$1,234``   compact, for aggregates only
:func:`mult`            ``29.8×``            1 decimal + the × sign
:func:`num`             ``1.87``             2 decimals
:func:`count`           ``61.0K`` ``6.80M``  compact integers
:func:`score`           ``+0.45`` ``−0.13``  sub-scores, 2 decimals
======================  ===================  ==============================

Two rules apply everywhere:

* **Missing is :data:`NA`, never zero.** A value the app does not have renders
  ``n/a`` — the app never substitutes 0 for "unknown".
* **Negatives use the typographic minus** U+2212, matching the prose in
  ``glossary``/``core`` ("on a −1 to +1 scale"). An ASCII hyphen next to a
  U+2212 in the same document reads as two different numbers.

Everything here is pure and total: any input that is not a finite real number
returns :data:`NA` rather than raising.
"""

from __future__ import annotations

import math
from typing import Any

#: What a missing value renders as. Never "0", never an empty cell.
NA = "n/a"

#: U+2212 MINUS SIGN — the typographic minus used for every rendered negative.
MINUS = "−"

#: Canonical display names for the sector keys providers hand back in assorted
#: casings (``consumer_cyclical``, ``financial-services``, ``REALESTATE`` …). The
#: ONE mapper used everywhere a sector is shown, so no raw identifier leaks into a
#: chart or table (§D7). Keys are normalized to lowercase-underscore first.
_SECTOR_DISPLAY: dict[str, str] = {
    "technology": "Technology",
    "information_technology": "Information Technology",
    "financial_services": "Financial Services",
    "financials": "Financials",
    "financial": "Financial Services",
    "consumer_cyclical": "Consumer Cyclical",
    "consumer_discretionary": "Consumer Discretionary",
    "consumer_defensive": "Consumer Defensive",
    "consumer_staples": "Consumer Staples",
    "communication_services": "Communication Services",
    "communications": "Communication Services",
    "basic_materials": "Basic Materials",
    "materials": "Materials",
    "real_estate": "Real Estate",
    "realestate": "Real Estate",
    "healthcare": "Healthcare",
    "health_care": "Healthcare",
    "industrials": "Industrials",
    "energy": "Energy",
    "utilities": "Utilities",
    "unknown": "Unknown",
    "other": "Other",
    "cash": "Cash",
}


def display_sector(raw: Any) -> str:
    """A provider sector identifier → a clean display name (§D7).

    ``consumer_cyclical`` → ``Consumer Cyclical``; ``REAL_ESTATE`` → ``Real
    Estate``. Falls back to a Title-Cased form for any key not in the table, so
    an unmapped-but-clean label still never renders as ``snake_case``.
    """
    if raw is None:
        return "Unknown"
    key = str(raw).strip().lower().replace("-", "_").replace(" ", "_")
    key = "_".join(p for p in key.split("_") if p)   # collapse repeats
    if not key:
        return "Unknown"
    if key in _SECTOR_DISPLAY:
        return _SECTOR_DISPLAY[key]
    return " ".join(word.capitalize() for word in key.split("_"))


__all__ = [
    "NA", "MINUS", "is_missing", "pct", "num", "mult", "money", "price",
    "display_sector",
    "count", "score", "ordinal", "signed_points",
]


def _finite(value: Any) -> float | None:
    """``value`` as a finite float, or None. Booleans are not numbers here."""
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def is_missing(value: Any) -> bool:
    """True when ``value`` would render as :data:`NA`."""
    return _finite(value) is None


def _minus(text: str) -> str:
    """Swap a leading ASCII hyphen for the typographic minus."""
    return MINUS + text[1:] if text.startswith("-") else text


def pct(value: Any, places: int = 1, signed: bool = False) -> str:
    """A fraction as a percent — ``0.247`` → ``24.7%``, signed → ``+4.2%``."""
    number = _finite(value)
    if number is None:
        return NA
    return _minus(f"{number * 100.0:{'+' if signed else ''}.{places}f}%")


def num(value: Any, places: int = 2) -> str:
    """A plain ratio — ``1.87``. Used for debt/equity, current ratio, R², beta."""
    number = _finite(value)
    if number is None:
        return NA
    return _minus(f"{number:.{places}f}")


def mult(value: Any, places: int = 1) -> str:
    """A valuation multiple — ``29.8×``."""
    number = _finite(value)
    if number is None:
        return NA
    return _minus(f"{number:.{places}f}×")


def _signed(number: float, body: str) -> str:
    """Prefix a rendered magnitude with the minus, OUTSIDE the currency symbol.

    ``−$5.70M``, not ``$-5.70M`` — the sign belongs to the quantity, not to the
    dollars, and interposing it between ``$`` and the digits reads as a typo.
    """
    return (MINUS if number < 0 else "") + body


def money(value: Any) -> str:
    """A monetary *aggregate*, compacted — ``$3.28T``, ``$1.18B``, ``$1,234``.

    For market cap, enterprise value, net insider flow: magnitudes that span
    orders of magnitude and are read for scale, not precision. Share prices use
    :func:`price` instead, which never compacts and never drops its decimals.
    """
    number = _finite(value)
    if number is None:
        return NA
    magnitude = abs(number)
    if magnitude >= 1e12:
        return _signed(number, f"${magnitude / 1e12:.2f}T")
    if magnitude >= 1e9:
        return _signed(number, f"${magnitude / 1e9:.2f}B")
    if magnitude >= 1e6:
        return _signed(number, f"${magnitude / 1e6:.2f}M")
    return _signed(number, f"${magnitude:,.0f}")


def price(value: Any) -> str:
    """A share price or price target — ``$96.09``, ``$1,234.56``.

    Always two decimals: a column mixing ``$96.09`` and ``$151`` cannot align on
    the decimal point, which was the visible defect this replaces.
    """
    number = _finite(value)
    if number is None:
        return NA
    return _signed(number, f"${abs(number):,.2f}")


def count(value: Any) -> str:
    """A share/volume count, compacted — ``61.0K``, ``6.80M``, ``1.53B``."""
    number = _finite(value)
    if number is None:
        return NA
    magnitude = abs(number)
    if magnitude >= 1e9:
        return _signed(number, f"{magnitude / 1e9:.2f}B")
    if magnitude >= 1e6:
        return _signed(number, f"{magnitude / 1e6:.2f}M")
    if magnitude >= 1e3:
        return _signed(number, f"{magnitude / 1e3:.1f}K")
    return _signed(number, f"{magnitude:,.0f}")


def score(value: Any, places: int = 2) -> str:
    """A −1..+1 sub-score, always signed — ``+0.45``, ``−0.13``."""
    number = _finite(value)
    if number is None:
        return NA
    return _minus(f"{number:+.{places}f}")


def signed_points(value: Any, places: int = 0) -> str:
    """A signed change in percentage points — ``+8 points``-style callers."""
    number = _finite(value)
    if number is None:
        return NA
    return _minus(f"{number:+.{places}f}")


_ORDINAL_SUFFIX = {1: "st", 2: "nd", 3: "rd"}


def ordinal(value: Any) -> str:
    """``1`` → ``1st``, ``42`` → ``42nd``, ``13`` → ``13th``."""
    number = _finite(value)
    if number is None:
        return NA
    n = int(number)
    if 10 <= abs(n) % 100 <= 20:
        return f"{n}th"
    return f"{n}{_ORDINAL_SUFFIX.get(abs(n) % 10, 'th')}"
