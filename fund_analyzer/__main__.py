"""CLI entry point: ``python -m fund_analyzer QQQ [options]``."""

from __future__ import annotations

import argparse
import logging
import sys
import traceback

from . import __version__, cache, core, report
from .providers.yahoo import YahooProvider

log = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    """Build the argparse CLI."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer",
        description=(
            "Blend analyst price-target upside across a fund's top holdings. "
            "Takes an ETF or mutual-fund ticker (not a fund name)."
        ),
    )
    parser.add_argument(
        "ticker",
        nargs="?",
        help="fund ticker, e.g. QQQ or VTSAX (prompted for if omitted)",
    )
    parser.add_argument(
        "--top",
        type=int,
        default=10,
        metavar="N",
        help="holdings to analyze (default 10; Yahoo provides at most 10)",
    )
    parser.add_argument("--json", metavar="PATH", help="also write the report as JSON")
    parser.add_argument("--csv", metavar="PATH", help="also write per-holding rows as CSV")
    parser.add_argument(
        "--delay",
        type=float,
        default=0.3,
        metavar="SECONDS",
        help="pause between per-holding fetches (default 0.3, rate-limit protection)",
    )
    parser.add_argument(
        "--no-cache", action="store_true", help="bypass the on-disk cache entirely"
    )
    parser.add_argument(
        "--verbose", action="store_true", help="debug logging and full stack traces"
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    return parser


def _configure_logging(verbose: bool) -> None:
    """DEBUG logging under --verbose; otherwise keep yfinance noise quiet."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    if not verbose:
        # yfinance logs scary-looking per-symbol errors we already handle.
        logging.getLogger("yfinance").setLevel(logging.CRITICAL)


def _read_ticker(arg: str | None) -> str:
    """Return the normalized ticker from the CLI arg or an interactive prompt."""
    raw = arg
    if raw is None:
        try:
            raw = input("Fund ticker (e.g. QQQ): ")
        except (EOFError, KeyboardInterrupt) as exc:
            raise core.FundAnalyzerError("No ticker provided.") from exc
    return core.normalize_ticker(raw)


def main(argv: list[str] | None = None) -> int:
    """Run the CLI; returns the process exit code."""
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)
    try:
        ticker = _read_ticker(args.ticker)
        store: cache.CacheLike = (
            cache.NullCache() if args.no_cache else cache.Cache()
        )
        provider = YahooProvider(cache=store)
        result = core.analyze(
            ticker,
            provider=provider,
            top=args.top,
            delay=args.delay,
        )
        print(report.render_report(result))
        if args.json:
            report.write_json(result, args.json)
            print(f"\nJSON written to {args.json}")
        if args.csv:
            report.write_csv(result, args.csv)
            print(f"CSV written to {args.csv}")
        return 0
    except core.FundAnalyzerError as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:  # unexpected — keep it one line unless --verbose
        if args.verbose:
            traceback.print_exc()
        print(
            f"Unexpected error: {exc} (re-run with --verbose for details)",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
