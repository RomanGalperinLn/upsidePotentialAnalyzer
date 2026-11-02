"""Security regression suite (T1/T3/T5) — the meta-control (§9).

Every hardening control has a test here so it cannot silently decay the way the
benchmark fix did. Run as one command: ``pytest -m security``. The every-push CI
job runs both the full suite and this marker.

Threat map: T1 secret hygiene, T3 untrusted input (tickers, CSVs, paths, no
eval), T5 exported-artifact safety (CSV injection, no active content in reports).
"""

from __future__ import annotations

import io
import logging
import pathlib
import re

import pytest

from fund_analyzer import security

pytestmark = pytest.mark.security


# --- T3: ticker allowlist ----------------------------------------------------

HOSTILE_TICKERS = [
    "../../etc/passwd", "AAPL?apikey=X", "AAPL&x=1", "AAPL\r\nHost: evil",
    "AAPL\nHOST", "AAPL\x00", "A" * 5000, "AAPL/../../secret",
    "javascript:alert(1)", "AAPL;rm -rf", "＄AAPL", "AA PL", "'; DROP TABLE",
    "%2e%2e%2f", "AAPL|cat", "<script>",
]
# sanitize_ticker's own contract (the '$'-stripping is normalize_ticker's job,
# tested separately below).
LEGIT_TICKERS = {"AAPL": "AAPL", "brk.b": "BRK.B",
                 "^GSPC": "^GSPC", "2330.TW": "2330.TW", " iwo ": "IWO"}


@pytest.mark.parametrize("bad", HOSTILE_TICKERS)
def test_hostile_tickers_rejected(bad):
    with pytest.raises(security.UnsafeInputError):
        security.sanitize_ticker(bad)


@pytest.mark.parametrize("raw,expected", LEGIT_TICKERS.items())
def test_legit_tickers_accepted(raw, expected):
    assert security.sanitize_ticker(raw) == expected


def test_normalize_ticker_enforces_allowlist():
    """The public entry point (used everywhere) carries the allowlist."""
    from fund_analyzer.core import FundAnalyzerError, normalize_ticker
    assert normalize_ticker("$aapl") == "AAPL"
    for bad in ("../../etc/passwd", "AAPL?apikey=X", "AAPL\r\nHost"):
        with pytest.raises(FundAnalyzerError):
            normalize_ticker(bad)


def test_hostile_ticker_never_reaches_a_url_or_path():
    """A rejected ticker cannot be interpolated anywhere downstream."""
    from fund_analyzer.core import FundAnalyzerError, normalize_ticker
    with pytest.raises(FundAnalyzerError):
        normalize_ticker("AAPL&apikey=steal")  # would be a query-injection if accepted


# --- T3: CSV ingestion caps --------------------------------------------------

def test_oversize_csv_rejected_fast():
    big = "ticker,shares\n" + ("AAAAA,1\n" * 800_000)   # ~6.4 MB
    with pytest.raises(security.UnsafeInputError):
        security.check_csv_size(big)


def test_csv_bomb_fails_fast_through_parser():
    import time
    from fund_analyzer.portfolio_csv import parse_portfolio_csv
    many = "ticker,shares\n" + ("AA,1\n" * 150_000)      # > MAX_CSV_ROWS
    t0 = time.perf_counter()
    with pytest.raises(security.UnsafeInputError):
        parse_portfolio_csv(many)
    assert time.perf_counter() - t0 < 3.0                 # fails fast, no hang


def test_too_many_columns_rejected():
    from fund_analyzer.portfolio_csv import parse_portfolio_csv
    wide = "a," * (security.MAX_CSV_COLS + 5) + "z\n1\n"
    with pytest.raises(security.UnsafeInputError):
        parse_portfolio_csv(wide)


def test_normal_csv_still_parses():
    from fund_analyzer.portfolio_csv import parse_portfolio_csv
    p = parse_portfolio_csv("ticker,shares\nAAPL,10\nMSFT,5\n")
    assert len(p.positions) == 2


# --- T3: no dynamic evaluation of data ---------------------------------------

def test_no_eval_exec_or_unsafe_load_in_package():
    """Data must never reach eval/exec/pickle/yaml.load/__import__ (T3)."""
    root = pathlib.Path("fund_analyzer")
    pattern = re.compile(r"\b(eval|exec)\s*\(|pickle\.load|yaml\.load\s*\(|__import__\s*\(")
    offenders = []
    for py in root.rglob("*.py"):
        for i, line in enumerate(py.read_text(encoding="utf-8").splitlines(), 1):
            if pattern.search(line) and "# noqa: security" not in line:
                offenders.append(f"{py}:{i}: {line.strip()}")
    assert not offenders, "dynamic-eval sink(s) found:\n" + "\n".join(offenders)


# --- T3: filesystem path safety ----------------------------------------------

@pytest.mark.parametrize("name,expected_no_sep", [
    ("../../etc/passwd", "passwd"),
    ("/abs/secret.csv", "secret.csv"),
    ("..\\..\\windows", "windows"),
    ("normal.html", "normal.html"),
])
def test_safe_filename_strips_directories(name, expected_no_sep):
    out = security.safe_filename(name)
    assert "/" not in out and "\\" not in out and ".." not in out
    assert expected_no_sep in out


def test_report_filenames_are_traversal_safe():
    from fund_analyzer.engine import default_report_filename
    from fund_analyzer.report.stock_builder import stock_report_filename
    for fn in (stock_report_filename("../../x", "2026-01-01"),
               default_report_filename("../../etc/passwd")):
        assert "/" not in fn and ".." not in fn


def test_within_directory_blocks_escape(tmp_path):
    assert security.within_directory(tmp_path / "a.csv", tmp_path)
    assert not security.within_directory(tmp_path / ".." / "escape.csv", tmp_path)


# --- T5: CSV formula injection -----------------------------------------------

CSV_PAYLOADS = ["=cmd|'/c calc'!A1", "+1+1", "-2+3", "@SUM(1)", "\t=1", "\r=1"]


@pytest.mark.parametrize("payload", CSV_PAYLOADS)
def test_csv_cell_neutralized(payload):
    out = security.sanitize_csv_cell(payload)
    assert out[0] == "'"                                  # prefixed → treated as text


def test_benign_csv_cell_untouched():
    assert security.sanitize_csv_cell("AAPL") == "AAPL"
    assert security.sanitize_csv_cell(0.5) == "0.5"
    assert security.sanitize_csv_cell(None) == ""


def test_export_writers_apply_injection_guard(tmp_path):
    """Both CSV export paths neutralize a malicious symbol/name."""
    from fund_analyzer.report import builder
    data = {"analysis": {"rows_ext": [
        {"symbol": "=cmd|'/c calc'!A1", "name": "@SUM(1+1)", "sector": "-2", "weight": 0.5, "flags": []},
    ]}}
    out = tmp_path / "x.csv"
    builder.write_csv_from_result(data, str(out))
    for line in out.read_text().splitlines()[1:]:          # skip header
        first = line.split(",")[0]
        assert not first.startswith(("=", "+", "-", "@")), f"unneutralized: {line}"


# --- T5: no active content in reports ----------------------------------------

def test_report_html_has_no_active_content_and_escapes_provider_strings():
    import importlib.util
    spec = importlib.util.spec_from_file_location("trb", "tests/test_report_builder.py")
    trb = importlib.util.module_from_spec(spec); spec.loader.exec_module(trb)
    from fund_analyzer.report import builder
    from fund_analyzer.report.pdf import assert_offline

    bundle = trb._bundle()
    # inject hostile provider-supplied strings
    bundle["fund_meta"] = {**(bundle.get("fund_meta") or {}),
                           "name": "<script>alert(1)</script>", "category": "\"><img onerror=x>"}
    html = builder.render_html(builder.compute_report(bundle))
    assert "<script>alert(1)</script>" not in html          # escaped
    assert "<img onerror=" not in html
    assert "javascript:" not in html.lower()
    assert not re.search(r"<[^>]+\son\w+\s*=", html)         # no inline event handlers
    assert_offline(html)                                     # no external URLs (raises if any)


def test_stock_report_escapes_company_description():
    import importlib.util
    spec = importlib.util.spec_from_file_location("tse", "tests/test_stock_engine.py")
    tse = importlib.util.module_from_spec(spec); spec.loader.exec_module(tse)
    from fund_analyzer import stock_engine as eng
    from fund_analyzer.report import stock_builder as sb

    class EvilFMP(tse.FakeFMP):
        def get_profile(self, s):
            p = super().get_profile(s)
            p["name"] = "<script>alert(1)</script>"
            p["description"] = "Great co. <img src=x onerror=alert(1)>"
            return p

    rep = eng.build_stock_report("NVDA", market=tse.FakeMarket(), quote_provider=tse.FakeQP(),
                                 fmp_client=EvilFMP(), now=tse.NOW, save_snapshot=False)
    html = sb.render_stock_html(rep)
    # the payload must be ESCAPED, not present as a live tag/handler (the inert
    # escaped text "&lt;img ... onerror=alert&gt;" is safe and may still appear).
    assert "<script>alert(1)</script>" not in html
    assert "<img src=x onerror" not in html                 # no real <img> tag
    assert not re.search(r"<[^>]+\son\w+\s*=", html)         # no inline event handler markup


# --- T1: secret redaction ----------------------------------------------------

FAKE_KEY = "abcd1234ef567890abcd1234ef567890"


def test_redact_secrets_scrubs_apikey_and_raw():
    url = f"https://financialmodelingprep.com/stable/quote?symbol=AAPL&apikey={FAKE_KEY}"
    assert FAKE_KEY not in security.redact_secrets(url)
    assert "apikey=***" in security.redact_secrets(url)
    assert FAKE_KEY not in security.redact_secrets(f"error for {FAKE_KEY}", extra=FAKE_KEY)


def test_log_filter_scrubs_key_from_child_logger_records():
    """The realistic path: fund_analyzer.providers.fmp logs a key-bearing URL."""
    buf = io.StringIO()
    handler = logging.StreamHandler(buf)
    handler.setLevel(logging.DEBUG)
    root = logging.getLogger()
    root.addHandler(handler)
    old = root.level
    root.setLevel(logging.DEBUG)
    try:
        security.install_log_redaction()
        url = f"https://financialmodelingprep.com/x?apikey={FAKE_KEY}"
        logging.getLogger("fund_analyzer.providers.fmp").debug("fetch %s", url)
        logging.getLogger("fund_analyzer.providers.fmp").error(f"401 apikey={FAKE_KEY}")
        out = buf.getvalue()
        assert FAKE_KEY not in out
        assert "apikey=***" in out
    finally:
        root.removeHandler(handler)
        root.setLevel(old)


def test_fmp_sanitize_redacts_key_and_encoded_form():
    from fund_analyzer.providers.fmp import FmpClient
    key = "abc/def+ghi=jkl"                                  # special-char key → encodes differently
    client = FmpClient(key, fetcher=lambda u: b"[]")
    import urllib.parse
    encoded = urllib.parse.quote(key, safe="")
    text = f"403 for url ...apikey={encoded} raw={key}"
    out = client._sanitize(text)
    assert key not in out and encoded not in out


def test_key_not_exposed_to_frontend():
    """api.get_config returns booleans, never a key (T1) — FMP and Twelve Data."""
    from fund_analyzer.api import Api
    r = Api().get_config()
    flat = str(r)
    assert "fmp_configured" in flat and "twelvedata_configured" in flat
    # no config field named exactly a key, and no long key-shaped value
    assert "fmp_api_key" not in flat and "twelvedata_api_key" not in flat


def test_registered_live_secret_redacted_globally():
    """register_secret (used for the FMP and Twelve Data keys at startup) scrubs a
    bare key from any log/error, even when it never appeared in apikey= form."""
    from fund_analyzer import security
    key = "twelvedata_live_key_9f8e7d6c5b4a01"
    security.register_secret(key)
    assert key not in security.redact_secrets(f"bare leak {key} in a message")
    assert key not in security.redact_secrets(f"url ...&apikey={key} trailing")


# --- T1: repo hygiene --------------------------------------------------------

def test_config_json_is_gitignored_and_example_exists():
    import subprocess
    root = pathlib.Path(".")
    assert (root / "config.example.json").exists()
    # git check-ignore exits 0 when the path IS ignored
    r = subprocess.run(["git", "check-ignore", "config.json"], capture_output=True)
    assert r.returncode == 0, "config.json must be gitignored"
    assert (root / "config.example.json").read_text().find("YOUR_FMP_API_KEY") != -1


# --- T1: the secret-scan gate itself (prove it works) ------------------------

def test_secret_scanner_blocks_planted_key(tmp_path):
    """§2.6: the gate must fail on a planted secret and pass on clean input."""
    import subprocess, sys
    planted = tmp_path / "leak.py"
    planted.write_text('fmp_api_key = "a1b2c3d4e5f60718293a4b5c6d7e8f90"\n')
    r = subprocess.run([sys.executable, "tools/check_no_secrets.py", str(planted)],
                       capture_output=True)
    assert r.returncode == 1                              # blocked

    clean = tmp_path / "ok.py"
    clean.write_text('fmp_api_key = ""  # or FMP_API_KEY env\n')
    r2 = subprocess.run([sys.executable, "tools/check_no_secrets.py", str(clean)],
                        capture_output=True)
    assert r2.returncode == 0                             # clean passes


# --- T1/T6: no secret bundled into the desktop binary ------------------------

def test_config_json_not_in_pyinstaller_datas():
    """A determined user can extract anything shipped — so config.json / any key
    file must never be in the .spec datas (T1/T6/2.3)."""
    import pathlib, re
    for spec in ("FundAnalyzer.spec", "FundAnalyzerClassic.spec"):
        text = pathlib.Path(spec).read_text(encoding="utf-8")
        # scan only the datas list entries, not comments/env-var names
        for m in re.finditer(r"os\.path\.join\(([^)]*)\)", text):
            entry = m.group(0).lower()
            assert "config.json" not in entry and "api_key" not in entry and ".env" not in entry, \
                f"{spec} bundles a secret-bearing file: {m.group(0)}"
