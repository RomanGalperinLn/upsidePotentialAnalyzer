"""Report rendering: plain-text (v1/v2) and the full HTML research report (v4).

``report.py`` became this package when the v4 research report arrived. Every
previously-importable name is re-exported here, so existing call sites
(``from . import report; report.render_report(...)``, ``report.write_csv``,
``report.render_overlap``, …) keep working unchanged.
"""

from .builder import write_csv_from_result  # noqa: F401
from .text import (  # noqa: F401  (re-exported for backwards compatibility)
    DISCLAIMER,
    FOOTNOTE_DISPERSION,
    FOOTNOTE_FEW_ANALYSTS,
    FOOTNOTE_SUSPECT,
    FOOTNOTE_TARGETS_DISAGREE,
    STALENESS_NOTE,
    render_delta_line,
    render_mode_block,
    render_overlap,
    render_report,
    render_screen,
    render_table,
    to_dict,
    write_csv,
    write_json,
)

__all__ = [
    "write_csv_from_result",
    "DISCLAIMER",
    "FOOTNOTE_DISPERSION",
    "FOOTNOTE_FEW_ANALYSTS",
    "FOOTNOTE_SUSPECT",
    "FOOTNOTE_TARGETS_DISAGREE",
    "STALENESS_NOTE",
    "render_delta_line",
    "render_mode_block",
    "render_overlap",
    "render_report",
    "render_screen",
    "render_table",
    "to_dict",
    "write_csv",
    "write_json",
]
