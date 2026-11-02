"""Central security primitives (threat-model-ordered controls).

One module so every control has a single, testable home and cannot drift into
per-call-site variants. Nothing here is heavyweight — it is deliberately small,
because the threat model is small (see SECURITY.md): no accounts, no PII, no
money movement. The assets are the operator's FMP key, their hosting budget,
the integrity of the shipped binary, and the app's trust claims.

Controls:
  * :func:`sanitize_ticker` — strict allowlist for anything interpolated into a
    provider URL or a filesystem path (T3).
  * :func:`sanitize_csv_cell` — OWASP CSV-injection guard for every export (T5).
  * :func:`safe_filename` — confine a user-influenced filename to one basename (T3/T5).
  * :func:`redact_secrets` + :class:`SecretRedactingFilter` — scrub key-shaped
    values from every log record and error string (T1).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

# --- T3: ticker / symbol allowlist -------------------------------------------

#: A ticker may contain only letters, digits, dot, caret, hyphen, equals? NO —
#: only the characters real symbols use. This runs BEFORE a symbol reaches a
#: provider URL (blocks query/CRLF/header injection) or a path (blocks
#: traversal). Class shares (BRK.B), indices (^GSPC), and foreign suffixes
#: (2330.TW) all fit; 24 chars is far above any real ticker.
_TICKER_RE = re.compile(r"^[A-Za-z0-9.\^\-]{1,24}$")
MAX_TICKER_LEN = 24


class UnsafeInputError(ValueError):
    """Raised when input fails a security allowlist (kept distinct so callers
    can map it to a clean 4xx / user error without leaking internals)."""


def sanitize_ticker(raw: str) -> str:
    """Return the uppercased ticker if it matches the strict allowlist, else raise.

    The allowlist is the security boundary: any character outside
    ``[A-Za-z0-9.^-]`` (spaces, slashes, ``?``, ``&``, CR/LF, NUL, unicode
    look-alikes, path separators) is rejected here, before the value is
    interpolated anywhere. Length is bounded to block absurd-length payloads.
    """
    if raw is None:
        raise UnsafeInputError("No ticker provided.")
    candidate = str(raw).strip()
    if not candidate:
        raise UnsafeInputError("No ticker provided.")
    if len(candidate) > MAX_TICKER_LEN:
        raise UnsafeInputError("Ticker is implausibly long.")
    if not _TICKER_RE.match(candidate):
        raise UnsafeInputError(
            "Invalid ticker — use letters, digits, '.', '-', '^' only "
            "(e.g. AAPL, BRK.B, ^GSPC)."
        )
    return candidate.upper()


def is_safe_ticker(raw: str) -> bool:
    try:
        sanitize_ticker(raw)
        return True
    except UnsafeInputError:
        return False


# --- T3: CSV ingestion caps --------------------------------------------------
#: A holdings/portfolio CSV is tiny in practice (hundreds of rows); these caps
#: are generous but bound memory and parse time so a hostile or accidental
#: "CSV bomb" fails fast with a clear error instead of OOM/hang.
MAX_CSV_BYTES = 5_000_000        # 5 MB of text
MAX_CSV_ROWS = 100_000
MAX_CSV_COLS = 512
MAX_CSV_FIELD = 100_000          # per-field character cap (also set on csv module)


def check_csv_size(text: str) -> None:
    """Reject an over-size CSV payload before parsing (T3)."""
    if text is None:
        raise UnsafeInputError("No CSV content.")
    n = len(text.encode("utf-8", "ignore")) if isinstance(text, str) else len(text)
    if n > MAX_CSV_BYTES:
        raise UnsafeInputError(
            f"CSV is too large ({n:,} bytes > {MAX_CSV_BYTES:,} limit). "
            "A holdings file should be well under this."
        )


# --- T5: CSV formula-injection guard -----------------------------------------

#: Leading characters a spreadsheet may interpret as a formula/command (OWASP
#: "CSV Injection"). TAB and CR are included because Excel treats them as cell
#: starts too.
_CSV_DANGEROUS_PREFIX = ("=", "+", "-", "@", "\t", "\r")


def sanitize_csv_cell(value: object) -> str:
    """Neutralize a value so it cannot execute when the CSV is opened in a
    spreadsheet, without changing what a human reads.

    Any cell whose text begins with a formula trigger is prefixed with a single
    quote (the spreadsheet-standard "treat as text" escape). Non-strings pass
    through as their ``str`` form; ``None`` becomes empty.
    """
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    if text and text[0] in _CSV_DANGEROUS_PREFIX:
        return "'" + text
    return text


def sanitize_csv_row(row) -> list[str]:
    """Apply :func:`sanitize_csv_cell` across a row (for csv.writer)."""
    return [sanitize_csv_cell(cell) for cell in row]


# --- T3: filesystem path safety ----------------------------------------------


def safe_filename(name: str, *, default: str = "export") -> str:
    """Reduce a user-influenced name to a single safe basename.

    Strips any directory component (so ``../../etc/passwd`` and
    ``/abs/path`` collapse to their final segment), drops characters outside a
    conservative set, and never returns an empty or dot-only name. This is the
    last line for report/export filenames; callers still join it to a fixed
    output directory.
    """
    base = Path(str(name)).name                    # drops all directory parts
    base = re.sub(r"[^A-Za-z0-9._-]", "_", base).strip("._")
    return base or default


def within_directory(path: str | Path, directory: str | Path) -> bool:
    """True iff ``path`` resolves inside ``directory`` (blocks traversal)."""
    try:
        root = Path(directory).resolve()
        target = Path(path).resolve()
        return root == target or root in target.parents
    except Exception:  # noqa: BLE001
        return False


# --- T1: secret redaction ----------------------------------------------------

#: Query-string ``apikey=<value>`` (FMP puts the key in the URL) and long
#: hex/alnum secret-shaped tokens. Applied to log records and error strings so a
#: key can never surface via a stray ``log.debug(url)`` or an exception trace.
_SECRET_PATTERNS = [
    re.compile(r"(?i)(apikey=)[^&\s\"']+"),
    re.compile(r"(?i)(api[_-]?key['\"\s:=]+)[A-Za-z0-9]{16,}"),
    re.compile(r"(?i)(token['\"\s:=]+)[A-Za-z0-9]{16,}"),
]
_REDACTION = "***"


#: Live API keys registered at startup (FMP, Twelve Data, …). Redacted by exact
#: match in EVERY log record and error string, so a bare key that never appeared
#: in ``apikey=`` form is still scrubbed globally — this is how the one logging
#: filter covers each provider's key without the call site having to pass it.
_LIVE_SECRETS: set[str] = set()


def register_secret(value: str | None) -> None:
    """Register a live key so the log filter redacts it everywhere (idempotent)."""
    if value and len(str(value).strip()) >= 8:
        _LIVE_SECRETS.add(str(value).strip())


def redact_secrets(text: str, *, extra: str | None = None) -> str:
    """Scrub secret-shaped substrings from ``text``.

    ``extra`` (the live key, when a caller knows it) is redacted first by exact
    match; every :func:`register_secret`-registered key is scrubbed too; then the
    shape-based patterns catch keys the code never held (e.g. a key pasted into a
    config a user is debugging).
    """
    if text is None:
        return text
    out = str(text)
    if extra:
        out = out.replace(extra, _REDACTION)
    for secret in _LIVE_SECRETS:
        if secret in out:
            out = out.replace(secret, _REDACTION)
    for pat in _SECRET_PATTERNS:
        out = pat.sub(lambda m: m.group(1) + _REDACTION, out)
    return out


class SecretRedactingFilter(logging.Filter):
    """A logging filter that redacts secret-shaped values from every record.

    Installed on the root logger by :func:`install_log_redaction`, so it covers
    all handlers (file + console) regardless of where the log call originates.
    Redacts the formatted message and any string args.
    """

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003
        try:
            if isinstance(record.msg, str):
                record.msg = redact_secrets(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: redact_secrets(v) if isinstance(v, str) else v
                                   for k, v in record.args.items()}
                else:
                    record.args = tuple(
                        redact_secrets(a) if isinstance(a, str) else a for a in record.args)
        except Exception:  # noqa: BLE001 — logging must never raise
            pass
        return True


_FILTER = SecretRedactingFilter()


def install_log_redaction() -> None:
    """Attach the redaction filter to every root-logger HANDLER (idempotent).

    It must go on the handlers, not the logger: a logger-level filter is skipped
    for records that PROPAGATE up from child loggers (e.g. ``fund_analyzer.*``),
    whereas a handler-level filter runs on every record the handler emits. Also
    added to the root logger itself for records logged directly to it.
    """
    root = logging.getLogger()
    for target in (root, *root.handlers):
        if _FILTER not in getattr(target, "filters", []):
            target.addFilter(_FILTER)
