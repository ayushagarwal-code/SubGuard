# Contributing to SubGuard

Thank you for helping improve SubGuard!

## Development Setup

1. Fork and clone the repository.
2. Create a virtual environment with Python 3.10 or newer:
   ```bash
   python -m venv .venv
   # Windows: .venv\Scripts\activate
   # macOS/Linux: source .venv/bin/activate
   pip install -e .
   ```
3. Run the unit test suite before submitting changes:
   ```bash
   python -B -m unittest discover -s tests -v
   ```

## Engineering Guidelines

- **Zero binary float for money:** Always use `decimal.Decimal` and integer minor units (`subguard/money.py`).
- **Offline & zero telemetry:** Do not introduce outbound network calls, external CDNs, or remote fonts.
- **Strict browser security:** Keep the CSP free of `'unsafe-inline'`. Avoid inline `style=""` attributes, `element.style.*`, inline `<script>` tags, `on*` handlers, and `innerHTML` / `outerHTML` / `insertAdjacentHTML`.
- **Safe exports:** Sanitize all CSV export cells through `sanitize_csv_cell` / `csv_row_safe`.
- **Fictional test data only:** Never commit real bank statements, personal identifiers, or credentials.

## Pull Request Checklist

- Unit tests cover new parsing, math, or security behavior.
- All tests pass with `python -B -m unittest discover -s tests -v`.
- Documentation matches any CLI or UI changes.
