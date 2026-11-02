"""User configuration: one JSON file in the app-data dir (§8).

Created with defaults on first run. CLI flags override config; the GUI reads
config at startup. A malformed file is logged and replaced by defaults in
memory (the file itself is left untouched for the user to inspect) — never a
crash.
"""

from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .paths import config_path

log = logging.getLogger(__name__)


@dataclass
class Config:
    """Validated runtime configuration with safe defaults."""

    #: Provider chain per capability. Order matters; unknown names ignored.
    holdings_providers: list[str] = field(default_factory=lambda: ["issuer", "yahoo"])
    targets_providers: list[str] = field(default_factory=lambda: ["yahoo"])
    #: Depth for full holdings files: {"coverage_target": 0.9} or {"top_k": 25}.
    depth: dict[str, Any] = field(default_factory=lambda: {"coverage_target": 0.90})
    max_workers: int = 4
    low_coverage_threshold: float = 0.60
    dispersion_flag_threshold: float = 0.60
    holdings_ttl_hours: float = 24.0
    quote_ttl_minutes: float = 15.0
    # --- v3: FMP-powered signals -------------------------------------------
    #: Signals source: "auto" (FMP when a key exists, else free Yahoo),
    #: "yahoo" (always key-free), or "fmp" (require FMP).
    signals_provider: str = "auto"
    fmp_api_key: str = ""  # or env FMP_API_KEY; never logged/exported
    fmp_rate_limit: int = 30  # calls per minute (conservative default)
    fmp_call_budget: int = 250  # screener runs above this require confirmation

    # --- Twelve Data: cross-validation + gap-fill ONLY (never primary) -------
    #: Key from config or env TWELVEDATA_API_KEY (env wins); never logged/exported.
    twelvedata_api_key: str = ""
    #: Free-tier limits, per Twelve Data's published pricing (verify at
    #: https://twelvedata.com/pricing — free tier is credit-metered per day with
    #: a per-minute ceiling). Kept in config, NOT in code, so they track the plan.
    twelvedata_daily_credit_budget: int = 800   # free tier ≈ 800 credits/day
    twelvedata_rate_limit_per_min: int = 8      # free tier ≈ 8 API credits/minute
    #: Twelve Data is consulted for GAP-FILL (earlier providers returned nothing)
    #: and CROSS-VALIDATION of a few high-impact figures — never as a primary.
    twelvedata_gap_fill: bool = True
    enable_cross_validation: bool = True        # single-fund/stock only, never bulk
    crossvalidate_price_tolerance: float = 0.01   # 1% — below → corroborated
    crossvalidate_target_tolerance: float = 0.10  # 10% — below → corroborated
    #: Cross-source display mean is render-only, never in a computation (§D).
    show_cross_source_mean: bool = True

    # --- history hygiene (§A) ------------------------------------------------
    #: Fewest holdings Yahoo's top-holdings frame may have before it is rejected
    #: as partial-data (a real fund's top holdings number ~10) — §A1.
    yahoo_top_holdings_min: int = 5
    #: Bank at most one snapshot per fund per this many hours; re-analyses inside
    #: the window UPDATE the latest snapshot instead of appending (§A2).
    snapshot_min_interval_hours: float = 6.0
    #: A blended-upside chart needs at least this many comparable points, else it
    #: shows the "insufficient comparable history" line (§A4).
    history_min_points: int = 3
    #: Composite weights — fully user-visible/editable (§1.1). Renormalized
    #: over AVAILABLE components per holding (§1.4).
    signal_weights: dict[str, Any] = field(
        default_factory=lambda: {
            "analyst": 1.0,
            "insider": 1.0,
            "institutional": 1.0,
            "fundamentals": 1.0,
            "momentum": 1.0,
        }
    )
    enable_momentum: bool = True
    saved_screens: list[Any] = field(default_factory=list)
    # --- v4: research report ------------------------------------------------
    #: Benchmark override: ["SPY"] globally, or {"QQQ": ["SPY","IWM"], "*": [...]}
    #: Highest priority — always wins over size/style auto-selection.
    benchmarks: Any = None
    #: Cap-tier thresholds (USD upper bounds): micro<300M, small<2B, mid<10B,
    #: ≥10B large. User-editable so the cutoffs aren't hardcoded.
    cap_tier_bounds: dict[str, Any] = field(
        default_factory=lambda: {"micro": 300_000_000.0, "small": 2_000_000_000.0,
                                 "mid": 10_000_000_000.0}
    )
    #: Benchmark matrix override (deep-merged over data/benchmark_matrix.json,
    #: the researched region×tier×style source of truth). None = use the file.
    benchmark_matrix: Any = None
    #: Path to a custom known-benchmark registry JSON (None = bundled default).
    benchmark_registry_path: Any = None
    #: US index family for size/style cells: "russell" (default — what active US
    #: funds overwhelmingly benchmark) or "sp" (S&P equivalents).
    benchmark_family: str = "russell"
    #: Layer-3 empirical validation: min R² margin to auto-switch benchmark,
    #: min overlapping weekly observations, and history window to fetch.
    validation_margin: float = 0.03
    validation_min_obs: int = 52
    validation_window: str = "3y"
    perf_window: str = "1Y"
    return_frequency: str = "weekly"  # daily | weekly | monthly
    risk_free_annual: float = 0.04  # documented constant; update periodically
    var_horizon_days: int = 5
    enable_stress_episodes: bool = False
    chart_dpi: int = 150
    #: PDF engine: "weasyprint" (default, one-click where native libs exist),
    #: "browser" (write HTML for manual print), or "playwright" (opt-in).
    pdf_engine: str = "weasyprint"
    #: Also emit a PDF whenever the HTML report is exported.
    pdf_on_export: bool = False
    #: Web-UI preferences: {"theme": "dark"|"light", "default_window": [w, h]}.
    ui: dict[str, Any] = field(
        default_factory=lambda: {"theme": "dark", "default_window": [1180, 760]}
    )
    # --- v6: portfolio analysis (Markowitz/CAPM from a user CSV) ------------
    portfolio_freq: str = "weekly"                 # daily | weekly | monthly
    portfolio_window: str = "3y"                   # history window for estimation
    portfolio_min_obs: int = 52                    # min common observations
    short_history_policy: str = "drop"             # drop | truncate | error
    allow_shorts: bool = False
    max_weight: Any = None                          # optional per-asset cap (fraction)
    expected_return_mode: str = "historical"        # historical | zero_excess | custom
    portfolio_custom_means: dict[str, Any] = field(default_factory=dict)
    portfolio_market_proxy: str = ""                # "" = auto (region check)
    frontier_resampling: dict[str, Any] = field(
        default_factory=lambda: {"enabled": True, "B": 100, "block": 4, "seed": 12345}
    )
    shrinkage: dict[str, Any] = field(
        default_factory=lambda: {"enabled": True, "target": "constant_correlation"}
    )
    # --- v7: holding detail + attribution + full-holdings table -------------
    attribution_window: str = "1Y"              # 1M/3M/6M/YTD/1Y/3Y
    # --- CIO-class visual analytics (bubble map / matrix / active weights) ---
    bubble_top_n: int = 30                       # holdings plotted before grey-tail
    bubble_window: str = ""                      # "" = use attribution_window
    matrix_risk_axis: str = "vol"               # vol | beta
    active_share_min_coverage: float = 0.9       # benchmark coverage required
    fee_drag_years: int = 10
    fee_drag_principal: float = 10_000.0
    full_holdings_default_count: int = 25       # rows shown before "show all"
    full_holdings_coverage: float = 0.90        # or ≥ this weight fraction
    holding_detail_history_window: str = "1Y"   # detail-view price chart window
    #: Signal cache TTLs (hours): grades 6h, insider 12h, 13F 24h, funds 24h.
    signal_ttls_hours: dict[str, Any] = field(
        default_factory=lambda: {
            "grades": 6.0,
            "insider": 12.0,
            "institutional": 24.0,
            "fundamentals": 24.0,
        }
    )
    #: Per-stock checklist thresholds (§4.1) — configurable *descriptive* checks,
    #: never a score or recommendation. Shown on the page verbatim. Comparators
    #: are fixed in code (min_* = "≥", max_* = "≤"); only the numbers live here.
    stock_checklist: dict[str, Any] = field(
        default_factory=lambda: {
            "min_analysts": 5,
            "min_roe": 0.10,
            "max_debt_equity": 1.0,
            "max_dispersion": 0.30,
            "min_revenue_growth": 0.0,
            "min_eps": 0.0,
        }
    )
    # --- turnover & weight-drift analytics ----------------------------------
    #: Min days between two snapshots to compute turnover (below → noise from
    #: stale-file republication; the interval is skipped with a reason).
    turnover_min_interval_days: int = 20
    turnover_annualize: bool = True             # ×365/Δdays, always labeled
    turnover_top_moves: int = 10                # top active increases/decreases shown
    weight_history_top_n: int = 8               # holdings in the stacked weight-history chart
    turnover_require_same_depth: bool = True    # mixed depth → skip (vs overlap-restrict)
    #: Reported-turnover plausibility bound, as a FRACTION (10.0 = 1000%). A
    #: normalized value above this failed the check and is NOT displayed as a
    #: number — real fund turnover never approaches this (§3).
    turnover_implausible_max: float = 10.0

    # --- report presentation -------------------------------------------------
    #: Fraction of a block's cells that must carry a real value before the block
    #: renders as a grid. Below this it collapses to one informative line, and a
    #: block with nothing at all is omitted entirely (§2.1). Guards against the
    #: "n/a wall" — a full table skeleton filled with dashes.
    section_min_data_ratio: float = 0.4

    # --- recent news (headlines only; never article text) --------------------
    enable_news: bool = True                    # off → the section is not built at all
    news_count: int = 8                         # max headlines shown, newest first
    news_window_days: int = 30                  # ignore anything older than this
    news_ttl_minutes: int = 45                  # per-symbol cache lifetime


_RAW_KEYS = {
    "holdings_providers",
    "targets_providers",
    "depth",
    "max_workers",
    "low_coverage_threshold",
    "dispersion_flag_threshold",
    "holdings_ttl_hours",
    "quote_ttl_minutes",
    "signals_provider",
    "fmp_api_key",
    "fmp_rate_limit",
    "fmp_call_budget",
    "twelvedata_api_key",
    "twelvedata_daily_credit_budget",
    "twelvedata_rate_limit_per_min",
    "twelvedata_gap_fill",
    "enable_cross_validation",
    "crossvalidate_price_tolerance",
    "crossvalidate_target_tolerance",
    "show_cross_source_mean",
    "yahoo_top_holdings_min",
    "snapshot_min_interval_hours",
    "history_min_points",
    "signal_weights",
    "enable_momentum",
    "saved_screens",
    "signal_ttls_hours",
    "benchmarks",
    "cap_tier_bounds",
    "benchmark_matrix",
    "benchmark_registry_path",
    "benchmark_family",
    "validation_margin",
    "validation_min_obs",
    "validation_window",
    "perf_window",
    "return_frequency",
    "risk_free_annual",
    "var_horizon_days",
    "enable_stress_episodes",
    "chart_dpi",
    "pdf_engine",
    "pdf_on_export",
    "ui",
    "portfolio_freq",
    "portfolio_window",
    "portfolio_min_obs",
    "short_history_policy",
    "allow_shorts",
    "max_weight",
    "expected_return_mode",
    "portfolio_custom_means",
    "portfolio_market_proxy",
    "frontier_resampling",
    "shrinkage",
    "attribution_window",
    "bubble_top_n",
    "bubble_window",
    "matrix_risk_axis",
    "active_share_min_coverage",
    "fee_drag_years",
    "fee_drag_principal",
    "full_holdings_default_count",
    "full_holdings_coverage",
    "holding_detail_history_window",
    "stock_checklist",
    "turnover_min_interval_days",
    "turnover_annualize",
    "turnover_top_moves",
    "weight_history_top_n",
    "turnover_require_same_depth",
    "turnover_implausible_max",
    "section_min_data_ratio",
    "enable_news",
    "news_count",
    "news_window_days",
    "news_ttl_minutes",
}


def load_config(path: str | Path | None = None) -> Config:
    """Load config, creating the file with defaults on first run.

    Unknown keys are ignored; wrong-typed values fall back to their default
    individually; a malformed file falls back entirely. Never raises.
    """
    target = Path(path) if path is not None else config_path()
    defaults = Config()
    if not target.exists():
        _write_defaults(target, defaults)
        return defaults
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("config root must be a JSON object")
    except (OSError, ValueError) as exc:
        log.warning("config unreadable at %s (%s) — using defaults", target, exc)
        return defaults

    config = Config()
    for key in _RAW_KEYS & raw.keys():
        default_value = getattr(defaults, key)
        value = raw[key]
        if default_value is None:
            # Free-form keys (benchmarks): accept any shape; the consumer
            # validates. None stays None.
            setattr(config, key, value)
        elif isinstance(default_value, bool):  # bool BEFORE int (bool ⊂ int)
            if isinstance(value, bool):
                setattr(config, key, value)
            else:
                log.warning("config key %r wants a bool, got %r — default kept", key, value)
        elif isinstance(default_value, str):
            if isinstance(value, str):
                setattr(config, key, value)
            else:
                log.warning("config key %r wants a string — default kept", key)
        elif isinstance(default_value, list) and isinstance(value, list):
            # saved_screens holds dicts; provider chains hold strings — keep
            # dict entries as-is, coerce everything else to str.
            setattr(
                config,
                key,
                [v if isinstance(v, dict) else str(v) for v in value],
            )
        elif isinstance(default_value, dict) and isinstance(value, dict):
            setattr(config, key, dict(value))
        elif isinstance(default_value, (int, float)) and isinstance(
            value, (int, float)
        ) and not isinstance(value, bool):
            setattr(config, key, type(default_value)(value))
        else:
            log.warning("config key %r has unusable value %r — default kept", key, value)
    if config.max_workers < 1:
        config.max_workers = 1
    return config


def save_ui(ui: dict[str, Any], path: str | Path | None = None) -> bool:
    """Persist the web-UI preferences map into config.json's ``ui`` key.

    Read-modify-write so hand-edited keys survive. Never raises."""
    target = Path(path) if path is not None else config_path()
    try:
        raw: dict[str, Any] = {}
        if target.exists():
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        raw["ui"] = ui
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        return True
    except (OSError, ValueError):
        log.warning("could not persist ui prefs to %s", target, exc_info=True)
        return False


def save_saved_screens(
    screens: list[Any], path: str | Path | None = None
) -> bool:
    """Persist saved_screens into config.json, preserving all other keys.

    Read-modify-write on the JSON file itself so hand-edits survive.
    Returns success; failures log and return False (never crash)."""
    target = Path(path) if path is not None else config_path()
    try:
        raw: dict[str, Any] = {}
        if target.exists():
            loaded = json.loads(target.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        raw["saved_screens"] = screens
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
        return True
    except (OSError, ValueError):
        log.warning("could not persist saved screens to %s", target, exc_info=True)
        return False


def _write_defaults(target: Path, defaults: Config) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(asdict(defaults), indent=2) + "\n", encoding="utf-8"
        )
        log.info("wrote default config to %s", target)
    except OSError:
        log.warning("could not write default config to %s", target, exc_info=True)
