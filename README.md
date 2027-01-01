# SubGuard

[![CI](https://img.shields.io/github/actions/workflow/status/ayushagarwal-code/SubGuard/ci.yml?branch=main&label=CI)](https://github.com/ayushagarwal-code/SubGuard/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/ayushagarwal-code/SubGuard?label=Release)](https://github.com/ayushagarwal-code/SubGuard/releases)
[![Python](https://img.shields.io/badge/Python-3.10%20%7C%203.11%20%7C%203.12-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License](https://img.shields.io/github/license/ayushagarwal-code/SubGuard)](LICENSE)
[![Offline](https://img.shields.io/badge/Privacy-100%25%20Offline-10b981)](#security--privacy)

**100% offline bank & UPI statement expense tracker, duplicate-charge detector, and forgotten-subscription auditor.**

Drop in your bank CSV or text-based PDF statement and SubGuard runs completely on your own computer to show where your money goes, catch recurring subscriptions and price hikes (>2%), flag accidental double-charges within 48 hours, and warn when spending hits monthly category budgets — using exact `decimal.Decimal` math with zero floating-point drift.

![SubGuard Demo](1798805276069.gif)

![SubGuard Dashboard](docs/screenshot.png)

## Key Features

- **Smart CSV & Encrypted PDF Statement Parser:** Auto-detects delimiter (`,`, `;`, `\t`, `|`), encoding (`UTF-8`, `UTF-8 BOM`, `CP1252`), header aliases, separate Debit/Credit columns, signed values, `DR`/`CR` suffixes, accounting parentheses, currency symbols (`₹`, `$`, `€`, `£`), European decimals, and Indian/international thousands grouping. Best-effort text PDF extraction via `pypdf` (with `PyPDF2` fallback), including **memory-only unlock for password-protected PDFs** (never saved, logged, or echoed).
- **Upcoming Renewals Timeline (30/60/90 Days) & Annual Hints:** Calendar-accurate projected renewal dates across the next 30, 60, and 90 days with a **Due ≤14d (Next Payday)** highlight, exact `Decimal` cash totals, and annual-vs-monthly savings estimates (~16% / ≈2 months free).
- **MoM Comparison, Top Merchants Share % & Unusual-Spend Anomalies:** Active-vs-previous month category deltas (`↑` / `↓` / `NEW` / `STOP`), Top Merchants Leaderboard with `%` share bars, and anomaly alerts flagging debits `> 2.5×` historical category median (when a category has `≥4` debits).
- **Multi-Account Tags, Reimbursable Flag & Self-Transfer Detection:** Tag imports and transactions by account (`Main Checking`, `Rewards Credit Card`, `Savings Vault`, etc.), mark reimbursable expenses (excluded from personal net burn with a toggle to include), and automatically detect internal self-transfers (matching debit + credit across different accounts within 2 days or self-transfer narration keywords) so moving your own money never double-counts.
- **UPI & Bank Merchant Normalization:** Cleans noisy narrations like `UPI/6091002211/NETFLIX/netflix@axis/AutoPay` → `Netflix` and `AMZN MKTP IN*9X2K1` → `Amazon`.
- **Exact Decimal Accounting:** Every monetary value is stored and computed as integer minor units / `decimal.Decimal` — never binary float. Category percentage shares use Hamilton's largest-remainder method so they always sum to exactly `100.0%`.
- **SHA-256 Deduplication:** Bank references distinguish matching charges from different files within an account. Re-importing the same transaction skips it, including older records with stored references. Without IDs, the importer matches repeated charges by occurrence. Review any flagged matches against the original statements, since two separate payments can look identical.
- **Recurring Subscription & Price Hike Detector:** Identifies weekly, biweekly, monthly, quarterly, and yearly cadences, estimates monthly and annual burn, flags >2% price hikes against prior cycle averages, and lets you mark items as *Ignored* or *Cancelled*.
- **Duplicate / Double-Charge Detector:** Flags identical merchant + exact amount debits within 48 hours (`Same Day` / `1–2d Apart`) and totals potential recovery.
- **Budgets, Custom Rules & Safe Exports:** Set monthly category budgets (warnings at ≥80%), save custom merchant-to-category rules, override individual transactions inline, and export formula-injection-safe CSV or exact-Decimal JSON summaries.
- **Editorial Light & Dark Fintech Dashboard:** Mercury/Stripe-inspired Warm Ivory Light default with live True Charcoal Dark toggle (`theme.js`, zero FOUC, zero inline JS), semantic colour palette across charts and category bars, collapsible 3-step quick start strip, currency switcher (`₹` / `$` / `€` / `£`), drag-and-drop import, fictional **Alex** demo statement button, native `<svg>` cashflow chart, smooth reduced-motion-safe transitions, and accessible confirmation modal for clearing all data.

## Quick Start

### Option A — Windows Standalone Executable (No Python Required)

1. Download `SubGuard-windows.exe` (and optional `SubGuard-windows.exe.sha256`) from [GitHub Releases](https://github.com/ayushagarwal-code/SubGuard/releases).
2. Double-click `SubGuard-windows.exe`.
3. SubGuard starts locally at `http://127.0.0.1:5064` and opens in your default browser.

### Option B — Run from Source (Windows / macOS / Linux)

Requires **Python 3.10+**.

```bash
git clone https://github.com/ayushagarwal-code/SubGuard.git
cd SubGuard
pip install -e .
subguard web
```

On Windows, you can also double-click `StartSubGuard.bat` (auto-uses `py -3` or `python`).

### How to Use It Properly (3 Easy Steps)

1. **Add your recurring bills & subscriptions once** (or import your bank statement CSV/PDF) — pick your main currency so totals add up cleanly.
2. **Check upcoming renewals & alerts once a month:** Spot forgotten trials, price hikes, and overlapping services before they auto-charge.
3. **Save a backup file before switching phones:** In the mobile Import tab, use **Export Recovery Backup**. The unencrypted, checksum-verified JSON includes transactions, import history, currency and subscription choices; keep it privately and use **Restore Backup** on an empty mobile ledger. The restore refuses to overwrite existing records. CSV and report JSON exports are analysis formats, not full recovery files.

## CLI Usage

```bash
# Load the multi-account fictional demo dataset for Alex
subguard demo --currency INR

# Import one or more CSV / PDF statements (with account tag & optional PDF password)
subguard import statement_oct.csv protected_nov.pdf --account "Main Checking" --currency INR
# Leave --pdf-password blank to be prompted securely via getpass (recommended)

# Print cashflow summary, category shares & Month-over-Month delta
subguard summary --month 2026-12
subguard summary --account "Rewards Credit Card" --include-reimbursable

# Inspect detected subscriptions, burn estimate & price hikes
subguard subscriptions

# Project upcoming renewals across 14 / 30 / 60 / 90 days + annual savings hints
subguard renewals

# Flag unusual debits >2.5x category median (>=4 historical debits)
subguard anomalies

# Flag accidental duplicate / double-charges within 48 hours
subguard duplicates

# Tag an individual transaction's account, reimbursable, or self-transfer flag
subguard tag 12 --account "Rewards Credit Card" --reimbursable on

# Export formula-injection-safe CSV or exact-Decimal JSON
subguard export --format csv --output clean_transactions.csv
subguard export --format json --output summary.json

# Launch the loopback-only dashboard on a custom port
subguard web --port 5064 --no-browser
```

Override the local SQLite location via `--data-dir <path>` or the `SUBGUARD_HOME` environment variable. Defaults:
- Windows: `%LOCALAPPDATA%\SubGuard\subguard.sqlite3`
- macOS / Linux: `~/.subguard/subguard.sqlite3`

## Mobile (Android APK & iPhone PWA)

SubGuard ships with a **100% offline mobile app** inside [`mobile/`](mobile/) — available as both an installable **Android APK** (Capacitor 6.2.4) and an **iPhone / Android PWA** powered by exact `BigInt` minor-unit accounting and IndexedDB local storage (with `localStorage` fallback).

![SubGuard Mobile Dashboard](docs/mobile-screenshot.png)

### Option A — Android APK (Zero Internet Permission)

1. Download `SubGuard-android.apk` and `SubGuard-android.apk.sha256` from [GitHub Releases](https://github.com/ayushagarwal-code/SubGuard/releases).
2. Verify the SHA-256 checksum locally, then install the APK.
3. The CI build explicitly removes `android.permission.INTERNET` (with `tools:node="remove"`) from the merged Android manifest and verifies via `aapt dump permissions` and `apksigner verify --print-certs`.
4. Release APKs use a persistent **release keystore** and a monotonically increasing `versionCode` so installing a newer release updates **in place without losing local IndexedDB data**.

> **Maintainers (Release Signing):** Configure these GitHub Actions repository secrets before pushing a `v*` tag: `ANDROID_KEYSTORE_BASE64`, `ANDROID_KEYSTORE_PASSWORD`, `ANDROID_KEY_ALIAS`, and `ANDROID_KEY_PASSWORD`. Tag builds fail loudly if any secret is missing.

### Option B — iPhone / Android Offline PWA (GitHub Pages)

1. Open `https://ayushagarwal-code.github.io/SubGuard/` once while online (GitHub Pages workflow: [`.github/workflows/pages.yml`](.github/workflows/pages.yml)).
2. **iPhone / iPad (Safari):** Tap **Share → Add to Home Screen → Add**.
3. **Android (Chrome):** Tap the menu → **Install app**.
4. The cache-first service worker (`mobile/sw.js`) caches all assets locally so subsequent launches work completely offline.

## Security & Privacy

- **100% offline:** Zero cloud APIs, zero telemetry, zero external fonts or CDNs.
- **Loopback only:** Defaults to and enforces loopback bind (`127.0.0.1:5064`) with a strict `Host` allowlist.
- **Strict CSP (zero `'unsafe-inline'`):** External stylesheets and scripts only, zero inline styles, zero `innerHTML`.
- **CSRF + Origin checks:** Every `POST`/`PUT`/`PATCH`/`DELETE` route verifies a per-session token with `hmac.compare_digest`.
- **Safe SQLite & CSV export:** `PRAGMA trusted_schema=OFF`, parameterized SQL, and formula-injection neutralization (`=`, `+`, `-`, `@`, `\t`, `\r`) on all CSV exports.

See [SECURITY.md](SECURITY.md) for details.

## Running Tests

```bash
python -B -W error::ResourceWarning -m unittest discover -s tests -v
```

## License

MIT — Copyright (c) 2026 ayushagarwal-code. See [LICENSE](LICENSE).

To check for a new version, use the **Check for updates** link in the app. It opens the official GitHub releases page (no network is required for local work). Browser/PWA updates wait for the user to save work and explicitly activate/reload, or close the app and reopen after activation.
