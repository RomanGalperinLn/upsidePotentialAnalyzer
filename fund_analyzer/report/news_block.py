"""The Recent-headlines block (§B) — one component, two surfaces.

Renders the same markup for the stock report and the holding-detail view, so
the two can never drift. Each entry is exactly a headline, its publisher, its
timestamp and a link; there is no body text, no summary, no sentiment, no
ranking and no commentary of any kind (§B2, §B4).

**The links are the one deliberate exception to the offline rule.** Every other
``http`` reference is banned from these documents because a *loaded* resource
(an ``img``/``script``/``link``) would make the PDF depend on the network. A
headline's ``<a href>`` is navigational: nothing is fetched while rendering,
the document still prints identically offline, and without it the attribution
would be a dead name. Each anchor carries ``rel="noopener noreferrer"`` and is
confined to this block, which :func:`report.pdf.assert_offline` enforces from
both directions.
"""

from __future__ import annotations

from html import escape
from typing import Any, Mapping

#: Marks the anchors that are allowed to be external. The offline assertion
#: looks for this class, so a stray link anywhere else still fails the gate.
NEWS_LINK_CLASS = "news-link"

#: Wrapper class delimiting the region where external anchors are permitted.
NEWS_SECTION_CLASS = "news"

HEADING = "Recent headlines (third-party)"

INTRO = (
    "Headlines published about this security, newest first. Titles are the "
    "publishers' own, shown verbatim with attribution and a link to the "
    "source; no article text is reproduced and no interpretation, scoring or "
    "selection beyond recency is applied."
)

NEWS_METHODOLOGY = (
    "Recent headlines: fetched per symbol from the news provider (FMP, falling "
    "back to Yahoo), filtered to the configured window, de-duplicated by link "
    "and by near-identical title, ordered newest-first and capped. Headlines "
    "are third-party titles displayed verbatim with attribution and a link; no "
    "article text is stored or reproduced, and no sentiment or ranking is "
    "derived from them. A report bakes in the headlines as of its generation "
    "time, which is shown beside the heading — so two runs minutes apart can "
    "legitimately differ in this section and nowhere else."
)


def _esc(value: Any) -> str:
    return escape("" if value is None else str(value))


def _stamp(published: str) -> str:
    """``2026-07-20T14:30:00+00:00`` → ``2026-07-20 14:30 UTC``."""
    if not published:
        return "date not supplied"
    text = str(published)
    date_part, _, rest = text.partition("T")
    if not rest:
        return date_part
    return f"{date_part} {rest[:5]} UTC"


def render_news(block: Mapping[str, Any] | None) -> list[str]:
    """The section's HTML fragments, or ``[]`` when news is switched off.

    An enabled-but-empty block still renders its heading and one explanatory
    line — the reader should be able to tell "nothing was published" apart from
    "this report does not do headlines" (§2.1).
    """
    if not block or not block.get("enabled", True):
        return []
    out = [f"<section class='{NEWS_SECTION_CLASS}'>",
           f"<h2>{_esc(HEADING)}</h2>"]
    items = block.get("items") or []
    fetched = block.get("fetched_at")
    window = block.get("window_days")
    intro = INTRO
    if window:
        intro += f" Window: the last {window} days."
    if fetched:
        intro += f" Fetched {_stamp(fetched)}."
    out.append(f"<p class='section-intro'>{_esc(intro)}</p>")

    if not items:
        out.append(f"<p class='thin-note'>{_esc(block.get('note') or '')}</p>")
        out.append("</section>")
        return out

    out.append("<ul class='newslist'>")
    for item in items:
        url = str(item.get("url") or "")
        title = _esc(item.get("title"))
        # The title is the link text so the anchor is meaningful in the PDF's
        # link layer and to a screen reader.
        link = (f"<a class='{NEWS_LINK_CLASS}' href='{_esc(url)}' "
                f'rel="noopener noreferrer" target="_blank">{title}</a>')
        out.append(
            "<li class='newsitem'>"
            f"<span class='newstitle'>{link}</span>"
            f"<span class='newsmeta'>{_esc(item.get('publisher'))}"
            f" · {_esc(_stamp(str(item.get('published') or '')))}</span>"
            "</li>"
        )
    out.append("</ul>")
    out.append(f"<p class='thin-note'>Headlines and publisher names are the property "
               f"of their respective owners, linked for identification and "
               f"attribution.</p>")
    out.append("</section>")
    return out


NEWS_CSS = """
.news .newslist{list-style:none;margin:10px 0 0;padding:0}
.news .newsitem{padding:7px 0 7px 12px;border-left:2px solid var(--rule);margin-bottom:7px}
.news .newstitle{display:block;font-size:13px;line-height:1.35}
.news .newstitle a{color:var(--accent);text-decoration:none}
.news .newstitle a:hover{text-decoration:underline}
.news .newsmeta{display:block;font-size:11px;color:var(--muted);margin-top:2px}
@media print{
  .news .newsitem{break-inside:avoid;page-break-inside:avoid}
  /* Keep links visibly distinct on paper: the shared print rule flattens all
     anchors to body ink, but these carry the attribution. */
  .news .newstitle a{color:var(--accent);text-decoration:underline}
}
"""
