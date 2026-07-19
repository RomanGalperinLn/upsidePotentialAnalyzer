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
        help="pause between per-holding fetches (sequential mode only; default 0.3)",
    )
    parser.add_argument(
        "--depth",
        metavar="SPEC",
        help=(
            "analyzed depth for full issuer holdings: 'top25' (top K names) or "
            "'0.9' (cumulative coverage target; default 0.9, capped at 50)"
        ),
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=None,
        metavar="N",
        help=(
            "concurrent quote fetches (default from config.json, 4; keep ≤4 "
            "for Yahoo politeness; 1 = sequential with --delay pauses)"
        ),
    )
    parser.add_argument(
        "--no-issuer",
        action="store_true",
        help="skip issuer full-holdings files; use Yahoo top-10 only",
    )
    parser.add_argument(
        "--mode",
        choices=["analyst", "valuation", "implied"],
        default="analyst",
        help=(
            "upside mode: analyst targets (default), valuation vs in-fund "
            "sector peers, or options-implied expected move (slower — "
            "fetches option chains)"
        ),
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


def _parse_depth(spec: str | None) -> dict | None:
    """Parse --depth: 'top25' → {"top_k": 25}; '0.9' → {"coverage_target": 0.9}."""
    if spec is None:
        return None
    text = spec.strip().lower().lstrip("=").replace(":", "")
    if text.startswith("top"):
        try:
            return {"top_k": int(text[3:])}
        except ValueError as exc:
            raise core.FundAnalyzerError(
                f"Bad --depth '{spec}': use e.g. 'top25' or '0.9'."
            ) from exc
    try:
        target = float(text)
    except ValueError as exc:
        raise core.FundAnalyzerError(
            f"Bad --depth '{spec}': use e.g. 'top25' or '0.9'."
        ) from exc
    if not 0 < target <= 1:
        raise core.FundAnalyzerError("--depth coverage target must be in (0, 1].")
    return {"coverage_target": target}


def _read_ticker(arg: str | None) -> str:
    """Return the normalized ticker from the CLI arg or an interactive prompt."""
    raw = arg
    if raw is None:
        try:
            raw = input("Fund ticker (e.g. QQQ): ")
        except (EOFError, KeyboardInterrupt) as exc:
            raise core.FundAnalyzerError("No ticker provided.") from exc
    return core.normalize_ticker(raw)


def _overlap_main(argv: list[str]) -> int:
    """``python -m fund_analyzer overlap A B`` — two-fund overlap (§2.5)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer overlap",
        description="Weighted holdings overlap of exactly two funds.",
    )
    parser.add_argument("fund_a", help="first fund ticker")
    parser.add_argument("fund_b", help="second fund ticker")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import compare_funds

        print(report.render_overlap(compare_funds(args.fund_a, args.fund_b)))
        return 0
    except (ValueError, core.FundAnalyzerError) as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        if args.verbose:
            traceback.print_exc()
        print(f"Unexpected error: {exc} (re-run with --verbose)", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    """Run the CLI; returns the process exit code."""
    argv = list(sys.argv[1:]) if argv is None else list(argv)
    if argv and argv[0] == "overlap":
        return _overlap_main(argv[1:])
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)
    try:
        ticker = _read_ticker(args.ticker)
        store: cache.CacheLike = (
            cache.NullCache() if args.no_cache else cache.Cache()
        )
        provider = YahooProvider(cache=store)
        from .providers.issuer_holdings import IssuerHoldingsProvider
        from .providers.yahoo import YahooTopHoldingsProvider

        chain: list = []
        if not args.no_issuer:
            chain.append(IssuerHoldingsProvider(cache=store))
        chain.append(YahooTopHoldingsProvider(provider))
        from .engine import get_config

        config = get_config()  # applies §8 thresholds; CLI flags override values
        mode_key = {"analyst": "analyst", "valuation": "valuation", "implied": "implied_move"}[args.mode]
        result = core.analyze(
            ticker,
            provider=provider,
            top=args.top,
            delay=args.delay,
            holdings_chain=chain,
            depth=_parse_depth(args.depth) or (config.depth if not args.no_issuer else None),
            max_workers=args.workers if args.workers is not None else config.max_workers,
            fetch_implied=(mode_key == "implied_move"),
        )
        print(report.render_report(result, mode=mode_key))
        try:  # §3.3 auto-snapshot; §3.4 delta line. Never breaks the run.
            from . import paths
            from .engine import report_to_result, snapshot_and_delta

            delta = snapshot_and_delta(report_to_result(result), paths.history_db_path())
            line = report.render_delta_line(delta)
            if line:
                print(f"\n{line}")
        except Exception:
            log.debug("history snapshot failed", exc_info=True)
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
