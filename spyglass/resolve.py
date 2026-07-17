"""Symbol resolution (§7): fund-reported symbols -> Yahoo quote symbols.

Rules, in order:
1. Explicit quirks table (data-driven; additions are one-line changes).
2. US share-class dots: ``X.Y`` with a SINGLE-letter suffix -> ``X-Y``
   (BRK.B -> BRK-B). A dot-suffix of length >= 2 is an exchange suffix
   (2330.TW, ASML.AS) and passes through untouched.
3. Everything else passes through unchanged. We NEVER auto-swap listings
   (no ADR substitution); user-provided aliases (phase 3) are opt-in and flagged.
"""
from __future__ import annotations

import re

# Explicit, data-driven quirks. Keys are raw fund-reported symbols.
# The share-class rule below covers the dot forms generically; entries here are
# for symbols the general rules cannot derive.
QUIRKS: dict[str, str] = {
    "BRK.B": "BRK-B",
    "BRK.A": "BRK-A",
    "BF.B": "BF-B",
    "BF.A": "BF-A",
    "HEI.A": "HEI-A",
    "LEN.B": "LEN-B",
    "PBR.A": "PBR-A",
    "STZ.B": "STZ-B",
}

# X.Y with Y a single letter is AMBIGUOUS: BRK.B is a US share class, but AZN.L
# is a London listing (found live on VXUS). Only recognized CLASS letters convert;
# single-letter EXCHANGE suffixes (L=LSE, T=Tokyo, V=TSXV, F=Frankfurt, ...) pass
# through. The two sets do not overlap today; new class letters go in QUIRKS.
_CLASS_LETTERS = {"A", "B", "C", "K"}
_SHARE_CLASS = re.compile(r"^([A-Z0-9]{1,6})\.([A-Z])$")      # X.Y, Y single letter
_PLAUSIBLE = re.compile(r"^[A-Z0-9][A-Z0-9.\-=^]{0,14}$")     # anything Yahoo-shaped

_CASH_TOKENS = {"CASH", "USD", "US DOLLAR", "US DOLLARS", "CASH&OTHER",
                "CASH & OTHER", "CASH AND EQUIVALENTS", ""}


def normalize(raw: str | None) -> str | None:
    """Fund-reported symbol -> Yahoo symbol, or None if unresolvable."""
    if raw is None:
        return None
    sym = raw.strip().upper()
    if not sym:
        return None
    if sym in QUIRKS:
        return QUIRKS[sym]
    m = _SHARE_CLASS.match(sym)
    if m and m.group(2) in _CLASS_LETTERS:
        return f"{m.group(1)}-{m.group(2)}"
    if _PLAUSIBLE.match(sym):
        return sym
    return None


def classify_asset(raw_symbol: str | None, name: str) -> str:
    """Heuristic asset class (§6.5). Only 'equity' rows proceed to targets."""
    sym = (raw_symbol or "").strip().upper()
    label = f"{sym} {name}".upper()
    if sym in _CASH_TOKENS or "CASH" in label.split() or "MONEY MARKET" in label:
        return "cash"
    if sym.endswith("=F") or "FUTURE" in label:
        return "derivative"
    # CUSIP-ish: 8-9 chars, alphanumeric with digits, no dots/dashes -> likely bond line
    if re.fullmatch(r"[A-Z0-9]{8,9}", sym) and any(c.isdigit() for c in sym) \
            and not re.fullmatch(r"[A-Z]+\d?", sym):
        return "bond"
    if "BOND" in label or " NOTE " in f" {label} " or "TREASURY" in label:
        return "bond"
    if normalize(sym) is not None:
        return "equity"
    return "other"
