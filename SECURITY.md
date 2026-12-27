# Security Policy

## Threat Model & Local-First Controls

SubGuard is designed to run strictly offline on your own computer:

- **Loopback-only binding:** The web server refuses non-loopback hosts and defaults to `127.0.0.1:5064`.
- **DNS-rebinding mitigation:** Incoming requests must match an explicit `Host` allowlist.
- **CSRF & origin enforcement:** All mutating routes (`POST`, `PUT`, `PATCH`, `DELETE`) require a per-session token compared with `hmac.compare_digest` plus same-origin checks.
- **Strict Content Security Policy:** `default-src 'self'; script-src 'self'; style-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'` — zero `'unsafe-inline'`.
- **DOM XSS prevention:** Frontend builds all elements via `document.createElement` and `textContent` (zero `innerHTML`).
- **Cookie & framing hardening:** Session cookies set `HttpOnly` and `SameSite=Strict`; responses set `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, and `Cache-Control: no-store`.
- **SQLite hardening:** `PRAGMA trusted_schema=OFF`, `PRAGMA foreign_keys=ON`, `PRAGMA journal_mode=WAL`, and strictly parameterized queries.
- **CSV formula injection protection:** Exported CSV cells beginning with `=`, `+`, `-`, `@`, `\t`, or `\r` (including after leading spaces) are prefixed with a single quote `'`.
- **Upload guardrails:** Extensions are allowlisted (`.csv`, `.tsv`, `.txt`, `.pdf`) and uploads are capped at 16 MB.

## Supported Versions

| Version | Supported |
| ------- | --------- |
| 1.0.x   | Yes       |

## Reporting a Vulnerability

Please do not open public issues for security vulnerabilities. Report issues privately via GitHub Security Advisories on `ayush28327/SubGuard` with reproduction steps and expected vs. actual behavior.
