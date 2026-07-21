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
    #: Size × style benchmark matrix: {tier: {value/blend/growth: symbol}}.
    benchmark_matrix: dict[str, Any] = field(
        default_factory=lambda: {
            "large": {"value": "IVE", "blend": "IVV", "growth": "IVW"},
            "mid": {"value": "IJJ", "blend": "IJH", "growth": "IJK"},
            "small": {"value": "IJS", "blend": "IJR", "growth": "IJT"},
            "micro": {"value": "IWC", "blend": "IWC", "growth": "IWC"},
            "total_market": {"value": "VTI", "blend": "VTI", "growth": "VTI"},
            "multi": {"value": "VTI", "blend": "VTI", "growth": "VTI"},
        }
    )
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
    #: Signal cache TTLs (hours): grades 6h, insider 12h, 13F 24h, funds 24h.
    signal_ttls_hours: dict[str, Any] = field(
        default_factory=lambda: {
            "grades": 6.0,
            "insider": 12.0,
            "institutional": 24.0,
            "fundamentals": 24.0,
        }
    )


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
    "signal_weights",
    "enable_momentum",
    "saved_screens",
    "signal_ttls_hours",
    "benchmarks",
    "cap_tier_bounds",
    "benchmark_matrix",
    "perf_window",
    "return_frequency",
    "risk_free_annual",
    "var_horizon_days",
    "enable_stress_episodes",
    "chart_dpi",
    "pdf_engine",
    "pdf_on_export",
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
