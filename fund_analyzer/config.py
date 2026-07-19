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


_RAW_KEYS = {
    "holdings_providers",
    "targets_providers",
    "depth",
    "max_workers",
    "low_coverage_threshold",
    "dispersion_flag_threshold",
    "holdings_ttl_hours",
    "quote_ttl_minutes",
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
        if isinstance(default_value, list) and isinstance(value, list):
            setattr(config, key, [str(v) for v in value])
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


def _write_defaults(target: Path, defaults: Config) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(asdict(defaults), indent=2) + "\n", encoding="utf-8"
        )
        log.info("wrote default config to %s", target)
    except OSError:
        log.warning("could not write default config to %s", target, exc_info=True)
