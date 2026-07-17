"""§7 quirks — every rule unit-tested."""
import pytest

from spyglass.resolve import QUIRKS, classify_asset, normalize


@pytest.mark.parametrize("raw,expected", list(QUIRKS.items()))
def test_every_quirk_entry(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("BRK.B", "BRK-B"),            # share-class dot -> dash
    ("HEI.A", "HEI-A"),
    ("X.C", "X-C"),                # recognized class letters convert
    ("AZN.L", "AZN.L"),            # London listing — NOT a share class (live VXUS bug)
    ("7203.T", "7203.T"),          # Tokyo
    ("SHOP.V", "SHOP.V"),          # TSX-V
    ("BMW.F", "BMW.F"),            # Frankfurt
    ("2330.TW", "2330.TW"),        # foreign listings pass through untouched
    ("0700.HK", "0700.HK"),
    ("NESN.SW", "NESN.SW"),
    ("ASML.AS", "ASML.AS"),
    ("005930.KS", "005930.KS"),
    ("GOOGL", "GOOGL"),            # dual classes are separate rows — no merging
    ("GOOG", "GOOG"),
    ("brk.b", "BRK-B"),            # case-insensitive input
    ("  AAPL ", "AAPL"),           # whitespace tolerated
    ("BRK-B", "BRK-B"),            # already-Yahoo symbols unchanged
    ("ES=F", "ES=F"),              # futures notation is Yahoo-valid (classified later)
])
def test_normalize_rules(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   ", "not a symbol!!", "TOOLONGSYMBOL12345XYZ"])
def test_unresolvable(raw):
    assert normalize(raw) is None


@pytest.mark.parametrize("sym,name,expected", [
    ("AAPL", "Apple Inc", "equity"),
    ("2330.TW", "Taiwan Semiconductor", "equity"),
    ("BRK.B", "Berkshire Hathaway B", "equity"),
    ("", "US Dollar", "cash"),
    ("CASH", "Cash & Equivalents", "cash"),
    ("USD", "", "cash"),
    ("XX0123456", "Something 4.25% Note 2031", "bond"),
    ("912828ZT7", "US Treasury", "bond"),
    ("ES=F", "E-mini S&P 500 Future", "derivative"),
])
def test_classify_asset(sym, name, expected):
    assert classify_asset(sym, name) == expected
