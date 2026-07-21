"""Fund Upside Analyzer — CustomTkinter desktop front end.

A thin presentation shell over the analysis engine. It imports the engine's
single ``analyze_fund`` entry point (and nothing else from it — no yfinance,
no blend math) and delegates every non-widget decision to
:mod:`fund_gui_logic`. All network work runs on a daemon worker thread that
talks to the UI exclusively through a :class:`queue.Queue`; the main thread
drains it on a ``after(100, …)`` poll loop.

Run: ``python fund_gui.py``.
"""

from __future__ import annotations

# matplotlib backend MUST be selected before any pyplot/backend import, or a
# frozen build can drag in Qt or fail headless. (Hidden layer §2.)
import matplotlib

matplotlib.use("TkAgg")
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg  # noqa: E402
from matplotlib.figure import Figure  # noqa: E402

import logging  # noqa: E402
import os  # noqa: E402
import queue  # noqa: E402
import sys  # noqa: E402
import threading  # noqa: E402
import tkinter as tk  # noqa: E402
from logging.handlers import RotatingFileHandler  # noqa: E402
from pathlib import Path  # noqa: E402
from tkinter import filedialog, ttk  # noqa: E402
from typing import Any, Callable  # noqa: E402

import customtkinter as ctk  # noqa: E402

# Engine facade — the GUI's ONLY window into the analysis package. History
# reads also go through engine wrappers so no other module is imported.
from fund_analyzer import analyze_fund  # noqa: E402
from fund_analyzer.engine import (  # noqa: E402
    compare_funds,
    default_report_filename,
    default_report_name,
    fetch_signals,
    history_runs,
    list_history_funds,
    write_html_report,
)
from fund_gui_logic import (  # noqa: E402
    CAVEAT_FOOTER,
    LOW_COVERAGE_WARNING,
    NO_TARGETS_MESSAGE,
    augment_error,
    chart_series,
    compare_chart_series,
    coverage_line,
    coverage_of_top_n,
    default_export_name,
    delta_line,
    done_message,
    drain_scoped,
    effective_n_line,
    history_chart_series,
    history_table_rows,
    error_message,
    fmt_money,
    fmt_upside,
    fmt_weight,
    is_low_coverage,
    MODE_LABELS,
    mode_caveat_text,
    mode_chart_series,
    mode_summary_line,
    normalize_input,
    overlap_headline,
    progress_message,
    row_marker,
    row_marker_ext,
    SCREENER_COLUMNS,
    screener_csv_text,
    screener_row_values,
    screener_sort_rows,
    signal_component_rows,
    signal_holding_row,
    signal_score_cell,
    signals_rollup_line,
    signals_tally_line,
    SIGNALS_CAVEAT,
    status_fetching,
    summary_line,
    whisker_series,
    write_result_csv,
)

log = logging.getLogger(__name__)

APP_NAME = "FundAnalyzer"

# --- Palette ---------------------------------------------------------------

ACCENT = "#3b8ed0"       # blended-value marker + selection
GREEN = "#2fbf71"        # upside >= 0
RED = "#e05252"          # upside < 0
PANEL_BG = "#2b2b2b"     # table + figure background
PANEL_FG = "#dce4ee"     # light foreground
MUTED_FG = "#8a9099"     # dim caveat text
ERROR_FG = "#e05252"
HEADING_BG = "#333333"
WARNING_FG = "#f0a83c"   # amber


# --- Environment plumbing (§7, §9) ----------------------------------------


def is_frozen() -> bool:
    """True when running inside a PyInstaller bundle."""
    return getattr(sys, "frozen", False)


def resource_path(relative: str) -> Path:
    """Resolve a bundled asset, honoring PyInstaller's ``_MEIPASS``."""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent
    return root / relative


def app_data_dir() -> Path:
    """Writable per-user data dir — ``%LOCALAPPDATA%/FundAnalyzer`` on Windows.

    Never next to the exe: a frozen app under Program Files is read-only. Falls
    back to a home-directory dotfolder on non-Windows dev machines.
    """
    base = os.getenv("LOCALAPPDATA")
    if base:
        return Path(base) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def configure_logging() -> Path:
    """Route logging to a rotating file (``--windowed`` has no stdout, §9)."""
    log_dir = app_data_dir() / "logs"
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = RotatingFileHandler(
            log_dir / "fundanalyzer.log",
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
    except OSError:
        # Last-resort: a frozen app must still start even if the log dir is
        # unwritable. Fall back to stderr (harmless when there's no console).
        handler = logging.StreamHandler()
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    )
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(handler)
    # Yahoo/yfinance chatter is handled at the engine layer; keep it quiet.
    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    return log_dir


def enable_dpi_awareness() -> None:
    """Crisp text on scaled (125%/150%) Windows displays (§7)."""
    if sys.platform == "win32":
        try:
            import ctypes

            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001 — never let this stop startup
            pass


class _SignalsSink:
    """UISink adapter routing 'signals'-scope messages to the Signals panel."""

    def __init__(self, app: "FundAnalyzerApp") -> None:
        self._app = app

    def on_progress(self, i: int, n: int, symbol: str) -> None:
        self._app._on_signals_progress(i, n, symbol)

    def on_done(self, payload: dict) -> None:
        self._app._on_signals_done(payload)

    def on_error(self, message: str) -> None:
        self._app._on_signals_error(message)


class _ReportSink:
    """UISink adapter routing 'report'-scope messages to the export flow."""

    def __init__(self, app: "FundAnalyzerApp") -> None:
        self._app = app

    def on_progress(self, i: int, n: int, label: str) -> None:
        self._app._on_report_progress(i, n, label)

    def on_done(self, outcome: dict) -> None:
        self._app._on_report_done(outcome)

    def on_error(self, message: str) -> None:
        self._app._on_report_error(message)


class _ScreenerSink:
    """UISink adapter routing 'screener'-scope messages to the Screener tab."""

    def __init__(self, app: "FundAnalyzerApp") -> None:
        self._app = app

    def on_progress(self, i: int, n: int, symbol: str) -> None:
        self._app._on_screener_progress(i, n, symbol)

    def on_done(self, outcome: dict) -> None:
        self._app._on_screener_done(outcome)

    def on_error(self, message: str) -> None:
        self._app._on_screener_error(message)


class _CompareSink:
    """UISink adapter routing 'compare'-scope messages to the Compare tab."""

    def __init__(self, app: "FundAnalyzerApp") -> None:
        self._app = app

    def on_progress(self, i: int, n: int, symbol: str) -> None:
        """Compare runs emit no per-holding progress; ignore defensively."""

    def on_done(self, result: dict) -> None:
        self._app._on_compare_done(result)

    def on_error(self, message: str) -> None:
        self._app._on_compare_error(message)


# --- The application -------------------------------------------------------


class FundAnalyzerApp(ctk.CTk):
    """The main window. Implements the ``UISink`` protocol for the poll loop."""

    def __init__(
        self,
        engine: Callable[..., dict[str, Any]] = analyze_fund,
        top_n: int = 10,
        polite_delay: float = 0.0,
        history_db: str | None = None,
    ) -> None:
        super().__init__()
        self._engine = engine
        self._top_n = top_n
        self._polite_delay = polite_delay
        self._history_db = history_db  # None → engine default location

        # One shared queue; INDEPENDENT run-guards per tab (documented in
        # fund_gui_logic.Message): a new Analyze click supersedes only the
        # prior Analyze run, never a Compare run, and vice versa.
        self._queue: "queue.Queue" = queue.Queue()
        self._run_id = 0  # analyze-tab guard (name kept stable for tests)
        self._result: dict[str, Any] | None = None

        self.title("Fund Upside Analyzer")
        self.geometry("1060x680")
        self.minsize(920, 600)
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("blue")

        try:
            icon = resource_path("assets/icon.ico")
            if icon.exists() and sys.platform == "win32":
                self.iconbitmap(str(icon))
        except Exception:  # noqa: BLE001 — icon is cosmetic
            log.debug("icon load failed", exc_info=True)

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self._tabs = ctk.CTkTabview(self, command=self._on_tab_change)
        self._tabs.grid(row=0, column=0, sticky="nsew", padx=8, pady=8)
        analyze_tab = self._tabs.add("Analyze")
        compare_tab = self._tabs.add("Compare")
        screener_tab = self._tabs.add("Screener")
        history_tab = self._tabs.add("History")
        self._compare_run_id = 0  # independent guard for the Compare tab
        self._compare_result: dict[str, Any] | None = None
        self._screener_run_id = 0
        self._screener_outcome: dict[str, Any] | None = None
        self._screener_confirm_pending = False
        self._report_run_id = 0
        self._report_confirm_pending = False

        # Analyze tab keeps the v1 three-row layout (middle row grows);
        # row 2 is the collapsible v3 Signals panel, bottom block moves to 3.
        analyze_tab.grid_columnconfigure(0, weight=1)
        analyze_tab.grid_rowconfigure(1, weight=1)
        self._signals_run_id = 0
        self._signals_confirm_pending = False
        self._build_top_bar(analyze_tab)
        self._build_main_split(analyze_tab)
        self._build_signals_panel(analyze_tab)
        self._build_bottom_block(analyze_tab)

        # Single figure + canvas, created once and reused every run (§5).
        self._build_figure()

        self._build_compare_tab(compare_tab)
        self._build_screener_tab(screener_tab)
        self._build_history_tab(history_tab)

        self._entry.focus_set()
        self.after(100, self._poll)

    # -- widget construction ------------------------------------------------

    def _build_top_bar(self, parent: Any) -> None:
        bar = ctk.CTkFrame(parent)
        bar.grid(row=0, column=0, sticky="ew", padx=12, pady=(12, 6))
        bar.grid_columnconfigure(3, weight=1)  # status label expands

        self._entry = ctk.CTkEntry(
            bar, placeholder_text="Fund ticker, e.g. QQQ", width=200
        )
        self._entry.grid(row=0, column=0, padx=(10, 6), pady=10)
        self._entry.bind("<Return>", lambda _e: self._on_analyze())

        self._analyze_btn = ctk.CTkButton(
            bar, text="Analyze", width=100, command=self._on_analyze
        )
        self._analyze_btn.grid(row=0, column=1, padx=6, pady=10)

        self._mode = "analyst"
        self._mode_control = ctk.CTkSegmentedButton(
            bar, values=list(MODE_LABELS), command=self._on_mode_change, width=240
        )
        self._mode_control.set("Analyst")
        self._mode_control.grid(row=0, column=5, padx=6, pady=10)

        self._progress = ctk.CTkProgressBar(bar, width=180, mode="determinate")
        self._progress.grid(row=0, column=2, padx=6, pady=10)
        self._progress.set(0)

        self._status = ctk.CTkLabel(bar, text="Enter a fund ticker to begin.", anchor="w")
        self._status.grid(row=0, column=3, sticky="ew", padx=10, pady=10)

        self._export_btn = ctk.CTkButton(
            bar,
            text="Export CSV",
            width=110,
            command=self._on_export,
            state="disabled",
        )
        self._export_btn.grid(row=0, column=4, padx=6, pady=10)

        self._report_btn = ctk.CTkButton(
            bar,
            text="Export report",
            width=120,
            command=self._on_export_report,
            state="disabled",
        )
        self._report_btn.grid(row=0, column=6, padx=6, pady=10)

        # v4: the full research report (many data requests → off-thread).
        self._full_report_btn = ctk.CTkButton(
            bar,
            text="Export Full Report",
            width=150,
            command=self._on_export_full_report,
            state="disabled",
        )
        self._full_report_btn.grid(row=0, column=7, padx=6, pady=10)

        # PDF of the same report (WeasyPrint, degrading to browser print).
        self._pdf_report_btn = ctk.CTkButton(
            bar,
            text="Export PDF",
            width=110,
            command=self._on_export_pdf,
            state="disabled",
        )
        self._pdf_report_btn.grid(row=0, column=8, padx=(6, 10), pady=10)

    def _build_main_split(self, parent: Any) -> None:
        main = ctk.CTkFrame(parent, fg_color="transparent")
        main.grid(row=1, column=0, sticky="nsew", padx=12, pady=6)
        main.grid_rowconfigure(0, weight=1)
        main.grid_columnconfigure(0, weight=45)  # table ~45%
        main.grid_columnconfigure(1, weight=55)  # chart ~55%

        self._build_table(main)
        self._chart_frame = ctk.CTkFrame(main)
        self._chart_frame.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        self._chart_frame.grid_rowconfigure(0, weight=1)
        self._chart_frame.grid_columnconfigure(0, weight=1)

    def _build_table(self, parent: ctk.CTkFrame) -> None:
        frame = ctk.CTkFrame(parent)
        frame.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        frame.grid_rowconfigure(0, weight=1)
        frame.grid_columnconfigure(0, weight=1)

        # ttk.Treeview restyled dark so it doesn't look pasted in from 2005.
        style = ttk.Style()
        style.theme_use("clam")
        style.configure(
            "Fund.Treeview",
            background=PANEL_BG,
            fieldbackground=PANEL_BG,
            foreground=PANEL_FG,
            rowheight=26,
            borderwidth=0,
        )
        style.configure(
            "Fund.Treeview.Heading",
            background=HEADING_BG,
            foreground=PANEL_FG,
            relief="flat",
            borderwidth=0,
        )
        style.map(
            "Fund.Treeview.Heading",
            background=[("active", HEADING_BG)],
        )
        style.map(
            "Fund.Treeview",
            background=[("selected", ACCENT)],
            foreground=[("selected", "#ffffff")],
        )

        # "score" (v3 signals percentile) stays LAST so earlier value indices
        # remain stable; blank until signals are fetched.
        columns = ("symbol", "weight", "price", "target", "upside", "mark", "score")
        tree = ttk.Treeview(
            frame, columns=columns, show="headings", style="Fund.Treeview"
        )
        headings = {
            "symbol": ("Symbol", "w", 80),
            "weight": ("Weight", "e", 80),
            "price": ("Price", "e", 90),
            "target": ("Target", "e", 90),
            "upside": ("Upside", "e", 80),
            "mark": ("", "center", 34),
            "score": ("Score", "e", 52),
        }
        for col, (label, anchor, width) in headings.items():
            tree.heading(col, text=label, anchor=anchor)
            tree.column(col, anchor=anchor, width=width, minwidth=width, stretch=True)
        tree.tag_configure("notarget", foreground=MUTED_FG)

        scroll = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scroll.set)
        tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        self._tree = tree

    def _build_signals_panel(self, parent: Any) -> None:
        """Collapsible v3 Signals panel (§4.3) — hidden until toggled open.

        Separate from the upside surfaces on purpose: users who only want
        the blend never see it, and its FMP calls only happen on demand.
        """
        self._signals_frame = ctk.CTkFrame(parent)
        self._signals_parent_row = 2  # gridded on toggle
        self._signals_frame.grid_columnconfigure(1, weight=1)

        self._signals_fetch_btn = ctk.CTkButton(
            self._signals_frame, text="Fetch signals", width=110,
            command=self._on_fetch_signals, state="disabled",
        )
        self._signals_fetch_btn.grid(row=0, column=0, padx=(10, 6), pady=(8, 2))
        self._signals_status = ctk.CTkLabel(self._signals_frame, text="", anchor="w")
        self._signals_status.grid(row=0, column=1, sticky="ew", padx=6, pady=(8, 2))
        self._about_btn = ctk.CTkButton(
            self._signals_frame, text="About these signals", width=140,
            fg_color="transparent", border_width=1,
            command=self._show_signals_about,
        )
        self._about_btn.grid(row=0, column=2, padx=(6, 10), pady=(8, 2))

        self._signals_rollup = ctk.CTkLabel(
            self._signals_frame, text="", anchor="w",
            font=ctk.CTkFont(size=14, weight="bold"),
        )
        self._signals_rollup.grid(row=1, column=0, columnspan=3, sticky="ew", padx=10)
        self._signals_tallies = ctk.CTkLabel(self._signals_frame, text="", anchor="w")
        self._signals_tallies.grid(row=2, column=0, columnspan=3, sticky="ew", padx=10)

        columns = ("what", "score", "weight")
        self._signals_tree = ttk.Treeview(
            self._signals_frame, columns=columns, show="tree headings",
            style="Fund.Treeview", height=8,
        )
        self._signals_tree.heading("#0", text="Holding", anchor="w")
        self._signals_tree.column("#0", width=110, stretch=False)
        for col, (label, width) in {
            "what": ("Component — raw inputs (hand-checkable)", 520),
            "score": ("Score", 70),
            "weight": ("Weight", 120),
        }.items():
            self._signals_tree.heading(col, text=label, anchor="w")
            self._signals_tree.column(col, width=width, stretch=(col == "what"))
        signals_scroll = ttk.Scrollbar(
            self._signals_frame, orient="vertical", command=self._signals_tree.yview
        )
        self._signals_tree.configure(yscrollcommand=signals_scroll.set)
        self._signals_tree.grid(row=3, column=0, columnspan=3, sticky="nsew", padx=(10, 0), pady=4)
        signals_scroll.grid(row=3, column=3, sticky="ns", padx=(0, 10))

        self._signals_caveat = ctk.CTkLabel(
            self._signals_frame, text=SIGNALS_CAVEAT, anchor="w",
            justify="left", wraplength=1000, text_color=MUTED_FG,
        )
        self._signals_caveat.grid(
            row=4, column=0, columnspan=3, sticky="ew", padx=10, pady=(2, 8)
        )

    def _toggle_signals_panel(self) -> None:
        if self._signals_frame.winfo_ismapped():
            self._signals_frame.grid_forget()
            self._signals_toggle.configure(text="Signals ▸")
        else:
            self._signals_frame.grid(
                row=self._signals_parent_row, column=0, sticky="ew", padx=12, pady=(6, 0)
            )
            self._signals_toggle.configure(text="Signals ▾")

    def _build_bottom_block(self, parent: Any) -> None:
        block = ctk.CTkFrame(parent)
        block.grid(row=3, column=0, sticky="ew", padx=12, pady=(6, 12))
        block.grid_columnconfigure(0, weight=1)
        self._signals_toggle = ctk.CTkButton(
            block, text="Signals ▸", width=90, fg_color="transparent",
            border_width=1, command=self._toggle_signals_panel,
        )
        self._signals_toggle.grid(row=0, column=1, padx=(6, 12), pady=(10, 2), sticky="e")

        self._summary = ctk.CTkLabel(
            block,
            text="",
            anchor="w",
            font=ctk.CTkFont(size=20, weight="bold"),
        )
        self._summary.grid(row=0, column=0, sticky="ew", padx=12, pady=(10, 2))

        self._delta = ctk.CTkLabel(block, text="", anchor="w", text_color=MUTED_FG)
        self._delta.grid(row=1, column=0, sticky="ew", padx=12, pady=0)

        self._coverage = ctk.CTkLabel(block, text="", anchor="w", justify="left")
        self._coverage.grid(row=2, column=0, sticky="ew", padx=12, pady=2)

        self._warning = ctk.CTkLabel(
            block, text="", anchor="w", text_color=WARNING_FG
        )
        self._warning.grid(row=3, column=0, sticky="ew", padx=12, pady=2)

        self._caveat = ctk.CTkLabel(
            block,
            text=CAVEAT_FOOTER,
            anchor="w",
            justify="left",
            wraplength=1000,
            text_color=MUTED_FG,
        )
        self._caveat.grid(row=4, column=0, sticky="ew", padx=12, pady=(2, 10))

    def _build_compare_tab(self, parent: Any) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(parent)
        bar.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        bar.grid_columnconfigure(4, weight=1)
        self._cmp_entry_a = ctk.CTkEntry(bar, placeholder_text="First fund, e.g. QQQ", width=170)
        self._cmp_entry_a.grid(row=0, column=0, padx=(10, 6), pady=10)
        ctk.CTkLabel(bar, text="vs").grid(row=0, column=1, padx=2)
        self._cmp_entry_b = ctk.CTkEntry(bar, placeholder_text="Second fund, e.g. VUG", width=170)
        self._cmp_entry_b.grid(row=0, column=2, padx=6, pady=10)
        self._cmp_entry_b.bind("<Return>", lambda _e: self._on_compare())
        self._compare_btn = ctk.CTkButton(bar, text="Compare", width=100, command=self._on_compare)
        self._compare_btn.grid(row=0, column=3, padx=6, pady=10)
        self._cmp_status = ctk.CTkLabel(bar, text="Overlap needs no per-holding quotes — it is fast.", anchor="w")
        self._cmp_status.grid(row=0, column=4, sticky="ew", padx=10, pady=10)

        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=8, pady=4)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=45)
        body.grid_columnconfigure(1, weight=55)

        table_frame = ctk.CTkFrame(body)
        table_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        columns = ("symbol", "wa", "wb", "overlap")
        self._cmp_tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", style="Fund.Treeview"
        )
        for col, (label, anchor, width) in {
            "symbol": ("Symbol", "w", 80),
            "wa": ("Weight A", "e", 90),
            "wb": ("Weight B", "e", 90),
            "overlap": ("Overlap", "e", 90),
        }.items():
            self._cmp_tree.heading(col, text=label, anchor=anchor)
            self._cmp_tree.column(col, anchor=anchor, width=width, stretch=True)
        cmp_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self._cmp_tree.yview)
        self._cmp_tree.configure(yscrollcommand=cmp_scroll.set)
        self._cmp_tree.grid(row=0, column=0, sticky="nsew")
        cmp_scroll.grid(row=0, column=1, sticky="ns")

        chart_frame = ctk.CTkFrame(body)
        chart_frame.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        chart_frame.grid_rowconfigure(0, weight=1)
        chart_frame.grid_columnconfigure(0, weight=1)
        # Compare owns its own single reused Figure (same discipline as §5).
        self._cmp_fig = Figure(figsize=(5.6, 4.0), dpi=100, facecolor=PANEL_BG)
        self._cmp_ax = self._cmp_fig.add_subplot(111)
        self._cmp_canvas = FigureCanvasTkAgg(self._cmp_fig, master=chart_frame)
        self._cmp_canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")

        bottom = ctk.CTkFrame(parent)
        bottom.grid(row=2, column=0, sticky="ew", padx=8, pady=(4, 8))
        bottom.grid_columnconfigure(0, weight=1)
        self._cmp_headline = ctk.CTkLabel(
            bottom, text="", anchor="w", font=ctk.CTkFont(size=17, weight="bold")
        )
        self._cmp_headline.grid(row=0, column=0, sticky="ew", padx=12, pady=(8, 2))
        self._cmp_caveat = ctk.CTkLabel(
            bottom, text="", anchor="w", justify="left", wraplength=1000,
            text_color=WARNING_FG,
        )
        self._cmp_caveat.grid(row=1, column=0, sticky="ew", padx=12, pady=2)
        self._cmp_note = ctk.CTkLabel(
            bottom, text="", anchor="w", justify="left", wraplength=1000,
            text_color=MUTED_FG,
        )
        self._cmp_note.grid(row=2, column=0, sticky="ew", padx=12, pady=(2, 8))

    # -- Compare tab behavior ------------------------------------------------

    def _on_compare(self) -> None:
        ticker_a, err_a = normalize_input(self._cmp_entry_a.get())
        ticker_b, err_b = normalize_input(self._cmp_entry_b.get())
        error = err_a or err_b
        if error:
            self._set_cmp_status(error, error=True)
            return
        if ticker_a is None or ticker_b is None:
            return  # one side empty — ignore the click
        # Independent per-tab guard: supersedes only prior COMPARE runs.
        self._compare_run_id += 1
        run_id = self._compare_run_id
        self._compare_btn.configure(state="disabled")
        self._set_cmp_status(f"Comparing {ticker_a} vs {ticker_b}…")
        threading.Thread(
            target=self._compare_worker, args=(ticker_a, ticker_b, run_id), daemon=True
        ).start()

    def _compare_worker(self, ticker_a: str, ticker_b: str, run_id: int) -> None:
        """Worker thread: touches NO widgets, only the queue (scope 'compare')."""
        try:
            result = compare_funds(ticker_a, ticker_b)
            self._queue.put(done_message(run_id, result, scope="compare"))
        except Exception as exc:  # noqa: BLE001 — surface everything inline
            log.exception("compare failed for %s vs %s", ticker_a, ticker_b)
            self._queue.put(
                error_message(run_id, augment_error(str(exc)), scope="compare")
            )

    def _on_compare_done(self, result: dict[str, Any]) -> None:
        self._compare_result = result
        self._cmp_headline.configure(text=overlap_headline(result))
        caveats = []
        if result.get("depth_caveat"):
            caveats.append(f"⚠ {result['depth_caveat']}")
        caveats.extend(f"⚠ {w}" for w in result.get("warnings") or [])
        self._cmp_caveat.configure(text="\n".join(caveats))
        self._cmp_note.configure(text=result.get("methodology_note") or "")
        self._fill_compare_table(result)
        self._draw_compare_chart(result)
        self._set_cmp_status(f"Done — {result['fund_a']} vs {result['fund_b']}.")
        self._compare_btn.configure(state="normal")

    def _on_compare_error(self, message: str) -> None:
        self._set_cmp_status(message, error=True)
        self._compare_btn.configure(state="normal")

    def _fill_compare_table(self, result: dict[str, Any]) -> None:
        self._cmp_tree.delete(*self._cmp_tree.get_children())
        for symbol, wa, wb, contribution in result["shared"]:
            self._cmp_tree.insert(
                "", "end",
                values=(symbol, fmt_weight(wa), fmt_weight(wb), fmt_weight(contribution)),
            )

    def _draw_compare_chart(self, result: dict[str, Any]) -> None:
        ax = self._cmp_ax
        ax.clear()
        ax.set_facecolor(PANEL_BG)
        for spine in ax.spines.values():
            spine.set_color(HEADING_BG)
        ax.tick_params(colors=PANEL_FG, labelsize=8)

        labels, weight_a, weight_b, overlap_part = compare_chart_series(result["shared"])
        if not labels:
            ax.text(0.5, 0.5, "No shared holdings found.", ha="center", va="center",
                    color=MUTED_FG, transform=ax.transAxes)
        else:
            y = list(range(len(labels)))
            height = 0.38
            # Paired bars; the min(w_A, w_B) portion is emphasized full-alpha,
            # the excess above the overlap rendered translucent.
            ax.barh([yi + height / 2 for yi in y], weight_a, height=height,
                    color=ACCENT, alpha=0.35, zorder=3, label=result["fund_a"])
            ax.barh([yi + height / 2 for yi in y], overlap_part, height=height,
                    color=ACCENT, zorder=4)
            ax.barh([yi - height / 2 for yi in y], weight_b, height=height,
                    color=GREEN, alpha=0.35, zorder=3, label=result["fund_b"])
            ax.barh([yi - height / 2 for yi in y], overlap_part, height=height,
                    color=GREEN, zorder=4)
            ax.set_yticks(y)
            ax.set_yticklabels(labels)
            ax.set_xlabel("Weight (%)", color=PANEL_FG)
            ax.legend(loc="lower right", fontsize=8, facecolor=PANEL_BG,
                      edgecolor=HEADING_BG, labelcolor=PANEL_FG)
        self._cmp_fig.tight_layout()
        self._cmp_canvas.draw_idle()

    def _set_cmp_status(self, text: str, *, error: bool = False) -> None:
        self._cmp_status.configure(text=text, text_color=ERROR_FG if error else PANEL_FG)

    def _build_screener_tab(self, parent: Any) -> None:
        """Cross-fund signal screener (§5.4): off-thread, cost-governed."""
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(2, weight=1)

        top = ctk.CTkFrame(parent)
        top.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        top.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(top, text="Funds:").grid(row=0, column=0, padx=(10, 4), pady=8)
        self._scr_funds = ctk.CTkEntry(top, placeholder_text="e.g. QQQ VUG SPY")
        self._scr_funds.grid(row=0, column=1, sticky="ew", padx=4, pady=8)
        self._scr_run_btn = ctk.CTkButton(top, text="Run screen", width=100, command=self._on_run_screen)
        self._scr_run_btn.grid(row=0, column=2, padx=4, pady=8)
        ctk.CTkButton(
            top, text="Export CSV", width=100, command=self._on_screener_export
        ).grid(row=0, column=3, padx=4, pady=8)
        ctk.CTkButton(
            top, text="About these signals", width=140, fg_color="transparent",
            border_width=1, command=self._show_signals_about,
        ).grid(row=0, column=4, padx=(4, 10), pady=8)

        crit = ctk.CTkFrame(parent)
        crit.grid(row=1, column=0, sticky="ew", padx=8, pady=4)
        self._scr_insider = ctk.CTkCheckBox(crit, text="Net insider buying")
        self._scr_insider.grid(row=0, column=0, padx=10, pady=6)
        self._scr_inst = ctk.CTkCheckBox(crit, text="Rising institutional")
        self._scr_inst.grid(row=0, column=1, padx=10, pady=6)
        ctk.CTkLabel(crit, text="Min upside %:").grid(row=0, column=2, padx=(14, 2))
        self._scr_upside = ctk.CTkEntry(crit, width=60, placeholder_text="10")
        self._scr_upside.grid(row=0, column=3, padx=2)
        ctk.CTkLabel(crit, text="Min percentile:").grid(row=0, column=4, padx=(14, 2))
        self._scr_pctile = ctk.CTkEntry(crit, width=60, placeholder_text="50")
        self._scr_pctile.grid(row=0, column=5, padx=2)
        ctk.CTkLabel(crit, text="Screen name:").grid(row=0, column=6, padx=(14, 2))
        self._scr_name = ctk.CTkEntry(crit, width=110, placeholder_text="my-screen")
        self._scr_name.grid(row=0, column=7, padx=2)
        ctk.CTkButton(crit, text="Save", width=56, command=self._on_save_screen).grid(row=0, column=8, padx=4)
        self._scr_saved = ctk.CTkOptionMenu(crit, values=["(saved screens)"], width=140, command=self._on_load_screen)
        self._scr_saved.grid(row=0, column=9, padx=(4, 10))
        self._refresh_saved_screens()

        table_frame = ctk.CTkFrame(parent)
        table_frame.grid(row=2, column=0, sticky="nsew", padx=8, pady=4)
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        columns = tuple(key for key, _label in SCREENER_COLUMNS)
        self._scr_tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", style="Fund.Treeview"
        )
        for key, label in SCREENER_COLUMNS:
            self._scr_tree.heading(
                key, text=label, anchor="w",
                command=lambda k=key: self._on_screener_sort(k),
            )
            self._scr_tree.column(key, width=90, stretch=(key in ("funds", "sector")))
        scr_scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self._scr_tree.yview)
        self._scr_tree.configure(yscrollcommand=scr_scroll.set)
        self._scr_tree.grid(row=0, column=0, sticky="nsew")
        scr_scroll.grid(row=0, column=1, sticky="ns")

        bottom = ctk.CTkFrame(parent)
        bottom.grid(row=3, column=0, sticky="ew", padx=8, pady=(4, 8))
        bottom.grid_columnconfigure(0, weight=1)
        self._scr_status = ctk.CTkLabel(bottom, text="Screens the union of your funds' holdings — needs an FMP key.", anchor="w")
        self._scr_status.grid(row=0, column=0, sticky="ew", padx=10, pady=(6, 0))
        self._scr_caveat = ctk.CTkLabel(
            bottom, text=SIGNALS_CAVEAT, anchor="w", justify="left",
            wraplength=1000, text_color=MUTED_FG,
        )
        self._scr_caveat.grid(row=1, column=0, sticky="ew", padx=10, pady=(2, 6))

    # -- Screener behavior ---------------------------------------------------

    def _screener_criteria(self):
        from fund_analyzer.engine import screen_criteria_from_simple

        return screen_criteria_from_simple(
            insider_buying=bool(self._scr_insider.get()),
            inst_rising=bool(self._scr_inst.get()),
            upside_min_pct=self._scr_upside.get().strip() or None,
            percentile_min=self._scr_pctile.get().strip() or None,
        )

    def _on_run_screen(self) -> None:
        funds = [f for f in self._scr_funds.get().replace(",", " ").split() if f]
        if not funds:
            self._scr_status.configure(text="Enter at least one fund ticker.", text_color=ERROR_FG)
            return
        try:
            criteria = self._screener_criteria()
        except Exception as exc:  # noqa: BLE001 — bad numeric entry etc.
            self._scr_status.configure(text=str(exc), text_color=ERROR_FG)
            return
        self._screener_run_id += 1
        run_id = self._screener_run_id
        confirm = self._screener_confirm_pending
        self._screener_confirm_pending = False
        self._scr_run_btn.configure(state="disabled")
        self._scr_status.configure(text="Screening…", text_color=PANEL_FG)
        threading.Thread(
            target=self._screener_worker, args=(funds, criteria, run_id, confirm),
            daemon=True,
        ).start()

    def _screener_worker(self, funds, criteria, run_id: int, confirm: bool) -> None:
        from fund_analyzer.engine import run_screen

        def progress(i: int, n: int, symbol: str) -> None:
            self._queue.put(progress_message(run_id, i, n, symbol, scope="screener"))

        try:
            outcome = run_screen(
                funds, criteria, confirm_over_budget=confirm, progress=progress
            )
            self._queue.put(done_message(run_id, outcome, scope="screener"))
        except Exception as exc:  # noqa: BLE001
            log.exception("screener failed")
            self._queue.put(error_message(run_id, augment_error(str(exc)), scope="screener"))

    def _on_screener_progress(self, i: int, n: int, symbol: str) -> None:
        self._scr_status.configure(text=f"Signals: {symbol} ({i}/{n})…", text_color=PANEL_FG)

    def _on_screener_done(self, outcome: dict[str, Any]) -> None:
        self._scr_run_btn.configure(state="normal")
        if not outcome.get("available"):
            if outcome.get("over_budget"):
                self._screener_confirm_pending = True
                self._scr_status.configure(
                    text=f"{outcome.get('reason')}  Click 'Run screen' again to confirm.",
                    text_color=WARNING_FG,
                )
            else:
                self._scr_status.configure(text=str(outcome.get("reason")), text_color=ERROR_FG)
            return
        self._screener_outcome = outcome
        self._fill_screener_table(outcome["rows"])
        self._scr_status.configure(
            text=(
                f"{outcome['matched']} of {outcome['universe_size']} unique holdings "
                f"match across {', '.join(outcome['funds'])} "
                f"({outcome.get('actual_calls', 0)} FMP calls used)."
            ),
            text_color=PANEL_FG,
        )

    def _on_screener_error(self, message: str) -> None:
        self._scr_run_btn.configure(state="normal")
        self._scr_status.configure(text=message, text_color=ERROR_FG)

    def _fill_screener_table(self, rows: list[dict[str, Any]]) -> None:
        self._scr_tree.delete(*self._scr_tree.get_children())
        for row in rows:
            self._scr_tree.insert("", "end", values=screener_row_values(row))

    def _on_screener_sort(self, field: str) -> None:
        if self._screener_outcome is None:
            return
        rows = screener_sort_rows(self._screener_outcome["rows"], field)
        self._screener_outcome["rows"] = rows
        self._fill_screener_table(rows)

    def _on_screener_export(self) -> None:
        if self._screener_outcome is None:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv", initialfile="screen_results.csv",
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8", newline="") as fh:
                fh.write(screener_csv_text(self._screener_outcome))
            self._scr_status.configure(text=f"Exported to {path}", text_color=PANEL_FG)
        except OSError as exc:
            self._scr_status.configure(text=f"Export failed: {exc}", text_color=ERROR_FG)

    def _refresh_saved_screens(self) -> None:
        from fund_analyzer.engine import get_config

        names = [
            s.get("name", "?") for s in get_config().saved_screens if isinstance(s, dict)
        ]
        self._scr_saved.configure(values=names or ["(saved screens)"])

    def _on_save_screen(self) -> None:
        from fund_analyzer.core import screen_to_dict
        from fund_analyzer.engine import save_screen

        name = self._scr_name.get().strip()
        if not name:
            self._scr_status.configure(text="Give the screen a name first.", text_color=ERROR_FG)
            return
        try:
            save_screen(screen_to_dict(name, self._screener_criteria(), "all", "composite"))
            self._refresh_saved_screens()
            self._scr_status.configure(text=f"Saved screen '{name}'.", text_color=PANEL_FG)
        except Exception as exc:  # noqa: BLE001
            self._scr_status.configure(text=str(exc), text_color=ERROR_FG)

    def _on_load_screen(self, name: str) -> None:
        from fund_analyzer.engine import load_screen

        saved = load_screen(name)
        if not saved:
            return
        criteria = {c.get("field"): c for c in saved.get("criteria", [])}
        self._scr_insider.select() if "insider" in criteria else self._scr_insider.deselect()
        self._scr_inst.select() if "institutional" in criteria else self._scr_inst.deselect()
        self._scr_upside.delete(0, "end")
        if "upside" in criteria:
            self._scr_upside.insert(0, f"{float(criteria['upside'].get('value', 0)) * 100:g}")
        self._scr_pctile.delete(0, "end")
        if "percentile" in criteria:
            self._scr_pctile.insert(0, f"{criteria['percentile'].get('value', 0):g}")
        self._scr_name.delete(0, "end")
        self._scr_name.insert(0, name)
        self._scr_status.configure(text=f"Loaded screen '{name}'.", text_color=PANEL_FG)

    def _build_history_tab(self, parent: Any) -> None:
        parent.grid_columnconfigure(0, weight=1)
        parent.grid_rowconfigure(1, weight=1)

        bar = ctk.CTkFrame(parent)
        bar.grid(row=0, column=0, sticky="ew", padx=8, pady=(8, 4))
        ctk.CTkLabel(bar, text="Fund:").grid(row=0, column=0, padx=(10, 6), pady=8)
        self._history_fund = ctk.CTkOptionMenu(
            bar, values=["(no history yet)"], command=lambda _v: self._render_history()
        )
        self._history_fund.grid(row=0, column=1, padx=6, pady=8)
        ctk.CTkButton(bar, text="Refresh", width=90, command=self._refresh_history).grid(
            row=0, column=2, padx=6, pady=8
        )

        body = ctk.CTkFrame(parent, fg_color="transparent")
        body.grid(row=1, column=0, sticky="nsew", padx=8, pady=(4, 8))
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=55)
        body.grid_columnconfigure(1, weight=45)

        chart_frame = ctk.CTkFrame(body)
        chart_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        chart_frame.grid_rowconfigure(0, weight=1)
        chart_frame.grid_columnconfigure(0, weight=1)
        # This tab owns its OWN single Figure, reused across refreshes (§3.5
        # keeps the v1 single-figure discipline per surface).
        self._hist_fig = Figure(figsize=(5.4, 3.8), dpi=100, facecolor=PANEL_BG)
        self._hist_ax = self._hist_fig.add_subplot(111)
        self._hist_canvas = FigureCanvasTkAgg(self._hist_fig, master=chart_frame)
        self._hist_canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")

        table_frame = ctk.CTkFrame(body)
        table_frame.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        columns = ("date", "blend", "coverage", "depth")
        self._hist_tree = ttk.Treeview(
            table_frame, columns=columns, show="headings", style="Fund.Treeview"
        )
        for col, (label, width) in {
            "date": ("Date", 130),
            "blend": ("Blend", 70),
            "coverage": ("Coverage", 80),
            "depth": ("Depth", 220),
        }.items():
            self._hist_tree.heading(col, text=label, anchor="w")
            self._hist_tree.column(col, anchor="w", width=width, stretch=True)
        hist_scroll = ttk.Scrollbar(
            table_frame, orient="vertical", command=self._hist_tree.yview
        )
        self._hist_tree.configure(yscrollcommand=hist_scroll.set)
        self._hist_tree.grid(row=0, column=0, sticky="nsew")
        hist_scroll.grid(row=0, column=1, sticky="ns")

        self._hist_empty = ctk.CTkLabel(
            parent,
            text="No history yet — run an analysis on the Analyze tab.",
            text_color=MUTED_FG,
        )
        self._render_history_axes_empty()

    # -- History tab behavior ------------------------------------------------

    def _refresh_history(self) -> None:
        funds = list_history_funds(self._history_db)
        if not funds:
            self._history_fund.configure(values=["(no history yet)"])
            self._history_fund.set("(no history yet)")
            self._hist_empty.place(relx=0.5, rely=0.5, anchor="center")
            self._render_history_axes_empty()
            self._hist_tree.delete(*self._hist_tree.get_children())
            return
        self._hist_empty.place_forget()
        current = self._history_fund.get()
        self._history_fund.configure(values=funds)
        if current not in funds:
            self._history_fund.set(funds[0])
        self._render_history()

    def _render_history(self) -> None:
        fund = self._history_fund.get()
        if not fund or fund.startswith("("):
            return
        runs = history_runs(fund, self._history_db)
        labels, values = history_chart_series(runs)

        ax = self._hist_ax
        ax.clear()
        self._style_history_axes()
        if values:
            x = range(len(values))
            ax.plot(list(x), values, color=ACCENT, marker="o", linewidth=1.6)
            ax.set_xticks(list(x))
            ax.set_xticklabels(labels, rotation=30, ha="right", fontsize=7)
            ax.set_ylabel("Blended upside (%)", color=PANEL_FG)
            ax.set_title(f"{fund} — blended upside over time", color=PANEL_FG, fontsize=10)
            ax.axhline(0, color=PANEL_FG, linewidth=0.5)
        else:
            ax.text(
                0.5, 0.5, "No stored blends for this fund.",
                ha="center", va="center", color=MUTED_FG, transform=ax.transAxes,
            )
        self._hist_fig.tight_layout()
        self._hist_canvas.draw_idle()

        self._hist_tree.delete(*self._hist_tree.get_children())
        for row in history_table_rows(runs):
            self._hist_tree.insert("", "end", values=row)

    def _render_history_axes_empty(self) -> None:
        ax = self._hist_ax
        ax.clear()
        self._style_history_axes()
        ax.text(
            0.5, 0.5, "No history yet.", ha="center", va="center",
            color=MUTED_FG, transform=ax.transAxes,
        )
        self._hist_fig.tight_layout()
        self._hist_canvas.draw_idle()

    def _style_history_axes(self) -> None:
        ax = self._hist_ax
        ax.set_facecolor(PANEL_BG)
        for spine in ax.spines.values():
            spine.set_color(HEADING_BG)
        ax.tick_params(colors=PANEL_FG, labelsize=8)

    def _build_figure(self) -> None:
        self._fig = Figure(figsize=(6.2, 4.2), dpi=100, facecolor=PANEL_BG)
        self._ax = self._fig.add_subplot(111)
        self._canvas = FigureCanvasTkAgg(self._fig, master=self._chart_frame)
        self._canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew")
        self._style_axes()
        self._ax.text(
            0.5,
            0.5,
            "Run an analysis to see per-holding upside.",
            ha="center",
            va="center",
            color=MUTED_FG,
            transform=self._ax.transAxes,
        )
        self._fig.tight_layout()
        self._canvas.draw_idle()

    # -- event handlers -----------------------------------------------------

    def _on_analyze(self) -> None:
        ticker, error = normalize_input(self._entry.get())
        if error:
            self._set_status(error, error=True)
            return
        if ticker is None:
            return  # empty input — ignore the click
        self._start_run(ticker)

    def _start_run(self, ticker: str) -> None:
        # New run-id supersedes any in-flight run: its late messages are
        # dropped by the poller, so a slow prior run can't repaint over this.
        self._run_id += 1
        run_id = self._run_id
        self._analyze_btn.configure(state="disabled")
        self._progress.set(0)
        self._set_status(f"Analyzing {ticker}…")
        thread = threading.Thread(
            target=self._worker, args=(ticker, run_id), daemon=True
        )
        thread.start()

    def _worker(self, ticker: str, run_id: int) -> None:
        """Runs on a daemon thread. Touches NO widgets — only the queue.

        The engine's progress callback fires from ITS worker threads under
        concurrent fetching — safe here because this callback only does
        ``queue.put`` (thread-safe by contract).
        """
        def progress(i: int, n: int, symbol: str) -> None:
            self._queue.put(progress_message(run_id, i, n, symbol))

        kwargs: dict[str, Any] = dict(
            top_n=self._top_n, polite_delay=self._polite_delay, progress=progress
        )
        if self._engine_accepts_mode():
            kwargs["mode"] = self._mode
        try:
            result = self._engine(ticker, **kwargs)
            self._queue.put(done_message(run_id, result))
        except Exception as exc:  # noqa: BLE001 — every failure must reach the UI
            log.exception("analysis failed for %s", ticker)
            self._queue.put(error_message(run_id, augment_error(str(exc))))

    def _engine_accepts_mode(self) -> bool:
        """True when the injected engine takes a ``mode`` kwarg (fakes may not)."""
        import inspect

        try:
            params = inspect.signature(self._engine).parameters
        except (TypeError, ValueError):
            return False
        return "mode" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
        )

    def _on_mode_change(self, label: str) -> None:
        """Segmented control: chart, summary, and caveat follow the mode.

        Analyst ↔ valuation switch instantly (data already fetched); implied
        move needs option chains, so a result without them triggers a fresh
        run for the same fund.
        """
        self._mode = MODE_LABELS.get(label, "analyst")
        if self._result is None:
            return  # next Analyze will use the selected mode
        if self._mode in (self._result.get("modes") or {"analyst": None}):
            self._render(self._result)
            return
        if self._mode == "implied_move":
            self._set_status("Fetching option chains for implied move…")
            self._start_run(self._result["fund"])

    def _on_export(self) -> None:
        if self._result is None:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".csv",
            initialfile=default_export_name(self._result["fund"]),
            filetypes=[("CSV files", "*.csv"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            write_result_csv(self._result, path)
        except OSError as exc:
            self._set_status(f"Export failed: {exc}", error=True)
            return
        self._set_status(f"Exported to {path}")

    def _on_export_report(self) -> None:
        """Export the standalone HTML report (§7): inline CSS + base64 chart."""
        if self._result is None:
            return
        path = filedialog.asksaveasfilename(
            defaultextension=".html",
            initialfile=default_report_name(self._result["fund"]),
            filetypes=[("HTML files", "*.html"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            import io as _io

            buffer = _io.BytesIO()
            self._fig.savefig(
                buffer, format="png", dpi=150, facecolor=self._fig.get_facecolor()
            )
            active = (
                self._mode
                if self._mode in (self._result.get("modes") or {})
                else "analyst"
            )
            write_html_report(
                path,
                self._result,
                buffer.getvalue(),
                active_mode=active,
                caveat_footer=CAVEAT_FOOTER,
            )
        except Exception as exc:  # noqa: BLE001 — surface inline, never crash
            log.exception("report export failed")
            self._set_status(f"Report export failed: {exc}", error=True)
            return
        self._set_status(f"Report written to {path}")

    # -- v3 Signals behavior -------------------------------------------------

    def _show_signals_about(self) -> None:
        """Non-modal 'About these signals' window (§6) — inline, never blocking."""
        try:
            window = ctk.CTkToplevel(self)
            window.title("About these signals")
            window.geometry("640x420")
            text = (
                "WHAT EACH SIGNAL IS AND WHERE IT COMES FROM\n\n"
                "• Analyst consensus — buy/hold/sell mix and consensus targets "
                "from Financial Modeling Prep (FMP). Fields from FMP's TipRanks "
                "partnership are labeled 'TipRanks-sourced'; we never invent "
                "analyst accuracy numbers of our own.\n\n"
                "• Insider activity — SEC Form 4 aggregates via FMP. Lagged by "
                "filing dates. Insider selling is noisy (diversification, taxes, "
                "option exercises) and is weighted lightly.\n\n"
                "• Institutional (13F) — quarterly filings via FMP, lagged ~45 "
                "days after quarter end. The as-of quarter is shown wherever the "
                "signal appears.\n\n"
                "• Fundamentals — margins, PEG, leverage, growth, ROE ranked "
                "WITHIN this fund's own holdings (percentile among peers), not "
                "against absolute thresholds.\n\n"
                "• Momentum — price vs its 200-day average. Deliberately simple "
                "and lightly weighted; can be disabled in config.\n\n"
                "THE COMPOSITE\n\n"
                "An equal-weighted (configurable) mean of the available "
                "components, renormalized when data is missing — missing data "
                "is shown as n/a, never imputed as a middling score. The "
                "headline number is each holding's percentile WITHIN this "
                "fund, not an absolute rating.\n\n"
                f"{SIGNALS_CAVEAT}"
            )
            box = ctk.CTkTextbox(window, wrap="word")
            box.insert("1.0", text)
            box.configure(state="disabled")
            box.pack(fill="both", expand=True, padx=12, pady=12)
        except Exception:  # noqa: BLE001 — an about box must never crash the app
            log.debug("about window failed", exc_info=True)

    def _on_fetch_signals(self) -> None:
        if self._result is None:
            return
        self._signals_run_id += 1
        run_id = self._signals_run_id
        confirm = self._signals_confirm_pending
        self._signals_confirm_pending = False
        self._signals_fetch_btn.configure(state="disabled")
        self._signals_status.configure(text="Fetching signal data…", text_color=PANEL_FG)
        threading.Thread(
            target=self._signals_worker, args=(dict(self._result), run_id, confirm),
            daemon=True,
        ).start()

    def _signals_worker(self, result: dict[str, Any], run_id: int, confirm: bool) -> None:
        """Worker thread (scope 'signals') — queue only, no widgets."""
        def progress(i: int, n: int, symbol: str) -> None:
            self._queue.put(progress_message(run_id, i, n, symbol, scope="signals"))

        try:
            payload = fetch_signals(result, progress=progress, confirm_over_budget=confirm)
            self._queue.put(done_message(run_id, payload, scope="signals"))
        except Exception as exc:  # noqa: BLE001
            log.exception("signals fetch failed")
            self._queue.put(error_message(run_id, augment_error(str(exc)), scope="signals"))

    def _on_signals_progress(self, i: int, n: int, symbol: str) -> None:
        self._signals_status.configure(
            text=f"Signals: {symbol} ({i}/{n})…", text_color=PANEL_FG
        )

    def _on_signals_done(self, payload: dict[str, Any]) -> None:
        self._signals_fetch_btn.configure(state="normal")
        if not payload.get("available"):
            if payload.get("over_budget"):
                self._signals_confirm_pending = True
                self._signals_status.configure(
                    text=f"{payload.get('reason')}  Click 'Fetch signals' again to confirm.",
                    text_color=WARNING_FG,
                )
            else:
                self._signals_status.configure(
                    text=str(payload.get("reason")), text_color=ERROR_FG
                )
            return
        if self._result is not None:
            self._result["signals"] = payload  # additive key
        self._render_signals(payload)
        source = payload.get("source", "unknown source")
        cost = (
            f" · {payload.get('actual_calls', 0)} API calls"
            if payload.get("metered")
            else " · free source, no API credits used"
        )
        self._signals_status.configure(
            text=f"Signals loaded from {source}{cost}.", text_color=PANEL_FG
        )

    def _on_signals_error(self, message: str) -> None:
        self._signals_fetch_btn.configure(state="normal")
        self._signals_status.configure(text=message, text_color=ERROR_FG)

    def _render_signals(self, payload: dict[str, Any]) -> None:
        rollup = payload.get("rollup")
        self._signals_rollup.configure(text=signals_rollup_line(rollup))
        self._signals_tallies.configure(text=signals_tally_line(rollup))
        scores = payload.get("scores") or {}
        tree = self._signals_tree
        tree.delete(*tree.get_children())
        ordered = sorted(
            scores.values(),
            key=lambda s: (s.get("percentile") is None, -(s.get("percentile") or 0)),
        )
        for score in ordered:
            symbol, pct, composite = signal_holding_row(score)
            parent = tree.insert(
                "", "end", text=symbol, values=("composite (percentile in fund)", pct, composite)
            )
            for label, value, weight in signal_component_rows(score):
                tree.insert(parent, "end", text="", values=(label, value, weight))
        # Score column in the main holdings table (§4.3).
        for item in self._tree.get_children():
            values = list(self._tree.item(item, "values"))
            symbol = values[0]
            values[6] = signal_score_cell(scores.get(symbol))
            self._tree.item(item, values=values)

    # -- v4 full research report ---------------------------------------------

    def _on_export_full_report(self) -> None:
        """Build the full research report as HTML off-thread (§14.4)."""
        self._start_report_export("html")

    def _on_export_pdf(self) -> None:
        """Build the full research report and render it to PDF (§ PDF §2)."""
        self._start_report_export("pdf")

    def _start_report_export(self, fmt: str) -> None:
        if self._result is None:
            return
        fund = self._result["fund"]
        if fmt == "pdf":
            path = filedialog.asksaveasfilename(
                defaultextension=".pdf",
                initialfile=default_report_filename(fund, "pdf"),
                filetypes=[("PDF files", "*.pdf"), ("All files", "*.*")],
            )
        else:
            path = filedialog.asksaveasfilename(
                defaultextension=".html",
                initialfile=default_report_filename(fund, "html"),
                filetypes=[("HTML files", "*.html"), ("All files", "*.*")],
            )
        if not path:
            return
        self._report_run_id += 1
        run_id = self._report_run_id
        confirm = self._report_confirm_pending
        self._report_confirm_pending = False
        self._full_report_btn.configure(state="disabled")
        self._pdf_report_btn.configure(state="disabled")
        self._set_status(f"Building {fmt.upper()} report for {fund} — fetching market data…")
        self._progress.set(0)
        threading.Thread(
            target=self._full_report_worker, args=(fund, path, run_id, confirm, fmt),
            daemon=True,
        ).start()

    def _full_report_worker(self, fund: str, path: str, run_id: int, confirm: bool, fmt: str) -> None:
        """Worker thread (scope 'report') — queue only, never widgets.

        For PDF the render (WeasyPrint, degrading to browser print) also runs
        here off the main thread, since a first WeasyPrint call can be slow.
        """
        from fund_analyzer.engine import generate_report, write_report_pdf

        def progress(i: int, n: int, label: str) -> None:
            self._queue.put(progress_message(run_id, i, max(n, i), label, scope="report"))

        try:
            outcome = generate_report(fund, progress=progress, confirm_over_budget=confirm)
            if outcome.get("available"):
                if fmt == "pdf":
                    result = write_report_pdf(outcome["html"], path)
                    outcome["pdf"] = result.to_dict()
                    outcome["path"] = result.path or result.html_path
                else:
                    with open(path, "w", encoding="utf-8") as handle:
                        handle.write(outcome["html"])
                    outcome["path"] = path
            self._queue.put(done_message(run_id, outcome, scope="report"))
        except Exception as exc:  # noqa: BLE001 — surface everything inline
            log.exception("full report failed for %s", fund)
            self._queue.put(error_message(run_id, augment_error(str(exc)), scope="report"))

    def _on_report_progress(self, i: int, n: int, label: str) -> None:
        self._progress.set(min(0.95, i / max(n, 1)))
        self._set_status(f"Report: {label}…")

    def _on_report_done(self, outcome: dict[str, Any]) -> None:
        self._full_report_btn.configure(state="normal")
        self._pdf_report_btn.configure(state="normal")
        if not outcome.get("available"):
            if outcome.get("over_budget"):
                self._report_confirm_pending = True
                self._set_status(
                    f"{outcome.get('reason')}  Click the export button again to confirm.",
                    error=True,
                )
            else:
                self._set_status(str(outcome.get("reason")), error=True)
            self._progress.set(0)
            return
        path = outcome.get("path")
        self._progress.set(1.0)
        pdf = outcome.get("pdf")
        if pdf and not pdf.get("path") and pdf.get("html_path"):
            # WeasyPrint unavailable → browser-print fallback. Say so plainly.
            self._set_status(
                f"PDF engine unavailable — HTML written to {pdf['html_path']}. "
                "Open it and use your browser's Print → Save as PDF.",
                error=False,
            )
        elif pdf:
            self._set_status(f"PDF written to {pdf.get('path')} (engine: {pdf.get('engine')}).")
        else:
            self._set_status(f"Full report written to {path} ({outcome.get('calls', 0)} data requests)")
        try:  # offer to open the resulting file
            import webbrowser

            if path:
                webbrowser.open(f"file://{os.path.abspath(path)}")
        except Exception:  # noqa: BLE001
            log.debug("could not open report", exc_info=True)

    def _on_report_error(self, message: str) -> None:
        self._full_report_btn.configure(state="normal")
        self._pdf_report_btn.configure(state="normal")
        self._progress.set(0)
        self._set_status(message, error=True)

    # -- poll loop + UISink implementation ----------------------------------

    def _poll(self) -> None:
        try:
            drain_scoped(
                self._queue.get_nowait,
                sinks={
                    "analyze": self,
                    "compare": _CompareSink(self),
                    "signals": _SignalsSink(self),
                    "screener": _ScreenerSink(self),
                    "report": _ReportSink(self),
                },
                current_ids={
                    "analyze": self._run_id,
                    "compare": self._compare_run_id,
                    "signals": self._signals_run_id,
                    "screener": self._screener_run_id,
                    "report": self._report_run_id,
                },
            )
        finally:
            # Re-arm unconditionally, or one stray exception kills the UI.
            self.after(100, self._poll)

    def _on_tab_change(self) -> None:
        """Refresh the History tab whenever the user switches onto it."""
        try:
            if self._tabs.get() == "History":
                self._refresh_history()
        except Exception:  # tab callbacks must never kill the UI
            log.debug("tab change handling failed", exc_info=True)

    def on_progress(self, i: int, n: int, symbol: str) -> None:
        self._progress.set(i / n if n else 0.0)
        self._set_status(status_fetching(i, n, symbol))

    def on_done(self, result: dict[str, Any]) -> None:
        self._result = result
        self._render(result)
        self._delta.configure(text=delta_line(result.get("delta")))
        self._progress.set(1.0)
        self._set_status(f"Done — {result['fund']}.")
        self._analyze_btn.configure(state="normal")
        self._export_btn.configure(state="normal")
        self._report_btn.configure(state="normal")
        self._full_report_btn.configure(state="normal")
        self._pdf_report_btn.configure(state="normal")
        self._report_confirm_pending = False
        self._report_run_id += 1  # supersede any in-flight report build
        # Fresh run → fresh signals: previous scores no longer apply.
        self._signals_fetch_btn.configure(state="normal")
        self._signals_confirm_pending = False
        self._signals_run_id += 1  # supersede any in-flight signal fetch
        self._signals_tree.delete(*self._signals_tree.get_children())
        self._signals_rollup.configure(text="")
        self._signals_tallies.configure(text="")
        self._signals_status.configure(
            text="Fetch signals to score these holdings (uses FMP credits).",
            text_color=PANEL_FG,
        )
        try:
            self._refresh_history()  # keep the History tab's fund list warm
        except Exception:  # noqa: BLE001 — history must never break a run
            log.debug("history refresh failed", exc_info=True)

    def on_error(self, message: str) -> None:
        self._set_status(message, error=True)
        self._progress.set(0)
        self._analyze_btn.configure(state="normal")
        if self._result is not None:
            self._export_btn.configure(state="normal")

    # -- rendering ----------------------------------------------------------

    def _render(self, result: dict[str, Any]) -> None:
        self._fill_table(result["rows"], result.get("rows_ext"))
        mode = (result.get("modes") or {}).get(self._mode)
        if mode is not None and self._mode != "analyst":
            self._draw_mode_chart(result, mode)
        else:
            self._draw_chart(result)
        self._fill_summary(result, mode)
        self._caveat.configure(text=mode_caveat_text(mode))

    def _draw_mode_chart(self, result: dict[str, Any], mode: dict[str, Any]) -> None:
        """Chart for valuation / implied modes (whiskers are analyst-only)."""
        ax = self._ax
        ax.clear()
        self._style_axes()
        labels, values = mode_chart_series(result["rows"], mode["per_holding"])
        if not labels:
            ax.text(0.5, 0.5, "No holdings covered by this mode.",
                    ha="center", va="center", color=MUTED_FG, transform=ax.transAxes)
            self._fig.tight_layout()
            self._canvas.draw_idle()
            return
        y = list(range(len(labels)))
        if mode["directional"]:
            colors = [GREEN if v >= 0 else RED for v in values]
            ax.barh(y, values, color=colors, height=0.6, zorder=3)
            ax.axvline(0, color=PANEL_FG, linewidth=0.6, zorder=2)
            if mode.get("blended") is not None:
                ax.axvline(mode["blended"] * 100.0, color=ACCENT, linestyle="--",
                           linewidth=1.4, zorder=2)
            ax.set_xlabel("Cheap (+) / rich (−) vs in-fund sector peers (%)",
                          color=PANEL_FG)
        else:
            # Non-directional (§5.2): symmetric neutral bands around zero —
            # no green/red, because there is no direction.
            ax.barh(y, [2 * v for v in values], left=[-v for v in values],
                    color=ACCENT, height=0.6, zorder=3, alpha=0.85)
            ax.axvline(0, color=PANEL_FG, linewidth=0.6, zorder=4)
            if mode.get("blended") is not None:
                for sign in (1, -1):
                    ax.axvline(sign * mode["blended"] * 100.0, color=PANEL_FG,
                               linestyle="--", linewidth=1.0, zorder=4)
            fund_move = result.get("fund_implied_move")
            if fund_move and fund_move.get("move") is not None:
                for sign in (1, -1):
                    ax.axvline(sign * fund_move["move"] * 100.0, color=WARNING_FG,
                               linestyle=":", linewidth=1.2, zorder=4,
                               label="fund's own ±" if sign == 1 else None)
                ax.legend(loc="lower right", fontsize=8, facecolor=PANEL_BG,
                          edgecolor=HEADING_BG, labelcolor=PANEL_FG)
            ax.set_xlabel("Expected move by each holding's own expiry (±%)",
                          color=PANEL_FG)
        ax.set_yticks(y)
        ax.set_yticklabels(labels)
        self._fig.tight_layout()
        self._canvas.draw_idle()

    def _fill_table(
        self,
        rows: list[tuple[Any, ...]],
        rows_ext: list[dict[str, Any]] | None = None,
    ) -> None:
        self._tree.delete(*self._tree.get_children())
        for i, (symbol, weight, price, target, upside) in enumerate(rows):
            if rows_ext is not None and i < len(rows_ext):
                marker = row_marker_ext(upside, rows_ext[i].get("flags"))
            else:
                marker = row_marker(upside)
            tags = () if upside is not None else ("notarget",)
            self._tree.insert(
                "",
                "end",
                values=(
                    symbol,
                    fmt_weight(weight),
                    fmt_money(price),
                    fmt_money(target),
                    fmt_upside(upside),
                    marker,
                    "",  # Score — filled when signals are fetched
                ),
                tags=tags,
            )

    def _fill_summary(
        self, result: dict[str, Any], mode: dict[str, Any] | None = None
    ) -> None:
        n = len(result["rows"])
        b = coverage_of_top_n(result["coverage"], result["top_n_weight"])
        if mode is not None and self._mode != "analyst":
            self._summary.configure(
                text=mode_summary_line(
                    result["fund"], mode, result.get("fund_implied_move")
                )
            )
        else:
            self._summary.configure(
                text=summary_line(result["fund"], result["blended_upside"])
            )
        coverage_text = coverage_line(n, result["top_n_weight"], b)
        eff_n = effective_n_line(
            result.get("effective_n"), result.get("effective_n_basis")
        )
        if eff_n:
            coverage_text += f" · {eff_n}"
        source_bits = [
            bit
            for bit in (
                result.get("holdings_source"),
                f"as of {result['holdings_as_of']}" if result.get("holdings_as_of") else None,
            )
            if bit
        ]
        if source_bits:
            coverage_text += "\n" + " · ".join(source_bits)
            if result.get("depth_desc"):
                coverage_text += f" · {result['depth_desc']}"
        self._coverage.configure(text=coverage_text)
        self._warning.configure(text=LOW_COVERAGE_WARNING if is_low_coverage(b) else "")

    def _draw_chart(self, result: dict[str, Any]) -> None:
        ax = self._ax
        ax.clear()
        self._style_axes()

        rows_ext = result.get("rows_ext")
        whiskers: list[tuple[float, float] | None]
        if rows_ext:
            labels, upsides, weights, whiskers = whisker_series(rows_ext)
        else:
            labels, upsides, weights = chart_series(result["rows"])
            whiskers = [None] * len(labels)
        if not labels:
            ax.text(
                0.5,
                0.5,
                NO_TARGETS_MESSAGE,
                ha="center",
                va="center",
                color=MUTED_FG,
                transform=ax.transAxes,
            )
            self._fig.tight_layout()
            self._canvas.draw_idle()
            return

        y = range(len(labels))
        colors = [GREEN if u >= 0 else RED for u in upsides]
        ax.barh(list(y), upsides, color=colors, height=0.6, zorder=3)
        # Conviction bands (§4.3): analyst low..high as thin dim whiskers.
        for yi, band in zip(y, whiskers):
            if band is not None:
                ax.plot(band, [yi, yi], color=MUTED_FG, linewidth=1.0, zorder=4)
                for x in band:
                    ax.plot([x, x], [yi - 0.14, yi + 0.14], color=MUTED_FG, linewidth=1.0, zorder=4)
        ax.set_yticks(list(y))
        ax.set_yticklabels(labels)

        span = max(abs(min(upsides)), abs(max(upsides)), 1.0)
        offset = span * 0.03
        for yi, u, w in zip(y, upsides, weights):
            ha = "left" if u >= 0 else "right"
            ax.text(
                u + (offset if u >= 0 else -offset),
                yi,
                f"{w:.1f}%",
                va="center",
                ha=ha,
                color=MUTED_FG,
                fontsize=8,
            )

        ax.axvline(0, color=PANEL_FG, linewidth=0.6, zorder=2)
        blended = result.get("blended_upside")
        if blended is not None:
            ax.axvline(
                blended * 100.0,
                color=ACCENT,
                linestyle="--",
                linewidth=1.4,
                zorder=2,
                label=f"blended {fmt_upside(blended)}",
            )
            ax.legend(loc="lower right", fontsize=8, facecolor=PANEL_BG, edgecolor=HEADING_BG, labelcolor=PANEL_FG)
        ax.set_xlabel("Upside (%)", color=PANEL_FG)
        ax.margins(x=0.18)
        self._fig.tight_layout()
        self._canvas.draw_idle()

    def _style_axes(self) -> None:
        ax = self._ax
        ax.set_facecolor(PANEL_BG)
        for spine in ax.spines.values():
            spine.set_color(HEADING_BG)
        ax.tick_params(colors=PANEL_FG, labelsize=8)
        ax.xaxis.label.set_color(PANEL_FG)
        ax.yaxis.label.set_color(PANEL_FG)

    # -- status helper ------------------------------------------------------

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self._status.configure(text=text, text_color=ERROR_FG if error else PANEL_FG)


# --- entry point -----------------------------------------------------------


def main() -> None:
    """Run the app — GUI with no arguments, CLI when arguments are given.

    Dual-mode so the single packaged executable also serves the CLI: e.g.
    ``FundAnalyzer.exe report SPY --format pdf`` generates a PDF headlessly
    (this is how the clean-Windows CI proves the bundled PDF runtime works),
    while a bare double-click launches the desktop GUI.
    """
    if len(sys.argv) > 1:
        from fund_analyzer.__main__ import main as cli_main

        raise SystemExit(cli_main(sys.argv[1:]))
    enable_dpi_awareness()  # must precede window creation
    log_dir = configure_logging()
    log.info("%s starting (frozen=%s, logs=%s)", APP_NAME, is_frozen(), log_dir)
    app = FundAnalyzerApp()
    app.mainloop()


if __name__ == "__main__":
    main()
