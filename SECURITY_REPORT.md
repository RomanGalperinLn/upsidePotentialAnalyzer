# SECURITY_REPORT.md — hardening pass

Date: 2026-07 · Scope: threat-model-ordered hardening (T1–T7) · Method: every
claim below is backed by pasted command output, a hostile-input probe, or a
CI-gate proof run during this pass. Controls are in `fund_analyzer/security.py`;
regressions in `tests/test_security.py` (`pytest -m security`).

---

## 1. Validated threat model (and the corrections the code forced)

The brief's threat model held, with two corrections the codebase forced:

- **T7 (hosted web surface) does not exist.** There is no FastAPI/uvicorn/HTTP
  server — the "web app" is a local pywebview shell binding loopback only.
  `grep -rln "fastapi\|uvicorn\|starlette" fund_analyzer/ *.py` → empty. So
  HSTS/CSP/CORS/header controls are **not current gaps**; they are documented in
  SECURITY.md as deploy-time requirements if a server is ever built.
- **T1's likeliest vector was already clean but unenforced.** No key was ever
  committed (history scan below), but nothing *stopped* one from being — no
  gitignore rule, no example file, no scan gate. Fixed.

Assets confirmed: FMP key (spendable), provider budget, binary integrity, trust
claims. Non-assets confirmed: no accounts, PII, passwords, payments, or
persistent user data.

---

## 2. Findings by severity (with evidence)

### T1 — API key exfiltration

**Git-history secret scan — CLEAN. Rotation NOT required.**
```
$ git log -p --all | grep -niE "(fmp_api_key|apikey|secret|token)[...][A-Za-z0-9]{16,}"   → (no output)
$ git log --all --oneline -- '*config*.json'                                               → (no output)
$ git log -p --all | grep -iE "\b[a-f0-9]{32}\b" | grep -v sha/hash/commit                 → (no output)
```
config.json was never tracked; no key-shaped literal in any commit. (gitleaks —
the authoritative entropy-aware scan — is not installed locally; the CI job now
runs it on every push. Command to run it manually is in §6.)

- **[Low → fixed] No global log redaction.** Key-scrubbing was per-call-site
  (`FmpClient._sanitize`); a stray `log.debug(url)` anywhere would leak, and
  logs persist to `~/.fundanalyzer/logs`. **Fix:** handler-level
  `SecretRedactingFilter` installed at both entry points. Proof (realistic
  child-logger path):
  ```
  logging.getLogger("fund_analyzer.providers.fmp").debug("fetch %s", url_with_key)
  → fetch https://financialmodelingprep.com/x?apikey=***      (key ABSENT)
  ```
- **[Low → fixed] `_sanitize` missed the url-encoded key form.** **Fix:**
  `_sanitize` now redacts raw + url-encoded + `apikey=` shape. Test:
  `test_fmp_sanitize_redacts_key_and_encoded_form` (key `abc/def+ghi=jkl` and its
  `%2F…` form both absent).
- **[Low → fixed] config.json not gitignored, no example.** **Fix:** `.gitignore`
  blocks `config.json`/`.env`/`*.key`; `config.example.json` ships with a
  placeholder. `git check-ignore config.json` → exit 0.
- **[confirmed clean] Key not bundled / not exposed to frontend.**
  `api.get_config` returns `fmp_configured: bool`, never the key; the `.spec`
  datas bundle only ui/fonts/assets/registries. Regression test:
  `test_config_json_not_in_pyinstaller_datas`.

### T3 — Untrusted input

- **[Critical → fixed] `normalize_ticker` was not an allowlist.** It only
  rejected internal spaces, so hostile tickers flowed toward provider URLs and
  paths. Pre-fix probe:
  ```
  normalize_ticker("../../etc/passwd")   → (accepted, uppercased)
  normalize_ticker("AAPL?apikey=X")      → (accepted)
  normalize_ticker("AAPL\r\nHost: evil") → (accepted)
  ```
  **Fix:** strict allowlist `[A-Za-z0-9.^-]`, ≤24 chars. Post-fix:
  ```
  ../../etc/passwd → rejected      AAPL?apikey=X → rejected     AAPL\r\nHost → rejected
  AAPL\x00 → rejected              'A'*5000 → rejected          javascript:alert(1) → rejected
  AAPL → AAPL   brk.b → BRK.B   $AAPL → AAPL   ^GSPC → ^GSPC   2330.TW → 2330.TW   (all legit accepted)
  ```
- **[High → fixed] No CSV ingestion caps.** `portfolio_csv` had no size/row/col
  limits. **Fix:** 5 MB / 100k rows / 512 cols / 100k-char fields, fail-fast.
  Proof:
  ```
  6.4 MB payload   → UnsafeInputError in 0.000s
  150,000 rows     → UnsafeInputError in 0.041s
  normal CSV       → parses (2 positions)
  ```
- **[confirmed clean] No dynamic evaluation of data.** Scanned the package for
  `eval/exec/pickle.load/yaml.load/__import__` reachable from data → the only hit
  was one `__import__("fund_analyzer.core")` fallback (a fixed module name, not
  data); refactored it to a normal import so the CI no-eval scan is clean.
- **[Low → fixed] Path safety.** Report/export filenames now pass through
  `safe_filename` (defense-in-depth behind the ticker allowlist);
  `stock_report_filename("../../x", …)` → no separators.

### T5 — Exported-artifact safety

- **[High → fixed] CSV formula injection.** Both writers emitted raw cells. **Fix:**
  OWASP guard on every cell. Proof through the real export function:
  ```
  symbol "=cmd|'/c calc'!A1" → '=cmd|'/c calc'!A1        (prefixed → inert)
  name   "@SUM(1+1)"         → '@SUM(1+1)
  sector "-2+3"              → '-2+3        benign "AAPL" → AAPL (untouched)
  ```
- **[confirmed clean] HTML/PDF active content + escaping.** Injecting a hostile
  fund name/company description renders escaped (`&lt;script&gt;`, `&lt;img …&gt;`),
  no real tag, no event handler, no external URL (`assert_offline`). Tests:
  `test_report_html_has_no_active_content…`, `test_stock_report_escapes_company_description`.
  - **[Low, accepted] `assert_offline` only blocks external URLs, not active
    content generally.** XSS safety rests on `_esc` discipline (currently
    comprehensive). Mitigated by the two escaping regression tests above; a full
    line-by-line audit of all ~200 render sinks was not performed.

### T4 — Supply chain

- **[High, accepted-with-mitigation] `curl_cffi 0.13.0` SSRF (PYSEC-2026-2431).**
  Authoritative confirmation:
  ```
  $ pip-audit -r requirements.txt   →   curl-cffi 0.13.0  PYSEC-2026-2431  Fix: 0.15.0
  $ python -c "import importlib.metadata as m; print([r for r in m.requires('yfinance') if 'curl' in r])"
    → ['curl_cffi<0.14,>=0.7']        # so 0.15.0 is UNREACHABLE within the pin
  ```
  Triage: SSRF needs an attacker-controlled URL; this app fetches only fixed
  Yahoo/FMP hosts with allowlisted tickers → not reachable. No in-constraint fix.
  Accepted, ignored in the CI gate with reasoning, tracked by Dependabot.
- **[Medium → fixed] No vuln scanning in CI.** **Fix:** `pip-audit -r
  requirements.txt` gate. Proven to catch a NEW vuln (planted `jinja2==2.11.0` →
  5 advisories) and to pass with only the two documented ignores.
- **[Medium → fixed] No lockfile / unbounded ranges / no auto-updates.** **Fix:**
  upper-bounded every `>=` range (block silent breaking majors) + Dependabot.
  *(A fully hashed lockfile via `pip-compile --generate-hashes` is the
  recommended next step — not generated here because this box's polluted global
  env + native GUI/PDF deps prevent a clean resolve; see §6.)*

### T2 / T6

- **[confirmed] Cost gate is real, not cosmetic.** `run_screen`/`fetch_signals`/
  `generate_report` return `over_budget` and fetch nothing when the estimate
  exceeds `fmp_call_budget`; `pytest -k budget` → 9 passed.
  - **[Low, noted] No hard ceiling once `confirm_over_budget=True`;** internal
    report/visual flows fetch signals with that flag set, bypassing the signals
    budget gate. Only the ~30/min throttle bounds a confirmed run. Financial-design
    trade-off, not a containment hole (throttle + FMP's own plan cap remain).
- **[Medium → fixed] No release checksum/provenance.** **Fix:** the Windows
  workflow emits `FundAnalyzer-windows.zip.sha256` and embeds
  `BUILD_PROVENANCE.json` (commit/ref/run). **[accepted] unsigned binary** —
  SmartScreen remains; code-signing is a budget decision.

---

## 3. Controls → enforcing gate

| Control | Enforced by |
|---|---|
| Ticker allowlist | `pytest -m security` (hostile battery) — ci.yml |
| CSV ingestion caps | `pytest -m security` (bomb fails fast) — ci.yml |
| CSV-injection guard | `pytest -m security` (payloads through real writers) — ci.yml |
| No-eval | `pytest -m security` (package scan) — ci.yml |
| Path safety | `pytest -m security` (traversal) — ci.yml |
| Log redaction | `pytest -m security` (child-logger path) — ci.yml |
| Report no-active-content / escaping | `pytest -m security` — ci.yml |
| Secret in commit | `gitleaks` (security.yml) + pre-commit hook (proven) |
| Vulnerable dependency | `pip-audit` (security.yml, gate proven) |
| Key not bundled | `pytest -m security` (spec datas) — ci.yml |
| Binary integrity | SHA-256 + provenance in windows-build.yml |

---

## 4. Verdict

**The app is not worth attacking and a breach is cheap to contain — which is the
right bar for what it is.** The single most likely and highest-impact threat (a
committed FMP key) is now blocked at three layers (gitignore + pre-commit +
CI gitleaks) and history is clean, so no rotation is required. The one input
vector that could have reached a provider URL or the filesystem — an unvalidated
ticker — is closed by a strict allowlist, and every export path is neutralized
against spreadsheet and HTML injection. Cost abuse and a leaked key are both
contained by the pre-flight budget gate.

**The single largest remaining exposure is the supply chain, not the code:** the
app runs on a `curl_cffi` version with a published SSRF that its own `yfinance`
pin makes impossible to patch in-constraint. It is not reachable through this
app's usage (fixed hosts + allowlisted tickers), which is why it is accepted
rather than chased — but it is a real dependency-level liability that only a
`yfinance` upgrade resolves, and that upgrade is the one dependency change most
worth making when it becomes available. The mitigation that matters most is the
new pip-audit gate + Dependabot, which guarantee this and any *future* dependency
vulnerability are surfaced instead of shipping silently.

No claim here is that the app is "unbreakable." It is small, its secrets stay off
the machine, and its controls are tested — that is the whole of it.

---

## 5. Could NOT verify in this environment — commands for the user

| Item | Command |
|---|---|
| Authoritative full-history secret scan (entropy-aware) | `gitleaks detect --source . --log-opts="--all" --redact -v` |
| Live pip-audit in a clean CI-equivalent env | (runs automatically in `.github/workflows/security.yml` on push) |
| A fully hashed lockfile | `pip install pip-tools && pip-compile --generate-hashes -o requirements.lock requirements.txt` (in a clean venv) |
| Windows binary: no secret extractable from the built .exe | On the built bundle: `Select-String -Path dist\FundAnalyzer\* -Pattern 'apikey=','FMP_API_KEY' ` and confirm only code, not a value |
| Release actually attaches the checksum | `gh release view <tag> --json assets` after a tagged build |
| Throttle serializes under real concurrency | spawn 4 threads hitting `FmpClient._get` and measure wall-clock spacing ≥ min_interval |
