"""SPYGLASS CLI (§12): main analyze command, doctor, compare.

Exit codes: 0 all requested funds reported (warnings allowed); 1 some failed
entirely; 2 usage/config error; 3 all failed.

`--format json|csv|html` writes pure output to stdout (logs on stderr) so piping
works; `--export FMT --out DIR` writes files while still printing the table.
"""
from __future__ import annotations

import datetime as dt
import logging
import sys
from pathlib import Path

import typer
from rich.console import Console
from rich.logging import RichHandler

from spyglass import config
from spyglass.cache import Cache
from spyglass.fetch.holdings import FundLookupError, NotAFundError
from spyglass.fetch.targets.base import build_chain
from spyglass.models import FundReport
from spyglass.service import DataService, estimate_network_calls

app = typer.Typer(add_completion=False, help=(
    "SPYGLASS — analyst-target upside for a fund's top holdings. Read-only research "
    "tool; data via Yahoo Finance's unofficial endpoints. Not investment advice."))
console = Console()
err_console = Console(stderr=True)
log = logging.getLogger("spyglass")

_COMMANDS = {"main", "doctor", "compare"}


def run() -> None:
    """Console entry: `spyglass VOO` == `spyglass main VOO` (default command)."""
    if len(sys.argv) > 1 and sys.argv[1] not in _COMMANDS \
            and sys.argv[1] not in ("--help", "-h"):
        sys.argv.insert(1, "main")
    app()


def _setup_logging(verbose: bool, quiet: bool) -> None:
    level = logging.DEBUG if verbose else logging.ERROR if quiet else logging.WARNING
    logging.basicConfig(level=level, format="%(message)s", force=True,
                        handlers=[RichHandler(console=err_console, show_path=False)])


def _load_aliases() -> dict[str, str]:
    """Optional user override file ./aliases.toml (§7): '2330.TW' = 'TSM'."""
    p = Path("aliases.toml")
    if not p.exists():
        return {}
    import tomllib
    try:
        data = tomllib.loads(p.read_text())
    except tomllib.TOMLDecodeError as exc:
        err_console.print(f"[red]aliases.toml is invalid TOML: {exc}[/red]")
        raise typer.Exit(2)
    return {str(k).upper(): str(v).upper() for k, v in data.items()
            if isinstance(v, (str,))}


def _read_funds_file(path: Path) -> list[str]:
    if not path.exists():
        err_console.print(f"[red]--file {path}: not found[/red]")
        raise typer.Exit(2)
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.append(line.upper())
    return out


def _make_service(refresh: bool, no_cache: bool, provider: str | None,
                  aliases: dict[str, str] | None = None) -> DataService:
    try:
        providers = build_chain(force_provider=provider)
    except ValueError as exc:
        err_console.print(f"[red]{exc}[/red]")
        raise typer.Exit(2)
    cache = Cache(enabled=not no_cache, refresh=refresh)
    return DataService(cache, providers, aliases=aliases or {})


def _run_batch(service: DataService, funds: list[str], top: int,
               min_analysts: int) -> tuple[list[FundReport], list[str]]:
    est = estimate_network_calls(len(funds), top)
    if est > config.NETWORK_CALL_CEILING:
        err_console.print(
            f"[yellow]cold-cache estimate ~{est} network calls (> "
            f"{config.NETWORK_CALL_CEILING}); proceeding politely — the cache makes "
            "the second run cheap[/yellow]")
    reports: list[FundReport] = []
    failures: list[str] = []
    for sym in funds:
        try:
            reports.append(service.run_fund(sym.strip().upper(), top, min_analysts))
        except (NotAFundError, FundLookupError) as exc:
            failures.append(sym)
            err_console.print(f"[red]{exc}[/red]")
        except Exception as exc:                      # noqa: BLE001 — one fund never kills a batch
            failures.append(sym)
            log.exception("unexpected failure for %s", sym)
            err_console.print(f"[red]{sym}: unexpected error: {exc}[/red]")
    return reports, failures


def _emit(reports: list[FundReport], fmt: str, export: str | None, out_dir: str) -> None:
    from spyglass.report import csv_out, html_out, json_out, table
    if fmt == "table":
        table.render(reports, console)
    elif fmt == "json":
        print(json_out.to_json(reports))
    elif fmt == "csv":
        print(csv_out.to_csv(reports), end="")
    elif fmt == "html":
        print(html_out.to_html(reports))
    if export:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        name = "_".join(r.fund_symbol for r in reports)[:60] or "report"
        path = Path(out_dir) / f"spyglass_{name}_{stamp}.{export}"
        writer = {"json": json_out.write_json, "csv": csv_out.write_csv,
                  "html": html_out.write_html}.get(export)
        if writer is None:
            err_console.print(f"[red]--export must be json|csv|html, got {export!r}[/red]")
            raise typer.Exit(2)
        writer(reports, path)
        err_console.print(f"[green]wrote {path}[/green]")


def _finish(reports: list[FundReport], failures: list[str]) -> None:
    if failures and not reports:
        raise typer.Exit(3)
    if failures:
        err_console.print(f"[yellow]{len(failures)} fund(s) failed: "
                          f"{', '.join(failures)}[/yellow]")
        raise typer.Exit(1)


@app.command()
def main(
    funds: list[str] = typer.Argument(None, help="Fund ticker(s), e.g. VOO QQQ VTSAX"),
    file: Path = typer.Option(None, "--file", help="File of tickers, one per line, # comments"),
    top: int = typer.Option(config.TOP_N_DEFAULT, "--top", min=1, max=config.TOP_N_CAP),
    min_analysts: int = typer.Option(config.MIN_ANALYSTS_DEFAULT, "--min-analysts", min=1),
    provider: str = typer.Option(None, "--provider", help="Force one target provider"),
    format: str = typer.Option("table", "--format", help="table|json|csv|html"),
    export: str = typer.Option(None, "--export", help="Also write json|csv|html file(s)"),
    out: str = typer.Option("./spyglass_out", "--out", help="Export directory"),
    refresh: bool = typer.Option(False, "--refresh", help="Bypass cache reads (still writes)"),
    no_cache: bool = typer.Option(False, "--no-cache", help="Disable the cache entirely"),
    verbose: bool = typer.Option(False, "--verbose"),
    quiet: bool = typer.Option(False, "--quiet"),
) -> None:
    """Analyze fund top holdings vs analyst consensus price targets."""
    _setup_logging(verbose, quiet or format in ("json", "csv", "html"))
    if format not in ("table", "json", "csv", "html"):
        err_console.print(f"[red]--format must be table|json|csv|html, got {format!r}[/red]")
        raise typer.Exit(2)
    symbols = list(funds or [])
    if file is not None:
        symbols.extend(_read_funds_file(file))
    if not symbols:
        err_console.print("[red]no funds given — pass tickers or --file[/red]")
        raise typer.Exit(2)
    service = _make_service(refresh, no_cache, provider, _load_aliases())
    reports, failures = _run_batch(service, symbols, top, min_analysts)
    if reports:
        _emit(reports, format, export, out)
    _finish(reports, failures)


@app.command()
def doctor() -> None:
    """Diagnose the environment: yfinance, live endpoints, cache, provider keys."""
    _setup_logging(False, False)
    from spyglass.doctor import render, run_checks
    ok = render(run_checks(), console)
    raise typer.Exit(0 if ok else 1)


@app.command()
def compare(
    funds: list[str] = typer.Argument(..., help="Two or more fund tickers"),
    alloc: str = typer.Option(None, "--alloc", help="Comma alloc %, e.g. 60,40 (default equal)"),
    top: int = typer.Option(config.TOP_N_DEFAULT, "--top", min=1, max=config.TOP_N_CAP),
    min_analysts: int = typer.Option(config.MIN_ANALYSTS_DEFAULT, "--min-analysts", min=1),
    provider: str = typer.Option(None, "--provider"),
    refresh: bool = typer.Option(False, "--refresh"),
    no_cache: bool = typer.Option(False, "--no-cache"),
    verbose: bool = typer.Option(False, "--verbose"),
    quiet: bool = typer.Option(False, "--quiet"),
) -> None:
    """Merged-portfolio view of 2+ funds: overlap + aggregate upside on merged weights."""
    _setup_logging(verbose, quiet)
    if len(funds) < 2:
        err_console.print("[red]compare needs at least two funds[/red]")
        raise typer.Exit(2)
    if alloc:
        try:
            allocs = [float(x) for x in alloc.split(",")]
        except ValueError:
            err_console.print(f"[red]--alloc must be comma-separated numbers, got {alloc!r}[/red]")
            raise typer.Exit(2)
        if len(allocs) != len(funds) or sum(allocs) <= 0 or any(a < 0 for a in allocs):
            err_console.print("[red]--alloc must match the number of funds and be positive[/red]")
            raise typer.Exit(2)
    else:
        allocs = [1.0] * len(funds)
    service = _make_service(refresh, no_cache, provider, _load_aliases())
    reports, failures = _run_batch(service, funds, top, min_analysts)
    if len(reports) >= 2:
        from spyglass.compute import merge_reports
        from spyglass.report.table import render, render_overlap
        kept_allocs = [a for a, s in zip(allocs, funds)
                       if s.strip().upper() in {r.fund_symbol for r in reports}]
        merged, overlaps = merge_reports(reports, kept_allocs, min_analysts)
        render([merged], console)
        render_overlap(overlaps, [r.fund_symbol for r in reports], console)
    elif reports:
        err_console.print("[yellow]only one fund succeeded — nothing to compare[/yellow]")
    _finish(reports, failures)


if __name__ == "__main__":
    run()
