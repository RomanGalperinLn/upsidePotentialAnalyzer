# Security Policy

## Reporting a vulnerability

Open a **private** report via GitHub Security Advisories ("Report a
vulnerability" on the repo's Security tab), or email the maintainer. Please
don't file a public issue for a suspected vulnerability. There is no bug-bounty
program; this is a single-maintainer open-source project.

If you believe the operator's FMP API key may have been exposed (see the threat
model), the correct first action is to **rotate the key** at the FMP dashboard —
do that before anything else.

## What this app is (and isn't)

A desktop fund-analysis tool. It has **no user accounts, no passwords, no PII, no
payment data, no money movement, and no persistent user data of consequence.**
Most "scary" breach scenarios (account takeover, data exfiltration, credential
theft) simply don't apply, and we deliberately don't build defenses for them —
that would be security theater. The realistic assets are narrow, so the controls
are narrow.

## Threat model

Assets worth protecting: (a) the operator's FMP API key (spendable money),
(b) hosting/provider budget, (c) integrity of the distributed desktop binary,
(d) the app's correctness/trust claims.

| # | Threat | Posture |
|---|--------|---------|
| T1 | API-key exfiltration (commit / logs / bundle) | Controlled — see below |
| T2 | Cost abuse (driving up FMP spend) | Controlled — pre-flight budget gate stops paid calls |
| T3 | Malicious input (tickers, CSVs, provider responses) | Controlled — allowlist + caps + no-eval |
| T4 | Vulnerable/compromised dependency | Gated — pip-audit + Dependabot; one documented exception |
| T5 | Exported-artifact abuse (CSV/HTML injection) | Controlled — OWASP CSV guard + HTML escaping |
| T6 | Desktop-binary tampering/impersonation | Partial — checksum + provenance; unsigned (accepted risk) |
| T7 | Hosted web surface | N/A — no server exists (local pywebview only) |

## Controls (every one is enforced by a test or CI gate)

All live in `fund_analyzer/security.py` with regression tests in
`tests/test_security.py` (`pytest -m security`, run on every push by
`.github/workflows/ci.yml`).

- **T1 — Secret hygiene.** The FMP key is read only from the `FMP_API_KEY` env
  var or a per-user `config.json` (in the OS app-data dir, never the repo);
  never defaulted in code, never bundled into the binary, never returned to the
  frontend. A handler-level logging filter (`SecretRedactingFilter`) scrubs
  `apikey=`/key-shaped values from every log record; `FmpClient._sanitize`
  redacts the raw and url-encoded key. `config.json`/`.env`/`*.key` are
  gitignored; `config.example.json` ships with a placeholder. Enforcement:
  `gitleaks` (full history) in CI + a self-contained pre-commit hook
  (`tools/check_no_secrets.py`).
- **T2 — Cost containment.** `fmp_call_budget` (default 250) gates
  `run_screen`/`fetch_signals`/`generate_report`: when the pre-flight estimate
  exceeds the budget they return `over_budget` and fetch **nothing** until the
  user confirms. A process-wide throttle (~30 calls/min) bounds the rate. This
  is the containment guarantee if a key ever leaks.
- **T3 — Untrusted input.** `sanitize_ticker` enforces a strict allowlist
  (`[A-Za-z0-9.^-]`, ≤24 chars) before any symbol reaches a provider URL or
  filesystem path. CSV ingestion is capped (5 MB / 100k rows / 512 cols /
  100k-char fields) and fails fast. No parsed data ever reaches
  `eval`/`exec`/`pickle`/`yaml.load`/`__import__` (scanned in CI). Report/export
  filenames pass through `safe_filename`.
- **T4 — Supply chain.** `pip-audit -r requirements.txt` runs in CI and fails on
  any known-vulnerable dependency **except** two documented, tracked exceptions
  (below). Dependabot proposes updates weekly. `>=` ranges are upper-bounded to
  block silent breaking majors.
- **T5 — Export safety.** Every CSV cell is passed through an OWASP
  CSV-injection guard (`=,+,-,@,TAB,CR` → text-prefixed). Reports are
  self-contained: no `<script>`, no event handlers, no external URLs
  (`assert_offline`), and all provider/user strings are HTML-escaped at render.
- **T6 — Binary integrity.** The Windows release workflow publishes a SHA-256
  checksum and embeds `BUILD_PROVENANCE.json` (commit/ref/run) in the bundle;
  releases are built only by CI from a tagged commit.

## Accepted risks (documented, not chased)

- **Unsigned .exe → SmartScreen warning.** Code-signing is a budget decision
  (an EV certificate costs money), not an engineering one. The SHA-256 checksum
  lets a careful user verify integrity; the "unknown publisher" prompt remains.
- **A determined attacker can reverse-engineer the desktop app.** That is why
  **no secret is ever shipped** — the key stays in the user's env/config.
- **Free-tier provider data can be wrong or manipulated upstream.** Mitigated by
  disclosure (the app labels sources, as-of dates, and a data-quality line), not
  by prevention.
- **No user accounts → no account-takeover surface.** Deliberate, not accidental.
- **`curl_cffi` 0.13.0 SSRF (PYSEC-2026-2431).** Transitive via `yfinance==1.2.0`
  (which pins `curl_cffi<0.14`; the fix is in 0.15.0, unreachable). The SSRF
  needs an attacker-controlled request URL, but this app only fetches fixed
  Yahoo/FMP endpoints with allowlisted tickers, so the surface is not reachable
  via user input. Tracked by the pip-audit ignore + Dependabot; revisit when a
  yfinance release lifts the pin.
- **`pytest` advisory (PYSEC-2026-1845).** Test-only dependency — a test-runner
  CVE is never shipped and never touches the key or user data at runtime.

We deliberately do **not** build: a WAF, DDoS mitigation, an auth system (there
are no accounts), custom crypto, or an intrusion-detection stack.

## If a hosted web version is ever built (T7, not today)

There is no FastAPI/HTTP server. If one is added, it must ship with: HTTPS+HSTS,
a `Content-Security-Policy`, `X-Content-Type-Options: nosniff`, `Referrer-Policy`,
frame-ancestors lock, CORS restricted to the app origin, request-body size caps,
generic error responses (no stack traces), disabled/protected API docs, and the
existing cost-protection layer as the spend circuit-breaker.
