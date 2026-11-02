"""§4.2 empirical gap-fill measurement — run WITH a TWELVEDATA_API_KEY.

Counts, over a sample of symbols (benchmark proxies + a few thin international
listings), how many CURRENT PRICES the primary providers (Yahoo/FMP) return as
n/a that Twelve Data then resolves. Prints the honest before/after count — if
Twelve Data fills "almost none", it says so.

    TWELVEDATA_API_KEY=... .venv/bin/python tools/measure_twelvedata_gapfill.py
"""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from fund_analyzer.cache import Cache
from fund_analyzer.config import Config
from fund_analyzer.engine import build_twelvedata_client
from fund_analyzer.providers.marketdata import MarketDataProvider

# benchmark proxies + a sample of thin / non-US listings likely to be n/a on Yahoo
SAMPLE = ["VTI", "IWO", "ACWX", "AGG",                     # benchmark proxies
          "0700.HK", "TCEHY", "NESN.SW", "MC.PA", "005930.KS", "RELIANCE.NS"]

def main():
    cfg = Config()
    td = build_twelvedata_client(cfg)
    if td is None or not td.available():
        print("TWELVEDATA_API_KEY not set — cannot measure live. Mechanism is wired; "
              "set the key and re-run. (0 gap-fills possible without a key.)")
        return
    market = MarketDataProvider(cache=Cache())
    na_before = filled = 0
    for sym in SAMPLE:
        primary = None
        hist = market.get_price_history(sym)
        if hist and hist.get("total_return") is not None and not hist["total_return"].empty:
            primary = float(hist["total_return"].iloc[-1])
        if primary is not None:
            print(f"  {sym:14s} primary OK ({primary:.2f}) — TD not consulted")
            continue
        na_before += 1
        td_price = td.get_price(sym)
        if td_price is not None:
            filled += 1
            print(f"  {sym:14s} primary n/a → Twelve Data filled {td_price:.2f}")
        else:
            print(f"  {sym:14s} primary n/a → Twelve Data also n/a")
    print(f"\nprimary-n/a: {na_before} · Twelve Data filled: {filled} · "
          f"credits used: {td.status()['credits_used']}")
    if na_before and filled == 0:
        print("Honest result: Twelve Data filled NONE of the primary gaps in this sample.")

if __name__ == "__main__":
    main()
