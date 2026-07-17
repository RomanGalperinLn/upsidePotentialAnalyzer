"""`spyglass doctor` (§12.3): environment/data diagnostics with remediation hints.

Checks: yfinance importable + version; holdings fetch on SPY; target fetch on
AAPL; cache dir writable; optional provider keys present and whether their
endpoints actually answer (free-plan limitations are detected, not assumed).
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from spyglass import config


@dataclass
class Check:
    name: str
    ok: bool
    detail: str
    hint: str = ""


def run_checks() -> list[Check]:
    checks: list[Check] = []

    # 1. yfinance import + version
    try:
        import yfinance as yf
        ok = yf.__version__ == "1.2.0"
        checks.append(Check("yfinance", True, f"version {yf.__version__}"
                            + ("" if ok else " (verified against 1.2.0 — shapes may differ)"),
                            "" if ok else "pip install yfinance==1.2.0"))
    except ImportError as exc:
        checks.append(Check("yfinance", False, str(exc), "pip install yfinance==1.2.0"))
        return checks                                   # nothing else can work

    # 2. holdings fetch on SPY
    try:
        from spyglass.fetch.holdings import fetch_holdings
        hr = fetch_holdings("SPY", top_n=10)
        checks.append(Check("holdings (SPY)", len(hr.holdings) > 0,
                            f"{len(hr.holdings)} holdings, type={hr.fund_type}",
                            "Yahoo endpoint may be down or rate-limiting; retry later"))
    except Exception as exc:                            # noqa: BLE001
        checks.append(Check("holdings (SPY)", False, str(exc)[:90],
                            "Yahoo endpoint may be down or rate-limiting; retry later"))

    # 3. target fetch on AAPL
    try:
        from spyglass.fetch.targets.yfin import YFinanceTargets
        t = YFinanceTargets().get_target("AAPL")
        checks.append(Check("targets (AAPL)", t is not None,
                            f"mean={t.mean:.2f}, analysts={t.n_analysts}" if t else "no target",
                            "Yahoo analyst data unavailable; retry later"))
    except Exception as exc:                            # noqa: BLE001
        checks.append(Check("targets (AAPL)", False, str(exc)[:90],
                            "Yahoo analyst data unavailable; retry later"))

    # 4. cache dir writable
    try:
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
        probe = config.CACHE_DIR / f".doctor-{int(time.time())}"
        probe.write_text("ok")
        probe.unlink()
        checks.append(Check("cache dir", True, str(config.CACHE_DIR)))
    except OSError as exc:
        checks.append(Check("cache dir", False, str(exc),
                            f"check permissions on {config.CACHE_DIR}"))

    # 5-6. optional providers: key presence + does the endpoint actually answer?
    for label, key, factory in (
        ("fmp", config.fmp_key(), "spyglass.fetch.targets.fmp"),
        ("finnhub", config.finnhub_key(), "spyglass.fetch.targets.finnhub"),
    ):
        if not key:
            checks.append(Check(f"{label} key", True, "not configured (optional)", ""))
            continue
        try:
            import importlib
            mod = importlib.import_module(factory)
            cls = getattr(mod, "FmpTargets" if label == "fmp" else "FinnhubTargets")
            provider = cls(key)
            t = provider.get_target("AAPL")
            if provider._auth_failed:
                checks.append(Check(f"{label} key", False,
                                    "key present but endpoint refused (paid tier required?)",
                                    f"check your {label.upper()} plan covers price targets"))
            else:
                checks.append(Check(f"{label} key", True,
                                    f"endpoint answered ({'target found' if t else 'no target for AAPL'})"))
        except Exception as exc:                        # noqa: BLE001
            checks.append(Check(f"{label} key", False, str(exc)[:90],
                                f"verify SPYGLASS_{label.upper()}_KEY and network"))
    return checks


def render(checks: list[Check], console) -> bool:
    from rich.table import Table
    table = Table(title="spyglass doctor", header_style="bold")
    for col in ("check", "status", "detail", "hint"):
        table.add_column(col)
    all_ok = True
    for c in checks:
        status = "[green]pass[/green]" if c.ok else "[red]FAIL[/red]"
        table.add_row(c.name, status, c.detail, c.hint)
        core = c.name in ("yfinance", "holdings (SPY)", "targets (AAPL)", "cache dir")
        if core and not c.ok:
            all_ok = False
    console.print(table)
    return all_ok
