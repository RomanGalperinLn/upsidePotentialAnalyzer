"""CLI entry point: ``python -m fund_analyzer QQQ [options]``."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import traceback

from . import __version__, cache, core, history, report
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
    # T1: scrub key-shaped values from every log record (covers --verbose, which
    # logs provider URLs that carry ?apikey=...).
    from .security import install_log_redaction

    install_log_redaction()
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


def _screen_main(argv: list[str]) -> int:
    """``python -m fund_analyzer screen --funds QQQ VUG …`` (§5.5)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer screen",
        description="Screen the union of your funds' holdings by signals (FMP).",
    )
    parser.add_argument("--funds", nargs="+", metavar="TICKER", help="funds whose holdings form the universe")
    parser.add_argument("--insider-buying", action="store_true", help="net insider buying > 0")
    parser.add_argument("--inst", choices=["rising", "falling"], help="institutional QoQ direction")
    parser.add_argument("--upside-min", type=float, metavar="FRAC", help="minimum analyst upside (0.10 = 10%%)")
    parser.add_argument("--composite-min", type=float, metavar="PCT", help="minimum within-universe percentile (0-100)")
    parser.add_argument("--sector", help="sector contains (case-insensitive)")
    parser.add_argument("--include-na", action="store_true", help="let rows missing a filtered value pass")
    parser.add_argument("--sort", default="composite", help="sort field (default composite)")
    parser.add_argument("--limit", type=int, default=40, help="max rows printed")
    parser.add_argument("--yes", action="store_true", help="skip the call-budget confirmation")
    parser.add_argument("--save", metavar="NAME", help="save these criteria as a named screen")
    parser.add_argument("--load", metavar="NAME", help="load a saved screen (criteria flags ignored)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .core import Criterion, screen_from_dict, screen_to_dict
        from .engine import load_screen, run_screen, save_screen

        match, sort = "all", args.sort
        if args.load:
            saved = load_screen(args.load)
            if saved is None:
                print(f"Error: no saved screen named '{args.load}'.", file=sys.stderr)
                return 1
            _name, criteria, match, sort = screen_from_dict(saved)
        else:
            criteria = []
            if args.insider_buying:
                criteria.append(Criterion("insider", ">", 0.0, args.include_na))
            if args.inst:
                op = ">" if args.inst == "rising" else "<"
                criteria.append(Criterion("institutional", op, 0.0, args.include_na))
            if args.upside_min is not None:
                criteria.append(Criterion("upside", ">=", args.upside_min, args.include_na))
            if args.composite_min is not None:
                criteria.append(Criterion("percentile", ">=", args.composite_min, args.include_na))
            if args.sector:
                criteria.append(Criterion("sector", "contains", args.sector, args.include_na))
        if not args.funds:
            print("Error: --funds is required (e.g. --funds QQQ VUG).", file=sys.stderr)
            return 1
        outcome = run_screen(
            args.funds, criteria, match=match, sort=sort,
            confirm_over_budget=args.yes,
        )
        if not outcome.get("available"):
            print(f"Error: {outcome.get('reason')}", file=sys.stderr)
            if outcome.get("over_budget"):
                print("Re-run with --yes to confirm the call cost.", file=sys.stderr)
            return 1
        if args.save:
            save_screen(screen_to_dict(args.save, criteria, match, sort))
            print(f"Saved screen '{args.save}'.")
        print(report.render_screen(outcome, limit=args.limit))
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


def format_benchmark_trace(payload: dict) -> str:
    """Render a ``benchmark_debug`` payload as a plain-text trace (§5)."""
    res = payload.get("resolution") or {}
    lines: list[str] = []
    name = f" — {payload['fund_name']}" if payload.get("fund_name") else ""
    lines.append(f"Benchmark resolution for {payload.get('fund')}{name}")
    lines.append(f"  raw category:   {payload.get('category') or '(none)'}")
    lines.append(f"  family:         {payload.get('family')}  "
                 f"(margin {payload.get('validation_margin')}, min_obs {payload.get('validation_min_obs')})")
    if payload.get("holdings_note"):
        lines.append(f"  note:           {payload['holdings_note']}")
    lines.append("")
    lines.append("  Layers")
    for t in res.get("trace") or []:
        lines.append(f"    [{t['layer']:<10}] {t['verdict']}")
        lines.append(f"                 input:  {t['input']}")
        lines.append(f"                 why:    {t['detail']}")
    lines.append("")
    lines.append(f"  Region:  {res.get('region')}   ({res.get('region_source')})")
    lines.append(f"  Tier:    {res.get('tier') or '—'}   ({res.get('tier_source')})")
    lines.append(f"  Style:   {res.get('style') or '—'}   ({res.get('style_source')})")
    lines.append("")
    cands = [c for c in (res.get("candidates") or []) if c.get("r_squared") is not None]
    if cands:
        lines.append("  Empirical fit (fund vs candidates, weekly total returns):")
        lines.append("    proxy   index                          R²     tracking-err  obs   metadata-fit")
        for c in cands[:10]:
            te = f"{c['tracking_error'] * 100:5.1f}%" if c.get("tracking_error") is not None else "   —  "
            fit = "near" if c.get("plausible") else "far"
            lines.append(f"    {c['symbol']:<7} {(c.get('index_name') or '')[:28]:<28}  "
                         f"{c['r_squared']:.2f}   {te}       {c.get('observations'):>4}  {fit}")
    else:
        # Tell the truth about WHY there is no table (audit F-7): bonds skip
        # validation by design, UNVALIDATED means no return history was
        # offered — neither is "insufficient overlapping history".
        if (res.get("region")) == "bond":
            lines.append("  Empirical fit: skipped by design (bond/allocation mandate)")
        elif "UNVALIDATED" in (res.get("flags") or []):
            lines.append("  Empirical fit: not run (no return history offered to the resolver)")
        else:
            lines.append("  Empirical fit: unavailable (insufficient overlapping history)")
    lines.append("")
    stated = f"  stated:  {res.get('stated')} ({res.get('stated_name')})" if res.get("stated") else ""
    secondary = f"  context: {res.get('secondary')} ({res.get('secondary_name')})" if res.get("secondary") else ""
    lines.append(f"  → PRIMARY: {res.get('primary')} ({res.get('primary_name')})"
                 + ("  [validated]" if res.get("validated") else ""))
    if stated:
        lines.append(stated)
    if secondary:
        lines.append(secondary)
    if res.get("flags"):
        lines.append(f"  flags:   {', '.join(res['flags'])}")
    for line in res.get("disclosures") or []:
        lines.append(f"  ! {line}")
    return "\n".join(lines)


def _portfolio_main(argv: list[str]) -> int:
    """``python -m fund_analyzer portfolio my.csv [...]`` — Markowitz/CAPM (§10)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer portfolio",
        description="Mean-variance portfolio analysis of a holdings CSV "
                    "(descriptive; historical-sample estimates, not advice).",
    )
    parser.add_argument("csv", nargs="?", help="path to a holdings CSV (ticker + shares|weight|cost)")
    parser.add_argument("--save", metavar="NAME", help="save this portfolio (positions + snapshot)")
    parser.add_argument("--load", metavar="NAME", help="re-run a saved portfolio instead of a CSV")
    parser.add_argument("--freq", choices=["daily", "weekly", "monthly"], default=None)
    parser.add_argument("--window", default=None, help="history window, e.g. 3y")
    parser.add_argument("--shorts", dest="allow_shorts", action="store_true", default=None)
    parser.add_argument("--no-shorts", dest="allow_shorts", action="store_false", default=None)
    parser.add_argument("--max-weight", type=float, default=None, dest="max_weight")
    parser.add_argument("--rf", type=float, default=None, dest="rf_annual", help="annual risk-free rate")
    parser.add_argument("--proxy", default=None, dest="market_proxy", help="market proxy for beta")
    parser.add_argument("--out", metavar="PATH", help="write an HTML/PDF report")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    from . import paths

    db = paths.history_db_path()
    if args.load:
        saved = history.load_portfolio(db, args.load)
        if not saved:
            print(f"Error: no saved portfolio named {args.load!r}", file=sys.stderr)
            return 1
        csv_text = _positions_to_csv(saved["positions"])
    elif args.csv:
        try:
            with open(args.csv, "r", encoding="utf-8-sig") as fh:
                csv_text = fh.read()
        except OSError as exc:
            print(f"Error: cannot read {args.csv}: {exc}", file=sys.stderr)
            return 1
    else:
        print("Error: provide a CSV path or --load NAME", file=sys.stderr)
        return 1

    overrides = {k: getattr(args, k) for k in
                 ("freq", "window", "allow_shorts", "max_weight", "rf_annual", "market_proxy")
                 if getattr(args, k) is not None}
    from .engine import analyze_portfolio_csv

    print("Analyzing portfolio — fetching market data…")
    result = analyze_portfolio_csv(
        csv_text, **overrides,
        progress=(lambda i, n, label: print(f"  [{i}] {label}", flush=True)) if args.verbose else None)
    if not result.get("ok"):
        print(f"Error: {result.get('error')}", file=sys.stderr)
        return 1
    _print_portfolio_summary(result)

    if args.save:
        history.save_portfolio(db, args.save, result["parsed"]["positions"],
                               as_of=None, fmt=result["parsed"]["format"])
        history.record_portfolio_snapshot(db, args.save, {
            "total_value": result["parsed"].get("total_value"),
            **{k: result["portfolio"].get(k) for k in ("mean_annual", "std_annual", "sharpe", "beta", "effective_n")}})
        print(f"\nSaved portfolio {args.save!r} (+ snapshot) to the history DB.")
    if args.out:
        from .portfolio_report import render_html

        html_text = render_html(result)
        if args.out.lower().endswith(".pdf"):
            from .engine import write_report_pdf

            res = write_report_pdf(html_text, args.out)
            print(f"PDF: {res.path or res.html_path}")
        else:
            with open(args.out, "w", encoding="utf-8") as fh:
                fh.write(html_text)
            print(f"Report written to {args.out}")
    return 0


def _positions_to_csv(positions: list[dict]) -> str:
    """Reconstruct a minimal CSV from saved parsed positions (for --load).

    Emits only the columns the data actually populates, so format detection on
    reload matches the original (shares+cost→C, shares→A, weight→B)."""
    has_shares = any(p.get("shares") is not None for p in positions)
    has_cost = any(p.get("cost_basis") is not None for p in positions)
    if has_shares and has_cost:
        header, cols = "ticker,shares,cost", ("ticker", "shares", "cost_basis")
    elif has_shares:
        header, cols = "ticker,shares", ("ticker", "shares")
    else:
        header, cols = "ticker,weight", ("ticker", "weight")
    lines = [header]
    for p in positions:
        lines.append(",".join(str(p.get(c) if p.get(c) is not None else "") for c in cols))
    return "\n".join(lines)


def _print_portfolio_summary(result: dict) -> None:
    prov = result["provenance"]
    port = result["portfolio"]
    print(f"\nWindow {prov['window']} · {prov['frequency']} · {prov['observations']} obs · "
          f"proxy {prov['market_proxy']} · rF {prov['rf_annual']:.1%}")
    print(f"Portfolio (as held): return {port['mean_annual']:+.1%} ann, "
          f"vol {port['std_annual']:.1%} ann, Sharpe {port['sharpe']:.2f}, "
          f"beta {port['beta'] if port['beta'] is None else round(port['beta'], 2)}, "
          f"effective N {port['effective_n']:.1f}")
    print("\nResolved weights (risky book):")
    for a in result["assets"]:
        print(f"  {a['ticker']:<8} {a['weight']:6.1%}   μ {a['mean_annual']:+.1%}±{a['se_annual']:.1%}  "
              f"σ {a['sigma_annual']:.1%}  β {a['beta'] if a['beta'] is None else round(a['beta'], 2)}")

    def fmt_w(p):
        return ", ".join(f"{t} {w:.0%}" for t, w in sorted(p["weights"].items(), key=lambda kv: -kv[1]) if w > 0.005)

    np_ = result["named_portfolios"]
    print(f"\nMinimum-variance portfolio: {fmt_w(np_['mvp'])}")
    print(f"Tangency (max-Sharpe) portfolio: {fmt_w(np_['tangency'])}")
    print(f"  ⚠ {np_['tangency'].get('note', '')}")
    line = result["efficiency_gap"].get("line")
    if line:
        print(f"\nEfficiency gap: {line}")
    lt = result.get("look_through")
    if lt:
        print(f"\nLook-through: line-item effective N {lt['line_item_effective_n']:.1f} vs "
              f"look-through {lt['look_through_effective_n']:.1f}")
    print(f"\n{result['compliance']['portfolio']}")


def _active_main(argv: list[str]) -> int:
    """``python -m fund_analyzer active FUND`` — allocation vs benchmark (§4).

    Prints active share, the expense-ratio pairing + fee-drag illustration, and
    top over/underweights. Descriptive; not a rebalancing proposal."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer active",
        description="Allocation vs benchmark: active share, fee pairing, and top "
                    "over/underweights (descriptive, not advice).")
    parser.add_argument("fund", help="fund ticker, e.g. ARTSX")
    parser.add_argument("--top", type=int, default=10, metavar="N")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import fund_active_weights

        print(f"Analyzing {args.fund.upper()} vs its benchmark — fetching holdings…")
        a = fund_active_weights(args.fund)
    except (core.FundAnalyzerError, ValueError) as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    _print_active(a, args.top)
    return 0


def _print_active(a: dict, top: int) -> None:
    print(f"\nAllocation vs benchmark — {a['fund']} vs {a['benchmark_symbol']}"
          + (f" ({a['benchmark_name']})" if a.get("benchmark_name") else ""))
    print(f"  {a['summary_line']}")
    if a.get("active_share") is not None:
        print(f"  Active share {a['active_share'] * 100:.0f}% — {a['active_share_read']} "
              "(0% = identical, 100% = no overlap)")
    fd = a.get("fee_drag")
    if fd:
        print(f"  Fee drag: {fd['illustration_note']}")
    print(f"\n  Top overweights (fund − benchmark):")
    for w in a["overweights"][:top]:
        print(f"    {w['symbol']:<8} {w['active_weight'] * 100:+.2f}pp  "
              f"(fund {w['w_fund'] * 100:.2f}% vs bench {w['w_benchmark'] * 100:.2f}%)")
    print(f"  Top underweights:")
    for w in a["underweights"][:top]:
        print(f"    {w['symbol']:<8} {w['active_weight'] * 100:+.2f}pp  "
              f"(fund {w['w_fund'] * 100:.2f}% vs bench {w['w_benchmark'] * 100:.2f}%)")
    if a.get("fund_as_of") or a.get("benchmark_as_of"):
        print(f"\n  As of: fund {a.get('fund_as_of') or 'n/a'} · benchmark {a.get('benchmark_as_of') or 'n/a'}")
    for c in a.get("caveats", []):
        print(f"  · {c}")


def _holding_main(argv: list[str]) -> int:
    """``python -m fund_analyzer holding TICKER --in-fund FUND [--window 1Y]`` —
    single-security detail composed from the fund's holdings analysis (§6)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer holding",
        description="Descriptive analytics for one holding within a fund "
                    "(analyst view, sensitivity, contribution) — not advice.")
    parser.add_argument("symbol", help="the holding's ticker, e.g. NVDA")
    parser.add_argument("--in-fund", required=True, dest="fund", help="the fund it is held in, e.g. QQQ")
    parser.add_argument("--window", default=None, help="price-history window (default from config)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import analyze_holding

        print(f"Analyzing {args.symbol.upper()} within {args.fund.upper()}…")
        d = analyze_holding(args.fund, args.symbol, window=args.window)
    except (core.FundAnalyzerError, ValueError) as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    _print_holding_detail(d)
    return 0


def _print_holding_detail(d: dict) -> None:
    print(f"\n{d['symbol']} — {d.get('name') or ''}  ({d.get('sector') or 'n/a'})")
    print(f"  weight in {d['fund_symbol']}: {_pctv(d.get('weight_in_fund'), signed=False)} · "
          f"price {_num(d.get('price'))} · as of {d.get('as_of') or 'n/a'}")
    if not d.get("analyzable"):
        print("  No security-level analysis available for this line (non-equity / cash).")
        return
    print("\n  Analyst view (third-party opinion, backward-looking targets):")
    print(f"    target {_num(d.get('target'))} ({d.get('target_stat') or 'n/a'}) · "
          f"upside {_pctv(d.get('upside'))} · range {_num(d.get('target_low'))}–{_num(d.get('target_high'))} · "
          f"{d.get('n_analysts') or 0} analysts" + (f" · flags {','.join(d['flags'])}" if d.get("flags") else ""))
    print("\n  Sensitivity (past co-movement, not a forecast):")
    print(f"    beta vs fund {_num(d.get('beta_to_fund'))} (R² {_num(d.get('r2_to_fund'))}) · "
          f"beta vs {d.get('benchmark_symbol')} {_num(d.get('beta_to_benchmark'))} (R² {_num(d.get('r2_to_benchmark'))}) · "
          f"volatility {_pctv(d.get('volatility_annual'), signed=False)}")
    print(f"\n  Contribution to {d['fund_symbol']} over {d['window']}: {_pctv(d.get('contribution'))} "
          f"(return {_pctv(d.get('window_return'))} × weight)")
    if d.get("upside") is not None and d.get("contribution") is not None:
        print(f"    backward vs forward: contributed {_pctv(d['contribution'])} (past {d['window']}) · "
              f"analysts see {_pctv(d['upside'])} upside ahead")
    if d.get("also_held_in"):
        print(f"\n  Also held via: {', '.join(d['also_held_in'])} · "
              f"combined exposure {_pctv(d.get('combined_exposure'), signed=False)}")
    if d.get("fundamentals"):
        f = d["fundamentals"]
        print(f"\n  Fundamentals: P/E {_num(f.get('pe'))} · ROE {_num(f.get('roe'))} · "
              f"net margin {_num(f.get('net_margin'))} · D/E {_num(f.get('debt_equity'))}")
    elif d.get("fundamentals_note"):
        print(f"\n  {d['fundamentals_note']}")
    news = d.get("news") or {}
    if news.get("enabled"):
        print("\n  Recent headlines (third-party titles, verbatim; links shown for attribution):")
        if not news.get("items"):
            print(f"    {news.get('note') or 'none'}")
        for item in news.get("items", []):
            print(f"    · {item['title']}")
            print(f"      {item['publisher']} · {item['published'] or 'date not supplied'} · {item['url']}")
    print()
    for c in d.get("caveats", []):
        print(f"  · {c}")


def _attribution_main(argv: list[str]) -> int:
    """``python -m fund_analyzer attribution FUND [--window 1Y]`` — top
    contributors/detractors to the fund's PAST return (§6, descriptive)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer attribution",
        description="Return attribution: which holdings contributed most/least to "
                    "the fund's return over a window (retrospective, not advice).")
    parser.add_argument("fund", help="fund ticker, e.g. QQQ")
    parser.add_argument("--window", default=None, help="1M/3M/6M/YTD/1Y/3Y (default from config)")
    parser.add_argument("--top", type=int, default=5, metavar="N")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import fund_attribution

        print(f"Computing attribution for {args.fund.upper()} — fetching history…")
        att = fund_attribution(args.fund, window=args.window, top_n=args.top)
    except (core.FundAnalyzerError, ValueError) as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    _print_attribution(att)
    return 0


def _pctv(v, signed=True):
    return "n/a" if v is None else f"{v * 100:{'+' if signed else ''}.1f}%"


def _num(v, places=2):
    return "n/a" if v is None else f"{v:.{places}f}"


def _print_attribution(att: dict) -> None:
    print(f"\n{att['fund']} — return attribution over {att['window']} "
          f"(as of {att.get('as_of') or 'n/a'})")
    fr = att.get("fund_window_return")
    print(f"Fund return over window: {_pctv(fr)} · analyzed coverage "
          f"{_pctv(att.get('analyzed_coverage'), signed=False)}")

    def row(c):
        fwd = f"  [analysts see {_pctv(c['upside'])} ahead]" if c.get("upside") is not None else ""
        return (f"  {c['symbol']:<8} contribution {_pctv(c['contribution'])} "
                f"(weight {_pctv(c['weight'], signed=False)} × return {_pctv(c['window_return'])}){fwd}")

    print(f"\n{att['contributor_label'].title()}:")
    for c in att["top_contributors"]:
        print(row(c))
    print(f"\n{att['detractor_label'].title()}:")
    for c in att["top_detractors"]:
        print(row(c))
    if att.get("residual") is not None:
        print(f"\nOther (unanalyzed tail / residual): {_pctv(att['residual'])}")
    if att.get("excluded"):
        print(f"Excluded (insufficient history): {', '.join(e['symbol'] for e in att['excluded'])}")
    print(f"\n{att['caveat']}")


def _benchmark_debug_main(argv: list[str]) -> int:
    """``python -m fund_analyzer benchmark-debug TICKER`` — print the full trace (§5)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer benchmark-debug",
        description="Show the full four-layer benchmark resolution trace for a fund: "
                    "registry/category/holdings verdicts with sources, the candidate "
                    "R²/tracking-error table, and the final choice with any flags.",
    )
    parser.add_argument("fund", help="fund ticker, e.g. ARTSX")
    parser.add_argument("--top", type=int, default=10, metavar="N",
                        help="holdings to sample for the holdings layer (default 10)")
    parser.add_argument("--json", action="store_true", help="emit the raw resolution JSON")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import benchmark_debug

        payload = benchmark_debug(args.fund, top_n=args.top)
    except (core.FundAnalyzerError, ValueError) as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        import json as _json

        print(_json.dumps(payload, indent=2, default=str))
    else:
        print(format_benchmark_trace(payload))
    return 0


def _report_main(argv: list[str]) -> int:
    """``python -m fund_analyzer report QQQ [...]`` — full research report (§14.5)."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer report",
        description="Build a self-contained HTML research report for a fund.",
    )
    parser.add_argument("fund", help="fund ticker, e.g. QQQ")
    parser.add_argument("--benchmarks", nargs="+", metavar="SYM",
                        help="override benchmark selection (e.g. SPY IWM)")
    parser.add_argument("--window", default=None,
                        help="performance window: 3M/6M/YTD/1Y/3Y/5Y (default from config)")
    parser.add_argument("--out", metavar="PATH", help="output file (default {FUND}_{date}_report.<ext>)")
    parser.add_argument("--format", choices=["html", "pdf", "both"], default="html",
                        help="output format (default html)")
    parser.add_argument("--pdf-engine", choices=["weasyprint", "browser", "playwright"],
                        default=None, help="PDF renderer (default from config: weasyprint)")
    parser.add_argument("--top", type=int, default=10, metavar="N",
                        help="holdings to analyze when the fund has no full holdings file")
    parser.add_argument("--depth", metavar="SPEC", help="issuer-holdings depth, e.g. top25 or 0.9")
    parser.add_argument("--appendix", action="store_true",
                        help="also write a CSV of the holdings table")
    parser.add_argument("--open", action="store_true", dest="open_after",
                        help="open the report in your browser when done")
    parser.add_argument("--yes", action="store_true", help="skip the data-cost confirmation")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import default_report_filename, generate_report

        print(f"Building report for {args.fund.upper()} — this fetches market data…")
        outcome = generate_report(
            args.fund,
            benchmarks=args.benchmarks,
            window=args.window,
            confirm_over_budget=args.yes,
            top_n=args.top,
            depth=_parse_depth(args.depth),
            progress=lambda i, n, label: print(f"  [{i}] {label}", flush=True)
            if args.verbose else None,
        )
        if not outcome.get("available"):
            print(f"Error: {outcome.get('reason')}", file=sys.stderr)
            if outcome.get("over_budget"):
                print("Re-run with --yes to confirm.", file=sys.stderr)
            return 1
        html_text = outcome["html"]
        want_html = args.format in ("html", "both")
        want_pdf = args.format in ("pdf", "both")

        # Resolve the base path/stem for whatever formats are requested.
        base = args.out
        stem = (base.rsplit(".", 1)[0] if base else None) or default_report_filename(
            outcome["fund"], ""
        ).rstrip(".")
        html_path = (
            base if (base and base.lower().endswith(".html"))
            else stem + ".html"
        )
        pdf_path = (
            base if (base and base.lower().endswith(".pdf"))
            else stem + ".pdf"
        )

        opened = None
        if want_html or not want_pdf:
            with open(html_path, "w", encoding="utf-8") as handle:
                handle.write(html_text)
            print(f"Report written to {html_path} ({outcome.get('calls', 0)} data requests)")
            opened = html_path
        if want_pdf:
            from .engine import write_report_pdf

            result = write_report_pdf(html_text, pdf_path, engine=args.pdf_engine)
            if result.ok and result.path:
                print(f"PDF written to {result.path} (engine: {result.engine})")
                opened = result.path
            elif result.ok and result.html_path:  # browser fallback
                print(f"PDF engine unavailable — HTML written to {result.html_path}")
                print(result.reason)
                opened = result.html_path
            else:
                print(f"PDF export failed: {result.reason}", file=sys.stderr)
                return 1
        if args.appendix:
            csv_path = stem + "_holdings.csv"
            report.write_csv_from_result(outcome["data"], csv_path)
            print(f"Appendix written to {csv_path}")
        if args.open_after and opened:
            import webbrowser

            webbrowser.open(f"file://{os.path.abspath(opened)}")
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


def _turnover_main(argv: list[str]) -> int:
    """``python -m fund_analyzer turnover FUND`` — reported + snapshot-derived
    turnover and weight drift, with the interval table (§5). Descriptive only."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer turnover",
        description="Portfolio turnover (manager trading) and weight drift (position-size "
                    "change) for a fund: reported ratio, snapshot-derived active/passive "
                    "decomposition, entries/exits, and the interval table. Not advice.")
    parser.add_argument("fund", help="fund ticker, e.g. QQQ")
    parser.add_argument("--top", type=int, default=10, metavar="N", help="holdings depth (default 10)")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from .engine import compute_fund_turnover

        print(f"Computing turnover for {args.fund.upper()} — this fetches market data…")
        out = compute_fund_turnover(
            args.fund, top_n=args.top,
            progress=(lambda i, n, label: print(f"  [{i}/{n}] {label}", flush=True)) if args.verbose else None)
    except (core.FundAnalyzerError, ValueError) as exc:
        if args.verbose:
            traceback.print_exc()
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    _print_turnover(out)
    return 0


def _print_turnover(out: dict) -> None:
    t = out.get("turnover") or {}
    name = f" — {out['fund_name']}" if out.get("fund_name") else ""
    print(f"\nHoldings changes & turnover for {out.get('fund')}{name}")
    from .turnover import reported_asof_note

    asof = f" ({reported_asof_note(t.get('reported_as_of'))})" if t.get("reported_ratio") is not None else ""
    print(f"  Reported turnover: {t.get('reported_read')}{asof}")
    if t.get("tier") == "snapshot-derived" and t.get("latest"):
        lt = t["latest"]
        pct = lambda x: "n/a" if x is None else f"{x*100:.1f}%"  # noqa: E731
        atv = lt.get("active_turnover_annualized") if lt.get("annualized") else lt.get("active_turnover")
        print(f"\n  Latest interval: {lt.get('interval_label')}")
        print(f"    {lt.get('depth_note')}")
        print(f"    Active turnover (annualized): {pct(atv)}   [manager trading, beyond price]")
        print(f"    Passive drift:                {pct(lt.get('passive_drift'))}   [market movement alone]")
        print(f"    Weight persisted:             {lt.get('stability'):.2f}" if lt.get("stability") is not None else "    Weight persisted: n/a")
        print(f"    Entries/exits: {len(lt.get('entries') or [])} / {len(lt.get('exits') or [])} "
              f"(+{pct(lt.get('entry_weight'))} / -{pct(lt.get('exit_weight'))})")
        if lt.get("entries"):
            print("      new: " + ", ".join(f"{e['symbol']} {pct(e['weight'])}" for e in lt["entries"][:8]))
        if lt.get("exits"):
            print("      exited: " + ", ".join(f"{e['symbol']} {pct(e['weight'])}" for e in lt["exits"][:8]))
        ups = lt.get("top_increases") or []
        downs = lt.get("top_decreases") or []
        if ups:
            print("    Largest active increases: " + ", ".join(f"{m['symbol']} {pct(m['active'])}" for m in ups[:5]))
        if downs:
            print("    Largest active decreases: " + ", ".join(f"{m['symbol']} {pct(m['active'])}" for m in downs[:5]))
        if lt.get("unattributable_weight"):
            print(f"    Unattributable (no interval price data): {pct(lt.get('unattributable_weight'))} of prior weight")
        # interval table
        rows = [it for it in (t.get("intervals") or []) if not it.get("skipped")]
        if len(rows) > 1:
            print("\n  Interval table (annualized active turnover):")
            for it in rows:
                a = it.get("active_turnover_annualized") if it.get("annualized") else it.get("active_turnover")
                print(f"    {it.get('interval_label'):<34} active {pct(a):>8}   passive {pct(it.get('passive_drift')):>8}")
        skipped = [it for it in (t.get("intervals") or []) if it.get("skipped")]
        for it in skipped:
            print(f"    (skipped {it.get('interval_label')}: {it.get('skip_reason')})")
        print(f"\n  {t.get('conclusion')}")
    else:
        print(f"\n  {t.get('insufficient_state')}")
    print(f"\n  Method: {t.get('methodology')}")


def _stock_report_main(argv: list[str]) -> int:
    """``python -m fund_analyzer stock-report TICKER [--out ...]`` — the compact,
    exportable per-stock analysis report (§11). Descriptive, never advice."""
    parser = argparse.ArgumentParser(
        prog="fund_analyzer stock-report",
        description="Per-stock analysis report (identity, transparent evaluation, "
                    "checklist, peers, fundamentals, technicals) — not advice or a rating.")
    parser.add_argument("ticker", help="an equity ticker, e.g. NVDA")
    parser.add_argument("--out", default=None, help="output path (extension picks the format)")
    parser.add_argument("--format", choices=["html", "pdf", "both"], default="html")
    parser.add_argument("--window", default="1Y", help="price-history window (default 1Y)")
    parser.add_argument("--pdf-engine", default="auto", dest="pdf_engine")
    parser.add_argument("--open", action="store_true", dest="open_after")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args(argv)
    _configure_logging(args.verbose)
    try:
        from . import paths
        from .stock_engine import generate_stock_report

        print(f"Building stock report for {args.ticker.upper()} — this fetches market data…")
        outcome = generate_stock_report(
            args.ticker, window=args.window, history_db=str(paths.history_db_path()),
            progress=(lambda i, n, label: print(f"  [{i}/{n}] {label}", flush=True))
            if args.verbose else None)
        if outcome.get("kind") == "redirect":
            print(f"{outcome['reason']}\nRun:  python -m fund_analyzer report {outcome['ticker']}")
            return 2
        if outcome.get("degraded"):
            print("Note: no FMP key configured — a reduced report was produced "
                  "(Yahoo price + analyst targets only).")

        html_text = outcome["html"]
        want_html = args.format in ("html", "both")
        want_pdf = args.format in ("pdf", "both")
        base = args.out
        stem = (base.rsplit(".", 1)[0] if base else None) or outcome["filename_html"].rsplit(".", 1)[0]
        html_path = base if (base and base.lower().endswith(".html")) else stem + ".html"
        pdf_path = base if (base and base.lower().endswith(".pdf")) else stem + ".pdf"

        opened = None
        if want_html or not want_pdf:
            with open(html_path, "w", encoding="utf-8") as handle:
                handle.write(html_text)
            print(f"Report written to {html_path}")
            opened = html_path
        if want_pdf:
            from .engine import write_report_pdf

            result = write_report_pdf(html_text, pdf_path, engine=args.pdf_engine)
            if result.ok and result.path:
                print(f"PDF written to {result.path} (engine: {result.engine})")
                opened = result.path
            elif result.ok and result.html_path:
                print(f"PDF engine unavailable — HTML written to {result.html_path}")
                opened = result.html_path
            else:
                print(f"PDF export failed: {result.reason}", file=sys.stderr)
                return 1
        if args.open_after and opened:
            import webbrowser

            webbrowser.open(f"file://{os.path.abspath(opened)}")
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
    if argv and argv[0] == "screen":
        return _screen_main(argv[1:])
    if argv and argv[0] == "report":
        return _report_main(argv[1:])
    if argv and argv[0] == "stock-report":
        return _stock_report_main(argv[1:])
    if argv and argv[0] == "turnover":
        return _turnover_main(argv[1:])
    if argv and argv[0] == "benchmark-debug":
        return _benchmark_debug_main(argv[1:])
    if argv and argv[0] == "portfolio":
        return _portfolio_main(argv[1:])
    if argv and argv[0] == "attribution":
        return _attribution_main(argv[1:])
    if argv and argv[0] == "holding":
        return _holding_main(argv[1:])
    if argv and argv[0] == "active":
        return _active_main(argv[1:])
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
