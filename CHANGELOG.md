# Changelog

All notable changes to SubGuard are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

## [1.1.0] - 2026-12-27

### Added
- **Password-Protected PDF Support (Memory-Only):** Optional `type="password"` (`autocomplete="off"`) unlock field in the Import UI (cleared immediately after upload) and `--pdf-password` / interactive `getpass` prompt in the CLI. Compatible with both `pypdf>=4.0` and `PyPDF2 3.0.1`; handles wrong passwords and unsupported encryption with friendly plain-English messages and never stores, logs, or echoes passwords.
- **Upcoming Renewals Timeline (30/60/90 Days) & Annual Savings Hints:** Calendar-accurate renewal projection across active recurring charges with a `≤14d` next-payday highlight, exact `Decimal` cash totals (14d / 30d / 60d / 90d), 3-lane timeline view, Overview preview card, annual-vs-monthly billing estimate hints (~16% / ≈2 months free), and `subguard renewals` CLI command.
- **Month-over-Month Comparison, Top Merchants Share % & Unusual-Spend Anomaly Alerts:** Active vs previous calendar month category deltas (`delta_amount`, `delta_pct`, `↑`/`↓`/`NEW`/`STOP`), Top Merchants Leaderboard with exact `Decimal` spend share `%` and slim bars, anomaly detector flagging debits `> 2.5×` category median when the category has `≥4` historical debits (with plain-English explanations), and `subguard anomalies` CLI command.
- **Multi-Account Tags, Reimbursable Flag & Internal Self-Transfer Detection:** Safe idempotent SQLite migration adding `account_label` (default `Main Account`), `is_reimbursable`, `is_transfer`, and `transfer_locked` columns on `transactions`. Auto-detects cross-account exact-amount debit/credit pairs within 2 days and explicit self-transfer narration keywords, excluding self-transfers from personal Income/Spend and reimbursables from personal net burn (with UI toggle + `--include-reimbursable`). Inline UI controls and `subguard tag` CLI command allow editing tags/flags per transaction.
- **Enriched Multi-Account Demo Dataset:** `generate_demo_bundle()` loads *Main Checking*, *Rewards Credit Card*, and *Savings Vault* statements demonstrating self-transfers, a reimbursable client flight, and an unusual-spend spike alongside subscriptions, price hikes, and double-charges.

### Security
- Memory-only secret handling (`_scrub_secret`, immediate DOM/local reference clearing, `MAX_PDF_PASSWORD_LENGTH = 256`, no session/SQLite/log persistence).
- Extended CSP/XSS/CSRF/Host-allowlist protections to all v1.1.0 endpoints and CSV exports (now including `Account`, `Reimbursable`, `Transfer` columns).
- Hardened Windows path normalization via `os.path.realpath()` for 8.3 short paths.

## [1.0.0] - 2026-12-27

### Added
- Exact `decimal.Decimal` and integer minor-unit accounting engine (`subguard/money.py`) with Hamilton largest-remainder percentage allocation (always summing to `100.0%`) and formula-injection-safe CSV export.
- Auto-detecting CSV parser supporting comma, semicolon, tab, and pipe delimiters, UTF-8/BOM/CP1252 encodings, flexible bank/UPI header aliases, separate debit/credit columns, signed amounts, accounting parentheses, DR/CR hints, European decimals, and Indian/international grouping.
- Best-effort text PDF statement parser using `pypdf` (with `PyPDF2` fallback shim).
- Smart UPI and bank narration normalization (`normalize_merchant`) and rule-based categorizer with user custom overrides.
- Hardened local SQLite store (`WAL`, `trusted_schema=OFF`, parameterized queries) with deterministic SHA-256 deduplication fingerprints that preserve legitimate same-day double-charges while ignoring re-imported statements.
- Analytics engine detecting weekly/biweekly/monthly/quarterly/yearly subscriptions, >2% price hikes, 48-hour double-charges, monthly cashflow, category breakdowns, top merchants, and ≥80% budget threshold warnings.
- Loopback-only (`127.0.0.1:5064`) Flask dashboard with strict zero-`'unsafe-inline'` CSP, CSRF tokens, `Host` allowlist, `HttpOnly`/`SameSite=Strict` cookies, native `<svg>` charts, `<progress>` bars, zero `innerHTML`, zero inline styles, drag-and-drop import, demo dataset for fictional user Alex, and confirmation modal for clearing data.
- Command-line interface (`import`, `summary`, `subscriptions`, `duplicates`, `export`, `demo`, `web`) and portable launcher/Windows `.bat` starter.
- GitHub Actions CI matrix (`ubuntu-latest` + `windows-latest`, Python 3.10–3.12) and PyInstaller Windows release workflow with SHA-256 checksums.
