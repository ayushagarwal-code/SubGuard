# Security Policy

## Threat Model & Local-First Controls

SubGuard is designed to run strictly offline on your own computer:

- **Loopback-only binding:** The web server refuses non-loopback hosts and defaults to `127.0.0.1:5064`.
- **DNS-rebinding mitigation:** Incoming requests must match an explicit `Host` allowlist.
- **CSRF & origin enforcement:** All mutating routes (`POST`, `PUT`, `PATCH`, `DELETE`) require a per-session token compared with `hmac.compare_digest` plus same-origin checks.
- **Strict Content Security Policy:** `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'` — zero `'unsafe-inline'` (including the zero-FOUC `/static/theme.js` theme toggle script).
- **DOM XSS prevention:** Frontend builds all elements via `document.createElement` and `textContent` (zero `innerHTML`).
- **Cookie & framing hardening:** Session cookies set `HttpOnly` and `SameSite=Strict`; responses set `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **SQLite hardening:** `PRAGMA trusted_schema=OFF`, `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, and strictly parameterized queries.
- **CSV formula injection protection:** Exported CSV cells beginning with `=`, `+`, `-`, `@`, `\t`, or `\r` (including after leading spaces) are prefixed with a single quote `'`.
- **Upload guardrails:** Extensions are allowlisted (`.csv`, `.tsv`, `.txt`, `.pdf`) and uploads are capped at 16 MB.
- **Memory-only PDF password handling:** Passwords entered to unlock encrypted PDF statements (`autocomplete="off"` in the UI, `--pdf-password` or `getpass` in the CLI) are passed strictly in memory to `pypdf`/`PyPDF2`, cleared immediately after upload, capped at 256 characters, scrubbed from error/warning messages, and never written to SQLite, Flask sessions, logs, or responses.

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 1.2.x   | Yes       |
| 1.1.x   | Security fixes only |
| 1.0.x   | Security fixes only |

## Reporting a Vulnerability

Please do not open public issues for security vulnerabilities. Report issues privately via GitHub Security Advisories on `ayushagarwal-code/SubGuard` with reproduction steps and expected vs. actual behavior.

## Local data protection

The live local database and attachments are not encrypted by this update. Use OS device/full-disk encryption and OS account access controls for sensitive data; private file permissions are defense in depth, not an encryption or secure-erasure guarantee. No cloud service or automatic data migration is introduced.
