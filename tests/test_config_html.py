"""Config (§8) and HTML report export (§7) tests — offline."""

from __future__ import annotations

import json

import pytest

from fund_analyzer.config import Config, load_config
from fund_analyzer.htmlreport import build_html_report, default_report_name, write_html_report


class TestConfig:
    def test_first_run_creates_file_with_defaults(self, tmp_path):
        path = tmp_path / "config.json"
        config = load_config(path)
        assert path.exists()
        assert config.holdings_providers == ["issuer", "yahoo"]
        assert config.max_workers == 4
        stored = json.loads(path.read_text())
        assert stored["depth"] == {"coverage_target": 0.90}

    def test_partial_override(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"max_workers": 2, "depth": {"top_k": 25}}))
        config = load_config(path)
        assert config.max_workers == 2
        assert config.depth == {"top_k": 25}
        assert config.holdings_providers == ["issuer", "yahoo"]  # untouched default

    def test_malformed_file_falls_back_to_defaults(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text("{not valid json")
        config = load_config(path)
        assert config == Config()
        assert path.read_text() == "{not valid json"  # file left for inspection

    def test_wrong_types_keep_defaults_per_key(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text(
            json.dumps({"max_workers": "lots", "low_coverage_threshold": 0.5})
        )
        config = load_config(path)
        assert config.max_workers == 4  # bad value → default
        assert config.low_coverage_threshold == pytest.approx(0.5)

    def test_max_workers_floor(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"max_workers": 0}))
        assert load_config(path).max_workers == 1

    def test_unknown_keys_ignored(self, tmp_path):
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"who": "knows", "max_workers": 3}))
        assert load_config(path).max_workers == 3


def _result() -> dict:
    return {
        "fund": "QQQ",
        "rows": [("NVDA", 0.076, 202.8, 294.0, 0.4497)],
        "rows_ext": [
            {"symbol": "NVDA", "weight": 0.076, "price": 202.8, "target": 294.0,
             "upside": 0.4497, "flags": ["wide-dispersion"], "n_analysts": 40,
             "target_low": 175.0, "target_high": 325.0},
            {"symbol": "CASH", "weight": 0.012, "price": None, "target": None,
             "upside": None, "flags": ["non-equity"], "n_analysts": None,
             "target_low": None, "target_high": None},
        ],
        "blended_upside": 0.30,
        "coverage": 0.45,
        "top_n_weight": 0.46,
        "holdings_source": "issuer file (ssga)",
        "holdings_as_of": "16-Jul-2026",
        "depth_desc": "top 50 names = 63.0% of fund",
        "warnings": ["issuer holdings unavailable for 'X' — fell back."],
        "effective_n": 14.8,
        "effective_n_basis": "over the analyzed 46.0% of the fund",
        "modes": {
            "analyst": {"key": "analyst", "directional": True, "blended": 0.30,
                        "covered_weight": 0.45, "caveat": "Analyst caveat text.",
                        "per_holding": {"NVDA": 0.4497}, "extra": {}},
            "implied_move": {"key": "implied_move", "directional": False,
                             "blended": 0.081, "covered_weight": 0.4,
                             "caveat": "Implied move caveat text.",
                             "per_holding": {"NVDA": 0.081},
                             "extra": {"horizons": {"NVDA": "2026-08-21"}}},
        },
        "fund_implied_move": {"move": 0.068, "expiry": "2026-08-21"},
    }


class TestHtmlReport:
    def test_default_name(self):
        assert default_report_name("QQQ").startswith("QQQ_")
        assert default_report_name("QQQ").endswith("_report.html")

    def test_self_contained_no_external_requests(self):
        document = build_html_report(_result(), b"\x89PNG fakebytes", "analyst", "Footer caveat.")
        # §7 hidden layer: must render from file:// offline — zero external refs.
        assert "http://" not in document
        assert "https://" not in document
        assert "<script" not in document.lower()
        assert 'src="data:image/png;base64,' in document

    def test_contents_in_order(self):
        document = build_html_report(_result(), b"png", "analyst", "Footer caveat verbatim.")
        assert "QQQ — fund upside report" in document
        assert "holdings as of 16-Jul-2026" in document
        assert "issuer file (ssga)" in document
        assert "NVDA" in document and "294.00" in document
        assert "•" in document and "~" in document  # flag glyphs + legend
        assert "⚠" in document  # warnings verbatim
        assert "effective N" in document
        assert "Analyst caveat text." in document
        assert "Footer caveat verbatim." in document
        assert "Print to PDF from your browser" in document

    def test_implied_mode_shows_fund_vs_holdings(self):
        document = build_html_report(_result(), None, "implied_move", "")
        assert "±8.1%" in document  # holdings-weighted
        assert "±6.8%" in document  # fund's own
        assert "Implied move caveat text." in document

    def test_escaping(self):
        result = _result()
        result["fund"] = "<script>alert(1)</script>"
        document = build_html_report(result, None, "analyst", "")
        assert "<script>alert(1)</script>" not in document
        assert "&lt;script&gt;" in document

    def test_write_to_file(self, tmp_path):
        path = tmp_path / "out.html"
        write_html_report(str(path), _result(), b"png", "analyst", "x")
        text = path.read_text(encoding="utf-8")
        assert text.startswith("<!DOCTYPE html>")


class TestHtmlSignalsSection:
    def _result_with_signals(self):
        result = _result()
        result["signals"] = {
            "available": True,
            "weights": {"analyst": 1.0, "insider": 1.0},
            "rollup": {"avg_percentile": 62.0, "covered_weight": 0.4,
                       "n_scored": 2, "insider_buying_count": 1,
                       "institutional_rising_count": 2, "bullish_consensus_count": 2},
            "scores": {
                "NVDA": {"symbol": "NVDA", "composite": 0.41, "percentile": 75.0,
                         "weights_used": {"analyst": 0.5, "insider": 0.5},
                         "weights_configured": {"analyst": 1.0, "insider": 1.0},
                         "components": [
                             {"key": "analyst", "score": 0.62, "available": True,
                              "raw": {"strong_buy": 10}, "note": ""},
                             {"key": "insider", "score": None, "available": False,
                              "raw": {}, "note": "noisy"},
                         ]},
            },
        }
        return result

    def test_signals_section_rendered_with_caveat_and_weights(self):
        from fund_analyzer.core import SIGNALS_CAVEAT

        document = build_html_report(self._result_with_signals(), None, "analyst", "")
        assert "Signals &amp; Methodology" in document
        assert "62th percentile" in document or "62" in document
        assert "analyst=1" in document  # weight vector visible (§1.1)
        assert "analyst +0.62×50%" in document  # reconstructable breakdown
        assert "insider n/a" in document  # missingness visible (§1.4)
        assert SIGNALS_CAVEAT.replace("&", "&amp;") in document or SIGNALS_CAVEAT in document
        assert "lagged ~45 days" in document  # source lag disclosed

    def test_api_key_never_in_report(self):
        secret = "SECRET-TEST-KEY-123"
        document = build_html_report(self._result_with_signals(), None, "analyst", "")
        assert secret not in document
        assert "apikey" not in document.lower()

    def test_unavailable_signals_render_nothing(self):
        result = _result()
        result["signals"] = {"available": False, "reason": "no key"}
        document = build_html_report(result, None, "analyst", "")
        assert "Signals &amp; Methodology" not in document
