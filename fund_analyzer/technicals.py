"""Technical indicators — descriptive only (pure), §7.

Language is strictly descriptive ("trades 4% below its 200-day average"); there
is no signal-speak ("breakout", "buy signal") anywhere. Every function returns
plain numbers/states from a price series; the report phrases them neutrally and
attaches the standing note that technical indicators describe past price action.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd

TECHNICAL_NOTE = (
    "Technical indicators describe past price action; they are not signals or "
    "predictions."
)


def sma(prices: pd.Series, window: int) -> float | None:
    """Simple moving average of the last ``window`` closes."""
    s = pd.Series(prices).dropna()
    if len(s) < window:
        return None
    return float(s.iloc[-window:].mean())


def rsi(prices: pd.Series, period: int = 14) -> float | None:
    """Wilder's RSI(14) on daily closes (0–100). None if too short."""
    s = pd.Series(prices).dropna()
    if len(s) < period + 1:
        return None
    delta = s.diff().dropna()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    # Wilder's smoothing (EMA with alpha = 1/period)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False).mean().iloc[-1]
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False).mean().iloc[-1]
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return float(100.0 - 100.0 / (1.0 + rs))


def macd_state(prices: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> dict[str, Any] | None:
    """MACD line, signal line, histogram, and whether MACD is above its signal.
    Reported descriptively ('MACD is above/below its signal line')."""
    s = pd.Series(prices).dropna()
    if len(s) < slow + signal:
        return None
    ema_fast = s.ewm(span=fast, adjust=False).mean()
    ema_slow = s.ewm(span=slow, adjust=False).mean()
    macd = ema_fast - ema_slow
    sig = macd.ewm(span=signal, adjust=False).mean()
    m, g = float(macd.iloc[-1]), float(sig.iloc[-1])
    return {"macd": m, "signal": g, "histogram": m - g, "above_signal": m > g}


def momentum_12_1(prices: pd.Series) -> float | None:
    """12-1 momentum: total return from ~12 months ago to ~1 month ago
    (skips the most recent month, the standard construction)."""
    s = pd.Series(prices).dropna()
    if len(s) < 260:
        return None
    p_12m = float(s.iloc[-252])
    p_1m = float(s.iloc[-21])
    if p_12m <= 0:
        return None
    return p_1m / p_12m - 1.0


def atr(high_low_close, period: int = 14):  # pragma: no cover - needs OHLC
    """ATR is defined on OHLC; we only have close, so volatility stands in."""
    return None


def annualized_vol_from_prices(prices: pd.Series, periods_per_year: float = 252.0) -> float | None:
    s = pd.Series(prices).dropna()
    if len(s) < 2:
        return None
    rets = s.pct_change().dropna()
    if len(rets) < 2:
        return None
    return float(rets.std(ddof=1) * np.sqrt(periods_per_year))


def fifty_two_week(prices: pd.Series) -> dict[str, Any] | None:
    """52-week high, low, current, and the position between them (0–1)."""
    s = pd.Series(prices).dropna()
    if s.empty:
        return None
    window = s.iloc[-252:] if len(s) >= 252 else s
    hi, lo, cur = float(window.max()), float(window.min()), float(s.iloc[-1])
    pos = (cur - lo) / (hi - lo) if hi > lo else None
    return {"high": hi, "low": lo, "current": cur, "position": pos,
            "pct_from_high": (cur / hi - 1.0) if hi > 0 else None,
            "pct_from_low": (cur / lo - 1.0) if lo > 0 else None}


@dataclass
class Technicals:
    price: float | None
    sma50: float | None
    sma200: float | None
    above_200dma: bool | None
    pct_from_200dma: float | None
    cross_state: str | None          # "50DMA above 200DMA" | "50DMA below 200DMA"
    rsi14: float | None
    macd_above_signal: bool | None
    momentum_12_1: float | None
    volatility_annual: float | None
    week52: dict[str, Any] | None

    def to_dict(self) -> dict[str, Any]:
        return {"price": self.price, "sma50": self.sma50, "sma200": self.sma200,
                "above_200dma": self.above_200dma, "pct_from_200dma": self.pct_from_200dma,
                "cross_state": self.cross_state, "rsi14": self.rsi14,
                "macd_above_signal": self.macd_above_signal, "momentum_12_1": self.momentum_12_1,
                "volatility_annual": self.volatility_annual, "week52": self.week52,
                "note": TECHNICAL_NOTE}


def compute_technicals(prices: pd.Series | None) -> Technicals:
    """Assemble the descriptive technical strip (§7). All fields n/a-safe."""
    if prices is None or len(pd.Series(prices).dropna()) < 2:
        return Technicals(None, None, None, None, None, None, None, None, None, None, None)
    s = pd.Series(prices).dropna()
    price = float(s.iloc[-1])
    s50, s200 = sma(s, 50), sma(s, 200)
    above = (price > s200) if s200 is not None else None
    pct200 = (price / s200 - 1.0) if s200 else None
    cross = None
    if s50 is not None and s200 is not None:
        cross = "50-day average above 200-day average" if s50 > s200 else "50-day average below 200-day average"
    macd = macd_state(s)
    return Technicals(
        price=price, sma50=s50, sma200=s200, above_200dma=above, pct_from_200dma=pct200,
        cross_state=cross, rsi14=rsi(s), macd_above_signal=(macd["above_signal"] if macd else None),
        momentum_12_1=momentum_12_1(s), volatility_annual=annualized_vol_from_prices(s),
        week52=fifty_two_week(s))
