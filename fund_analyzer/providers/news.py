"""Recent headlines for one symbol (§B) — titles, attribution and links only.

**What this module is allowed to carry, and nothing else:** the headline
verbatim, the publisher's name, the publication timestamp, and a link to the
publisher's own page. That is the entire feature.

It deliberately does **not** carry article text. Provider payloads often include
a ``text``/``content``/``summary`` field holding a paragraph or the whole story;
:func:`normalize` drops every one of them rather than trying to judge how much
is "short enough" to reproduce. Redistributing a publisher's prose is not ours
to do, the safe amount is zero, and a rule of "zero" is one a test can enforce
where "one short sentence" is not. Nothing here fetches an article page — only
the provider's index endpoint is called, never the ``url`` it hands back.

The app adds no interpretation on top (§B4): no sentiment, no scoring, no
causal narration, and no selection beyond recency. Ordering is newest-first and
the only filters are the configured window, the cap, and de-duplication.

Degradation ladder (§B7): FMP stock-news → yfinance ``.news`` → an unavailable
block carrying the reason. Every step is best-effort; news is additive and must
never break a report.
"""

from __future__ import annotations

import datetime as _dt
import logging
import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

log = logging.getLogger(__name__)

#: Longest string still plausibly a headline. Anything past this is a summary or
#: an article body that leaked into a title field, and is dropped rather than
#: truncated — truncating would break the "verbatim" guarantee (§B2).
MAX_HEADLINE_CHARS = 300

#: Provider fields that may hold article prose. Never read, never stored.
_BODY_FIELDS = ("text", "content", "summary", "description", "body", "snippet",
                "articleText", "fullText")

SOURCE_FMP = "fmp"
SOURCE_YAHOO = "yahoo"

UNAVAILABLE_NOTE = (
    "Recent headlines are unavailable for this security — no news provider "
    "returned results."
)
DISABLED_NOTE = "Recent headlines are switched off in configuration."


@dataclass(frozen=True)
class NewsItem:
    """One headline. Four fields, by design — see the module docstring."""

    title: str          # the publisher's headline, verbatim
    publisher: str      # who published it
    url: str            # link to the publisher's page (navigational only)
    published: str      # ISO-8601 UTC, or "" when the provider omitted it

    def to_dict(self) -> dict[str, Any]:
        return {"title": self.title, "publisher": self.publisher,
                "url": self.url, "published": self.published}


@dataclass
class NewsBlock:
    """The assembled section payload for one symbol."""

    available: bool
    items: list[NewsItem]
    source: str | None          # "fmp" / "yahoo" / None
    fetched_at: str             # when WE fetched, shown beside the headlines
    note: str = ""
    window_days: int = 30
    enabled: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"available": self.available, "source": self.source,
                "fetched_at": self.fetched_at, "note": self.note,
                "window_days": self.window_days, "enabled": self.enabled,
                "items": [i.to_dict() for i in self.items]}


# --- parsing helpers (pure) ---------------------------------------------------


_ISO_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M:%SZ",
    "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d",
)


def parse_timestamp(value: Any) -> _dt.datetime | None:
    """Provider timestamp → aware UTC datetime, or None.

    Handles the three shapes seen in the wild: an epoch integer (yfinance), an
    ISO-ish string with or without a zone (FMP), and a bare date.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        try:
            return _dt.datetime.fromtimestamp(float(value), _dt.timezone.utc)
        except (OverflowError, OSError, ValueError):
            return None
    text = str(value).strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+0000"
    for form in _ISO_FORMATS:
        try:
            parsed = _dt.datetime.strptime(text, form)
        except ValueError:
            continue
        return parsed.replace(tzinfo=_dt.timezone.utc) if parsed.tzinfo is None else \
            parsed.astimezone(_dt.timezone.utc)
    try:                                   # last resort: fromisoformat
        parsed = _dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=_dt.timezone.utc) if parsed.tzinfo is None else \
        parsed.astimezone(_dt.timezone.utc)


_WS = re.compile(r"\s+")
_NONWORD = re.compile(r"[^a-z0-9 ]+")


def title_key(title: str) -> str:
    """Normalized headline used for near-identical de-duplication.

    Wire services re-publish the same story with cosmetic differences —
    smart quotes, a trailing outlet name, different casing. Comparing on a
    lowercase alphanumeric-only form catches those without any fuzzy matching,
    so the result is deterministic.
    """
    lowered = title.lower().replace("’", "'").replace("‘", "'")
    stripped = _NONWORD.sub(" ", lowered)
    return _WS.sub(" ", stripped).strip()


def _is_http_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def normalize(raw_items: Iterable[Mapping[str, Any]], source: str) -> list[NewsItem]:
    """Provider rows → :class:`NewsItem` list, dropping anything unusable.

    Every field not in the four-field contract is discarded here — in
    particular each of :data:`_BODY_FIELDS`, which is why no article prose can
    reach the report even if a provider starts returning more of it.
    """
    out: list[NewsItem] = []
    for row in raw_items or []:
        if not isinstance(row, Mapping):
            continue
        # yfinance nests the payload under "content" on newer versions.
        inner = row.get("content") if isinstance(row.get("content"), Mapping) else row
        title = str(inner.get("title") or row.get("title") or "").strip()
        if not title or len(title) > MAX_HEADLINE_CHARS:
            continue
        url = _extract_url(inner, row)
        if not url or not _is_http_url(url):
            continue                      # a headline we cannot attribute by link
        publisher = _extract_publisher(inner, row)
        stamp = parse_timestamp(
            inner.get("pubDate") or inner.get("publishedDate") or row.get("publishedDate")
            or row.get("providerPublishTime") or row.get("date") or inner.get("displayTime")
        )
        out.append(NewsItem(
            title=title,
            publisher=publisher or "Unknown publisher",
            url=url,
            published=stamp.isoformat() if stamp else "",
        ))
    log.debug("normalized %d/%d news rows from %s", len(out), len(list(raw_items or [])), source)
    return out


def _extract_url(inner: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    for candidate in (inner.get("url"), row.get("url"), row.get("link"),
                      (inner.get("canonicalUrl") or {}).get("url")
                      if isinstance(inner.get("canonicalUrl"), Mapping) else None,
                      (inner.get("clickThroughUrl") or {}).get("url")
                      if isinstance(inner.get("clickThroughUrl"), Mapping) else None):
        if candidate:
            return str(candidate).strip()
    return ""


def _extract_publisher(inner: Mapping[str, Any], row: Mapping[str, Any]) -> str:
    provider = inner.get("provider")
    if isinstance(provider, Mapping) and provider.get("displayName"):
        return str(provider["displayName"]).strip()
    for candidate in (inner.get("site"), row.get("site"), row.get("publisher"),
                      inner.get("publisher")):
        if candidate:
            return str(candidate).strip()
    return ""


# --- filtering / ordering (pure) ----------------------------------------------


def within_window(items: Sequence[NewsItem], *, now: _dt.datetime,
                  window_days: int) -> list[NewsItem]:
    """Drop anything older than the window. Undated items are kept.

    An undated headline cannot be proven stale, and silently dropping it would
    hide a story the provider did return; it sorts last instead.
    """
    cutoff = now - _dt.timedelta(days=max(0, int(window_days)))
    kept = []
    for item in items:
        stamp = parse_timestamp(item.published)
        if stamp is None or stamp >= cutoff:
            kept.append(item)
    return kept


def dedupe(items: Sequence[NewsItem]) -> list[NewsItem]:
    """Drop repeats — same URL, or a near-identical headline (§B1)."""
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[NewsItem] = []
    for item in items:
        url_key = item.url.split("?")[0].rstrip("/").lower()
        key = title_key(item.title)
        if url_key in seen_urls or key in seen_titles:
            continue
        seen_urls.add(url_key)
        seen_titles.add(key)
        out.append(item)
    return out


def order_and_cap(items: Sequence[NewsItem], count: int) -> list[NewsItem]:
    """Newest first, capped. Undated items sort last, then by title (stable)."""
    def sort_key(item: NewsItem):
        stamp = parse_timestamp(item.published)
        return (0 if stamp else 1,
                -(stamp.timestamp()) if stamp else 0.0,
                item.title)

    return sorted(items, key=sort_key)[:max(0, int(count))]


def select(raw_items: Iterable[Mapping[str, Any]], source: str, *,
           now: _dt.datetime, window_days: int, count: int) -> list[NewsItem]:
    """The whole pure pipeline: normalize → window → dedupe → order → cap."""
    items = normalize(raw_items, source)
    items = within_window(items, now=now, window_days=window_days)
    return order_and_cap(dedupe(items), count)


# --- providers ----------------------------------------------------------------


def fmp_news(fmp_client: Any, symbol: str, limit: int) -> list[Mapping[str, Any]] | None:
    """FMP stock-news rows, or None when unavailable/gated/empty."""
    if fmp_client is None or not getattr(fmp_client, "available", lambda: False)():
        return None
    getter = getattr(fmp_client, "get_stock_news", None)
    if getter is None:
        return None
    try:
        rows = getter(symbol, limit)
    except Exception:  # noqa: BLE001 — news is additive; never break the report
        log.debug("FMP news failed for %s", symbol, exc_info=True)
        return None
    return list(rows) if rows else None


def yahoo_news(symbol: str, ticker_factory: Any = None) -> list[Mapping[str, Any]] | None:
    """yfinance ``.news`` rows, or None. The fallback rung of the ladder."""
    try:
        if ticker_factory is None:  # pragma: no cover - exercised via injection
            import yfinance

            ticker_factory = yfinance.Ticker
        rows = getattr(ticker_factory(symbol), "news", None)
    except Exception:  # noqa: BLE001
        log.debug("yfinance news failed for %s", symbol, exc_info=True)
        return None
    return list(rows) if rows else None


def fetch_news(
    symbol: str,
    *,
    fmp_client: Any = None,
    yahoo_factory: Any = None,
    cache: Any = None,
    enabled: bool = True,
    count: int = 8,
    window_days: int = 30,
    ttl_minutes: int = 45,
    now: _dt.datetime | None = None,
) -> NewsBlock:
    """Headlines for ``symbol`` down the FMP → yfinance → unavailable ladder.

    Caches the *selected* items per symbol for ``ttl_minutes`` so repeated
    report builds within a session neither re-hit the provider nor shuffle the
    headline set underneath the reader.
    """
    stamp = now or _dt.datetime.now(_dt.timezone.utc)
    fetched_at = stamp.replace(microsecond=0).isoformat()
    if not enabled:
        return NewsBlock(False, [], None, fetched_at, DISABLED_NOTE, window_days, enabled=False)

    cache_key = f"news:{symbol.upper()}:{count}:{window_days}"
    if cache is not None:
        try:
            cached = cache.get(cache_key, max(0.0, float(ttl_minutes) * 60.0))
        except Exception:  # noqa: BLE001
            cached = None
        if cached:
            items = [NewsItem(**row) for row in cached.get("items", [])]
            return NewsBlock(bool(items), items, cached.get("source"),
                             cached.get("fetched_at", fetched_at),
                             "" if items else UNAVAILABLE_NOTE, window_days)

    # Over-fetch a little: window filtering and de-duplication both shrink the
    # set, and asking for exactly `count` would under-fill the section.
    raw = fmp_news(fmp_client, symbol, max(count * 3, 20))
    source = SOURCE_FMP if raw else None
    if not raw:
        raw = yahoo_news(symbol, yahoo_factory)
        source = SOURCE_YAHOO if raw else None
    if not raw:
        return NewsBlock(False, [], None, fetched_at, UNAVAILABLE_NOTE, window_days)

    items = select(raw, source or "", now=stamp, window_days=window_days, count=count)
    if cache is not None:
        try:
            cache.set(cache_key, {"items": [i.to_dict() for i in items],
                                  "source": source, "fetched_at": fetched_at})
        except Exception:  # noqa: BLE001
            log.debug("news cache write failed for %s", symbol, exc_info=True)
    note = "" if items else (
        "No headlines published for this security in the last "
        f"{window_days} days.")
    return NewsBlock(bool(items), items, source, fetched_at, note, window_days)
