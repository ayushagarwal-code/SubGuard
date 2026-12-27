# Changelog

All notable changes to SubGuard are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and [Semantic Versioning](https://semver.org/).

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
