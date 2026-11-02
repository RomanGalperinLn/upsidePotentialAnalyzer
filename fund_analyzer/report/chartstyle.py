"""The one visual language every figure in the app is drawn in (§2.3).

Charts that each pick their own font sizes and colours read as a pile of
screenshots rather than one document, so every knob lives here and nothing
downstream calls matplotlib's defaults:

* **Palette.** Dark ink on white — the report is printed. A named series keeps
  its colour in every figure (:func:`series_color`), so "the blue line" means
  the same thing on page 2 and page 6.
* **Type scale.** Four sizes only (:data:`FONT_TITLE` … :data:`FONT_ANNOTATION`),
  all chosen to stay legible after the figure is scaled into the print column.
  The old source line was 6.5pt, which landed at roughly 5pt on paper.
* **Title + subtitle.** :func:`finish` gives every figure a title and a subtitle
  band carrying source, window and as-of. A chart seen alone in a PDF has to
  say what it is and where its numbers came from.
* **Deterministic.** No randomness and no PNG metadata, so two builds over
  identical data are byte-identical (§14.6).
"""

from __future__ import annotations

import base64
import io
from typing import Any

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

DEFAULT_DPI = 150

# --- palette ------------------------------------------------------------------

#: The subject series (fund or stock) is always this colour.
FUND_COLOR = "#1f4e79"
#: Reference series, in assignment order.
BENCH_COLORS = ("#c1121f", "#2a9d8f", "#e09f3e", "#6a4c93")
POSITIVE = "#2a7f45"
NEGATIVE = "#b3261e"
NEUTRAL = "#5a6472"
GRID = "#d8dce2"
INK = "#1c1e21"
SUBTITLE_INK = "#5a6472"

#: Every colour a figure may use, for the shared-palette assertion (§3.3).
PALETTE: tuple[str, ...] = (
    FUND_COLOR, *BENCH_COLORS, POSITIVE, NEGATIVE, NEUTRAL, GRID, INK,
)

# --- type scale ---------------------------------------------------------------

FONT_TITLE = 12.0
FONT_SUBTITLE = 8.5        # was 6.5 — illegible once scaled into the print column
FONT_AXIS_LABEL = 9.0
FONT_TICK = 8.0
FONT_LEGEND = 8.0
FONT_ANNOTATION = 7.0

#: Smallest size any figure may use. Anything below this is unreadable on paper.
MIN_LEGIBLE_FONT = 7.0

#: What the price-derived charts are drawn from, stated in every subtitle.
SOURCE_PRICES = "Yahoo Finance adjusted close (dividends reinvested)"
SOURCE_COMPUTED = "Computed from the report's own figures"

_PALETTE_CACHE: dict[str, str] = {}


def series_color(name: str, fund: str | None = None) -> str:
    """Stable colour for a named series across every chart in the report."""
    if fund is not None and name == fund:
        return FUND_COLOR
    if name not in _PALETTE_CACHE:
        _PALETTE_CACHE[name] = BENCH_COLORS[len(_PALETTE_CACHE) % len(BENCH_COLORS)]
    return _PALETTE_CACHE[name]


def reset_palette() -> None:
    """Clear cached colours (keeps successive builds deterministic)."""
    _PALETTE_CACHE.clear()


# --- figure plumbing ----------------------------------------------------------


def new_figure(width: float = 9.0, height: float = 4.4) -> tuple[Figure, Any]:
    """A blank figure already wearing the house style."""
    figure = Figure(figsize=(width, height), facecolor="white")
    axes = figure.add_subplot(111)
    axes.set_facecolor("white")
    for spine in ("top", "right"):
        axes.spines[spine].set_visible(False)
    for spine in ("left", "bottom"):
        axes.spines[spine].set_color(GRID)
    axes.tick_params(colors=INK, labelsize=FONT_TICK)
    axes.grid(True, color=GRID, linewidth=0.6, alpha=0.8)
    axes.set_axisbelow(True)
    return figure, axes


def subtitle_text(
    note: str = "", *, source: str = SOURCE_PRICES,
    window: str | None = None, as_of: str | None = None,
) -> str:
    """Compose the subtitle band: ``note · Source: X · Window: 1Y · as of D``.

    Source is never optional — a figure that cannot say where its numbers came
    from should not be in a research document.
    """
    bits = [note.strip().rstrip(".") if note else "", f"Source: {source}"]
    if window:
        bits.append(f"Window: {window}")
    if as_of:
        bits.append(f"as of {as_of}")
    return " · ".join(b for b in bits if b)


def finish(
    figure: Figure, axes: Any, title: str, *, note: str = "",
    source: str = SOURCE_PRICES, window: str | None = None,
    as_of: str | None = None, dpi: int = DEFAULT_DPI,
) -> str:
    """Stamp the title + subtitle band and render to base64 PNG.

    The subtitle sits directly under the title in axes coordinates (not as a
    figure footer), so it travels with the chart when the image is scaled — the
    previous figure-footer placement shrank with the page.
    """
    axes.set_title(title, color=INK, fontsize=FONT_TITLE, loc="left", pad=22)
    axes.text(
        0.0, 1.012, subtitle_text(note, source=source, window=window, as_of=as_of),
        transform=axes.transAxes, ha="left", va="bottom",
        fontsize=FONT_SUBTITLE, color=SUBTITLE_INK,
    )
    figure.tight_layout()
    return to_base64(figure, dpi)


def to_base64(figure: Figure, dpi: int = DEFAULT_DPI) -> str:
    """Render once to PNG and base64-encode, stripping non-deterministic metadata."""
    buffer = io.BytesIO()
    FigureCanvasAgg(figure)
    # metadata Software=None: matplotlib otherwise stamps its version into the
    # PNG, which would make byte-comparison across builds fail (§14.6).
    figure.savefig(
        buffer, format="png", dpi=dpi, facecolor="white",
        bbox_inches="tight", metadata={"Software": None},
    )
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def placeholder(title: str, message: str, dpi: int = DEFAULT_DPI,
                *, source: str = SOURCE_PRICES) -> str:
    """A labeled 'no data' panel — never a broken or empty image."""
    figure, axes = new_figure(height=2.6)
    axes.grid(False)
    axes.set_xticks([])
    axes.set_yticks([])
    axes.text(
        0.5, 0.5, message, ha="center", va="center",
        color=NEUTRAL, fontsize=10, transform=axes.transAxes, wrap=True,
    )
    return finish(figure, axes, title, note="No data for this window",
                  source=source, dpi=dpi)
