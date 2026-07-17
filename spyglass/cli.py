"""SPYGLASS CLI (§12). Phase 1: fund args -> table + summary + caveats.

Exit codes: 0 all funds reported (warnings allowed); 1 some failed entirely;
2 usage/config error; 3 all failed.
"""
from __future__ import annotations

import logging
import random
import time

import typer
from rich.console import Console
from rich.logging import RichHandler

from spyglass import config
from spyglass.compute import aggregate, build_row
from spyglass.fetch.holdings import FundLookupError, NotAFundError, fetch_holdings
from spyglass.fetch.quotes import fetch_quote
from spyglass.fetch.targets.base import build_chain, get_target
from spyglass.models import FundReport

app = typer.Typer(add_completion=False, help=(
    "SPYGLASS — analyst-target upside for a fund's top holdings. Read-only research "
    "tool; data via Yahoo Finance's unofficial endpoints. Not investment advice."))
console = Console()
err_console = Console(stderr=True)
log = logging.getLogger("spyglass")


def _setup_logging(verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else logging.ERROR if quiet else logging.WARNING
    logging.basicConfig(level=level, format="%(message)s",
                        handlers=[RichHandler(console=err_console, show_path=False)])


def _polite_sleep() -> None:
    time.sleep(random.uniform(config.SLEEP_MIN_S, config.SLEEP_MAX_S))


def run_fund(symbol: str, top_n: int, min_analysts: int,
             providers: list) -> FundReport:
    """Full pipeline for one fund. Raises NotAFundError/FundLookupError only."""
    hr = fetch_holdings(symbol, top_n=top_n)
    rows = []
    for holding in hr.holdings:
        quote = None
        target = None
        if holding.asset_class == "equity" and holding.symbol is not None:
            _polite_sleep()
            quote = fetch_quote(holding.symbol)
            _polite_sleep()
            target = get_target(holding.symbol, providers)
        rows.append(build_row(holding, quote, target, min_analysts=min_analysts))
    warnings = list(hr.warnings)
    if hr.stock_position is not None and hr.stock_position < 0.5:
        warnings.append(f"fund is only {hr.stock_position:.0%} equities — top-holdings "
                        "target analysis covers a minority of what it owns")
    return aggregate(hr.fund_symbol, hr.fund_name, hr.fund_type, rows, warnings,
                     top_n=top_n)


@app.command()
def main(
    funds: list[str] = typer.Argument(..., help="Fund ticker(s), e.g. VOO QQQ VTSAX"),
    top: int = typer.Option(config.TOP_N_DEFAULT, "--top", min=1, max=config.TOP_N_CAP,
                            help="How many top holdings to analyze (subject to Yahoo)"),
    min_analysts: int = typer.Option(config.MIN_ANALYSTS_DEFAULT, "--min-analysts", min=1,
                                     help="Targets with fewer analysts become no_coverage"),
    provider: str = typer.Option(None, "--provider",
                                 help="Force a single target provider (yfinance)"),
    verbose: bool = typer.Option(False, "--verbose"),
    quiet: bool = typer.Option(False, "--quiet"),
) -> None:
    """Analyze fund top holdings vs analyst consensus price targets."""
    _setup_logging(verbose, quiet)
    try:
        providers = build_chain(force_provider=provider)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2)

    reports: list[FundReport] = []
    failures: list[str] = []
    for sym in funds:
        try:
            reports.append(run_fund(sym.strip().upper(), top, min_analysts, providers))
        except NotAFundError as exc:
            failures.append(sym)
            err_console.print(f"[red]{exc}[/red]")
        except FundLookupError as exc:
            failures.append(sym)
            err_console.print(f"[red]{exc}[/red]")
        except Exception as exc:                      # noqa: BLE001 — one fund never kills a batch
            failures.append(sym)
            log.exception("unexpected failure for %s", sym)
            err_console.print(f"[red]{sym}: unexpected error: {exc}[/red]")

    if reports:
        from spyglass.report.table import render
        render(reports, console)
    if failures and not reports:
        raise typer.Exit(3)
    if failures:
        err_console.print(f"[yellow]{len(failures)} fund(s) failed: "
                          f"{', '.join(failures)}[/yellow]")
        raise typer.Exit(1)


if __name__ == "__main__":
    app()
