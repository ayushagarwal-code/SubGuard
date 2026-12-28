"""Auto-detecting CSV/PDF bank & UPI statement parser and merchant normalizer."""

from __future__ import annotations

import csv
import datetime as dt
import io
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Sequence

from .money import (
    CURRENCY_SYMBOL_TO_CODE,
    SUPPORTED_CURRENCIES,
    detect_currency_from_text,
    normalize_currency_code,
    parse_amount_to_minor,
)

# Prefer pypdf; gracefully fall back to PyPDF2 when pypdf is unavailable.
try:
    from pypdf import PdfReader as _PdfReader

    PDF_BACKEND: str | None = "pypdf"
except ImportError:
    try:
        from PyPDF2 import PdfReader as _PdfReader

        PDF_BACKEND = "PyPDF2"
    except ImportError:
        _PdfReader = None
        PDF_BACKEND = None


@dataclass(frozen=True)
class TransactionDraft:
    """Normalized parsed transaction ready for deduplication and persistence."""

    txn_date: str  # ISO YYYY-MM-DD
    description: str
    merchant: str
    amount_minor: int
    direction: str  # "debit" | "credit"
    currency: str
    source_line: int = 0
    reference: str = ""
    account_label: str = ""
    is_reimbursable: bool = False


class PdfPasswordRequiredError(ValueError):
    """Raised when an encrypted PDF requires a user password."""


class PdfPasswordError(ValueError):
    """Raised when the supplied PDF password fails decryption."""


MAX_PDF_PASSWORD_LENGTH = 256


def _scrub_secret(text: str, secret: str | None) -> str:
    """Remove any accidental occurrence of a transient password from error/warning text."""
    if not text or not secret:
        return text
    return text.replace(secret, "[REDACTED]")


def _is_unsupported_encryption_error(exc: Exception) -> bool:
    if isinstance(exc, NotImplementedError):
        return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "only algorithm",
            "unsupported",
            "cryptography",
            "aes",
            "unknown filter",
            "security handler",
            "dependency",
        )
    )


@dataclass
class ParseResult:
    """Structured result returned by CSV and PDF statement parsers."""

    transactions: list[TransactionDraft] = field(default_factory=list)
    detected_currency: str = "INR"
    detected_delimiter: str = ","
    detected_encoding: str = "utf-8"
    skipped_rows: int = 0
    warnings: list[str] = field(default_factory=list)
    file_type: str = "csv"


_HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "date": (
        "date",
        "txn date",
        "transaction date",
        "value date",
        "posting date",
        "trans date",
        "txndate",
        "booking date",
        "settlement date",
    ),
    "description": (
        "description",
        "narration",
        "particulars",
        "merchant",
        "details",
        "transaction details",
        "memo",
        "payee",
        "counterparty",
        "remarks",
        "title",
        "name",
    ),
    "debit": (
        "debit",
        "withdrawal",
        "withdrawal amt",
        "withdrawal amount",
        "debit amount",
        "debit amt",
        "dr",
        "dr amount",
        "outflow",
        "paid out",
        "spent",
        "charge",
    ),
    "credit": (
        "credit",
        "deposit",
        "deposit amt",
        "deposit amount",
        "credit amount",
        "credit amt",
        "cr",
        "cr amount",
        "inflow",
        "paid in",
        "received",
    ),
    "amount": (
        "amount",
        "amt",
        "transaction amount",
        "txn amount",
        "value",
        "net amount",
        "total",
        "bill amount",
    ),
    "direction": (
        "type",
        "dr/cr",
        "cr/dr",
        "direction",
        "txn type",
        "transaction type",
        "indicator",
        "debit/credit",
    ),
    "currency": ("currency", "ccy", "curr"),
    "reference": (
        "ref",
        "reference",
        "utr",
        "chq/ref no",
        "ref no",
        "cheque no",
        "transaction id",
        "txn id",
        "order id",
    ),
}

_SUMMARY_SKIP_RE = re.compile(
    r"^(?:opening balance|closing balance|total|grand total|subtotal|brought forward|carried forward|statement summary)\b",
    re.IGNORECASE,
)

# Canonical merchant cleanup patterns applied after unwrapping payment rails.
_CANONICAL_MERCHANTS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bnetflix\b", re.IGNORECASE), "Netflix"),
    (re.compile(r"\bspotify\b", re.IGNORECASE), "Spotify"),
    (re.compile(r"\bamazon\s+prime\b|\bprime\s+video\b", re.IGNORECASE), "Amazon Prime"),
    (re.compile(r"\bamzn\b|\bamazon(?:\.in|\.com|\.co\.uk)?\b", re.IGNORECASE), "Amazon"),
    (re.compile(r"\bswiggy\s*\*?\s*instamart\b", re.IGNORECASE), "Swiggy Instamart"),
    (re.compile(r"\bswiggy\b", re.IGNORECASE), "Swiggy"),
    (re.compile(r"\bzomato\b", re.IGNORECASE), "Zomato"),
    (re.compile(r"\bopenai\b|\bchatgpt\b", re.IGNORECASE), "ChatGPT Plus"),
    (re.compile(r"\banthropic\b|\bclaude\b", re.IGNORECASE), "Claude"),
    (re.compile(r"\byoutube\s+premium\b|\byt\s+premium\b", re.IGNORECASE), "YouTube Premium"),
    (re.compile(r"\bdisney\+?\s*hotstar\b|\bhotstar\b", re.IGNORECASE), "Disney+ Hotstar"),
    (re.compile(r"\bdisney\+?\b", re.IGNORECASE), "Disney+"),
    (re.compile(r"\bicloud\b", re.IGNORECASE), "iCloud Storage"),
    (re.compile(r"\bgoogle\s+one\b", re.IGNORECASE), "Google One"),
    (re.compile(r"\bgoogle\s*\*?\s*cloud\b", re.IGNORECASE), "Google Cloud"),
    (re.compile(r"\bapple\.com/bill\b", re.IGNORECASE), "Apple"),
    (re.compile(r"\bgithub\b", re.IGNORECASE), "GitHub"),
    (re.compile(r"\badobe\b", re.IGNORECASE), "Adobe"),
    (re.compile(r"\bdropbox\b", re.IGNORECASE), "Dropbox"),
    (re.compile(r"\bnotion\b", re.IGNORECASE), "Notion"),
    (re.compile(r"\bfigma\b", re.IGNORECASE), "Figma"),
    (re.compile(r"\bcloudvault\b", re.IGNORECASE), "CloudVault Pro"),
    (re.compile(r"\bdomainhost\b", re.IGNORECASE), "DomainHost Pro"),
    (re.compile(r"\bgympulse\b", re.IGNORECASE), "GymPulse Fitness"),
    (re.compile(r"\bstarbucks\b", re.IGNORECASE), "Starbucks"),
    (re.compile(r"\bbluetoken\b|\bblue\s+token\b", re.IGNORECASE), "BlueToken Coffee"),
    (re.compile(r"\bquickride\b|\bquick\s+ride\b", re.IGNORECASE), "QuickRide Cab"),
    (re.compile(r"\buber\s*eats\b", re.IGNORECASE), "Uber Eats"),
    (re.compile(r"\buber\b", re.IGNORECASE), "Uber"),
    (re.compile(r"\blyft\b", re.IGNORECASE), "Lyft"),
    (re.compile(r"\bairbnb\b", re.IGNORECASE), "Airbnb"),
    (re.compile(r"\bdoordash\b", re.IGNORECASE), "DoorDash"),
    (re.compile(r"\bflipkart\b", re.IGNORECASE), "Flipkart"),
    (re.compile(r"\bmyntra\b", re.IGNORECASE), "Myntra"),
    (re.compile(r"\bblinkit\b", re.IGNORECASE), "Blinkit"),
    (re.compile(r"\bzepto\b", re.IGNORECASE), "Zepto"),
    (re.compile(r"\bbigbasket\b", re.IGNORECASE), "BigBasket"),
    (re.compile(r"\bairtel\b", re.IGNORECASE), "Airtel"),
    (re.compile(r"\bjiofiber\b", re.IGNORECASE), "JioFiber"),
    (re.compile(r"\bsteamgames\b|\bsteam\s+purchase\b", re.IGNORECASE), "Steam"),
    (re.compile(r"\bapollo\s+pharmacy\b", re.IGNORECASE), "Apollo Pharmacy"),
    (re.compile(r"\bacme\s+tech\s+payroll\b", re.IGNORECASE), "Acme Tech Payroll"),
)

_ACRONYMS = {"AWS", "ATM", "UPI", "EMI", "OTT", "ISP", "LLC", "INC", "PRO", "VPN", "TV", "AC", "EV"}
_UPI_SEGMENT_NOISE = {
    "upi",
    "dr",
    "cr",
    "p2m",
    "p2a",
    "p2p",
    "pay",
    "autopay",
    "mandate",
    "order",
    "payment",
    "bill",
    "txn",
    "ref",
    "na",
    "inr",
    "imps",
    "neft",
    "rtgs",
    "nach",
    "ecs",
    "ach",
    "pos",
}
_BANK_CODE_RE = re.compile(r"^[a-z]{4}0?[a-z0-9]{0,7}$", re.IGNORECASE)
_PREFIX_NOISE_RE = re.compile(
    r"^(?:POS\s+\S+|PURCHASE\s+AT|CARD\s+(?:TXN|PURCHASE)|ACH\s+(?:DR|CR)|"
    r"NACH\s*/|ECS\s*/|AUTOPAY\s*[-/:]?|SI\s*[-/:]|IMPS\s*[-/:]|NEFT\s*[-/:]|RTGS\s*[-/:])\s*",
    re.IGNORECASE,
)

_MONTH_MAP = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}


def _smart_title(text: str) -> str:
    words: list[str] = []
    for token in text.split():
        upper = token.upper()
        if upper in _ACRONYMS:
            words.append(upper)
        elif token.isupper() or token.islower():
            words.append(token.capitalize())
        else:
            words.append(token)
    return " ".join(words)


def _extract_upi_merchant(raw: str) -> str | None:
    if not re.match(r"^\s*upi\s*[/\-]", raw, re.IGNORECASE):
        return None
    parts = [p.strip() for p in re.split(r"[/\-|]", raw) if p.strip()]
    candidates: list[str] = []
    for part in parts[1:]:
        low = part.lower()
        if low in _UPI_SEGMENT_NOISE:
            continue
        if "@" in part:
            continue
        if re.fullmatch(r"[\d\s*#]+", part):
            continue
        if re.fullmatch(r"[A-Z0-9]{10,}", part) and any(ch.isdigit() for ch in part):
            continue
        # Skip 4-letter bank routing codes like YESB, AXIS, SBIN, HDFC when followed by more info.
        if re.fullmatch(r"[A-Z]{4}", part):
            continue
        if len(part) >= 2 and re.search(r"[A-Za-z]", part):
            candidates.append(part)
    return candidates[0] if candidates else None


def normalize_merchant(raw: str) -> str:
    """Clean raw bank/UPI narration into a concise, human-readable merchant name."""
    cleaned = re.sub(r"\s+", " ", (raw or "").strip())
    if not cleaned:
        return "Unknown"

    # Keep Refund distinction explicit so refunds do not mimic recurring charges.
    is_refund = bool(re.search(r"\brefund\b", cleaned, re.IGNORECASE))

    # First check canonical brand patterns across the full narration.
    for pattern, canonical in _CANONICAL_MERCHANTS:
        if pattern.search(cleaned):
            if is_refund and "refund" not in canonical.lower():
                return f"{canonical} Refund"
            return canonical

    upi_candidate = _extract_upi_merchant(cleaned)
    working = upi_candidate if upi_candidate else cleaned

    # Strip rail/card prefixes iteratively.
    for _ in range(3):
        updated = _PREFIX_NOISE_RE.sub("", working).strip()
        if updated == working:
            break
        working = updated

    # Remove emails/UPI handles, trailing asterisk order codes, hashtags, long IDs.
    working = re.sub(r"\b\S+@\S+\b", " ", working)
    working = re.sub(r"\*[A-Za-z0-9]{3,}\b", " ", working)
    working = re.sub(r"#\d+\b", " ", working)
    working = re.sub(r"\b\d{5,}\b", " ", working)
    working = re.sub(r"\b(?:IN|IND|USA|UK|SGP|MKT|MKTP)\b", " ", working)
    working = re.sub(r"[*_|/]+", " ", working)
    working = re.sub(r"\s+[-–]\s*$", "", working)
    working = re.sub(r"^[-–:\s]+|[-–:\s]+$", "", working)
    working = re.sub(r"\s+", " ", working).strip()

    if not working or (len(working) <= 2 and not working.isalpha()):
        working = cleaned[:40].strip()

    # Keep at most 4 words for clean dashboard readability.
    words = working.split()
    if len(words) > 4:
        working = " ".join(words[:4])

    result = _smart_title(working)[:80].strip()
    return result or "Unknown"


def decode_bytes(data: bytes) -> tuple[str, str]:
    """Decode raw statement bytes trying UTF-8+BOM, UTF-8, CP1252, and Latin-1."""
    for encoding in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return data.decode(encoding), encoding
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1", errors="replace"), "latin-1"


def _detect_delimiter(text: str) -> str:
    sample_lines = [ln for ln in text.splitlines() if ln.strip()][:25]
    if not sample_lines:
        return ","
    candidates = (",", ";", "\t", "|")
    best_delim = ","
    best_score = -1.0
    for delim in candidates:
        counts = [ln.count(delim) for ln in sample_lines]
        nonzero = [c for c in counts if c > 0]
        if not nonzero:
            continue
        # Favor delimiters that appear consistently across lines with high average count.
        modal_count = max(set(nonzero), key=nonzero.count)
        consistency = nonzero.count(modal_count)
        score = consistency * 10 + modal_count
        if score > best_score:
            best_score = score
            best_delim = delim
    if best_score > 0:
        return best_delim
    try:
        dialect = csv.Sniffer().sniff("\n".join(sample_lines), delimiters=",;\t|")
        return dialect.delimiter
    except csv.Error:
        return ","


def _normalize_header_token(header: str) -> str:
    cleaned = header.replace("\ufeff", "").strip().lower()
    # Remove trailing currency hints in parentheses like "Amount (INR)" or "Debit (₹)".
    cleaned = re.sub(r"\([^)]*\)", "", cleaned)
    cleaned = re.sub(r"[₹$€£]", "", cleaned)
    cleaned = re.sub(r"[_\-]+", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _map_headers(row: Sequence[str]) -> dict[str, int]:
    mapping: dict[str, int] = {}
    normalized = [_normalize_header_token(cell) for cell in row]
    for field_name, aliases in _HEADER_ALIASES.items():
        if field_name in mapping:
            continue
        for idx, token in enumerate(normalized):
            if idx in mapping.values():
                continue
            if token in aliases:
                mapping[field_name] = idx
                break
    # Secondary substring pass for verbose headers like "Transaction Narration Details".
    for field_name in ("date", "description", "debit", "credit", "amount", "direction"):
        if field_name in mapping:
            continue
        for idx, token in enumerate(normalized):
            if not token or idx in mapping.values():
                continue
            if any(re.search(rf"\b{re.escape(alias)}\b", token) for alias in _HEADER_ALIASES[field_name]):
                mapping[field_name] = idx
                break
    return mapping


def parse_date(raw: str, month_first: bool = False) -> str | None:
    """Parse common bank statement date formats into ISO YYYY-MM-DD."""
    text = (raw or "").strip()
    if not text:
        return None
    # Strip trailing time component if present (e.g. "2026-12-01 14:22:00").
    text = re.sub(r"[T\s]+\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AP]M)?$", "", text, flags=re.IGNORECASE).strip()

    # ISO YYYY-MM-DD or YYYY/MM/DD
    m = re.fullmatch(r"(\d{4})[/\-.](\d{1,2})[/\-.](\d{1,2})", text)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        try:
            return dt.date(year, month, day).isoformat()
        except ValueError:
            return None

    # DD-MMM-YYYY / DD MMM YYYY / DD-MMM-YY
    m = re.fullmatch(r"(\d{1,2})[\s/\-.]([A-Za-z]{3,4})[\s/\-.,]+(\d{2,4})", text)
    if m:
        day = int(m.group(1))
        month = _MONTH_MAP.get(m.group(2).lower())
        year = int(m.group(3))
        if year < 100:
            year += 2000 if year <= 79 else 1900
        if month:
            try:
                return dt.date(year, month, day).isoformat()
            except ValueError:
                return None

    # MMM DD, YYYY
    m = re.fullmatch(r"([A-Za-z]{3,4})[\s\-]+(\d{1,2}),?\s+(\d{2,4})", text)
    if m:
        month = _MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        year = int(m.group(3))
        if year < 100:
            year += 2000 if year <= 79 else 1900
        if month:
            try:
                return dt.date(year, month, day).isoformat()
            except ValueError:
                return None

    # Numeric DD/MM/YYYY or MM/DD/YYYY (default day-first unless disambiguated).
    m = re.fullmatch(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", text)
    if m:
        p1, p2, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000 if year <= 79 else 1900
        if month_first:
            month, day = p1, p2
            if month > 12 and day <= 12:
                day, month = p1, p2
        else:
            day, month = p1, p2
            if month > 12 and day <= 12:
                month, day = p1, p2
        try:
            return dt.date(year, month, day).isoformat()
        except ValueError:
            return None

    return None


def _detect_month_first(date_strings: Sequence[str]) -> bool:
    for raw in date_strings:
        text = re.sub(r"[T\s]+\d{1,2}:\d{2}.*$", "", (raw or "").strip())
        m = re.fullmatch(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{2,4})", text)
        if not m:
            continue
        p1, p2 = int(m.group(1)), int(m.group(2))
        if p2 > 12 and p1 <= 12:
            return True
        if p1 > 12 and p2 <= 12:
            return False
    return False


def _parse_direction_token(raw: str) -> str | None:
    token = (raw or "").strip().lower()
    if not token:
        return None
    if token in {"dr", "dr.", "debit", "withdrawal", "expense", "out", "outflow", "d", "paid", "spend"}:
        return "debit"
    if token in {"cr", "cr.", "credit", "deposit", "income", "in", "inflow", "c", "refund", "received"}:
        return "credit"
    if "debit" in token or "withdraw" in token or "expense" in token:
        return "debit"
    if "credit" in token or "deposit" in token or "income" in token:
        return "credit"
    return None


def _cell(row: Sequence[str], idx: int | None) -> str:
    if idx is None or idx >= len(row):
        return ""
    return row[idx].strip()


def parse_csv_bytes(data: bytes, default_currency: str = "INR") -> ParseResult:
    """Parse bank/UPI statement CSV bytes with automatic dialect and schema detection."""
    fallback_curr = normalize_currency_code(default_currency)
    result = ParseResult(detected_currency=fallback_curr, file_type="csv")

    if not data or not data.strip():
        result.warnings.append("Statement file is empty.")
        return result

    text, encoding = decode_bytes(data)
    result.detected_encoding = encoding
    delimiter = _detect_delimiter(text)
    result.detected_delimiter = delimiter

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [row for row in reader if any(cell.strip() for cell in row)]
    if not rows:
        result.warnings.append("No non-empty rows found in CSV.")
        return result

    # Locate the real header row within the first 25 rows (skips bank preamble lines).
    header_idx: int | None = None
    header_map: dict[str, int] = {}
    for idx, row in enumerate(rows[:25]):
        candidate = _map_headers(row)
        has_date = "date" in candidate
        has_money = any(k in candidate for k in ("debit", "credit", "amount"))
        if has_date and has_money:
            header_idx = idx
            header_map = candidate
            break

    if header_idx is None:
        result.warnings.append(
            "Could not auto-detect header columns (need Date + Amount or Debit/Credit)."
        )
        return result

    header_row = rows[header_idx]
    currency_hint_text = " ".join(header_row)
    detected_curr = detect_currency_from_text(currency_hint_text, fallback=fallback_curr)
    curr_counts: dict[str, int] = {}

    data_rows = rows[header_idx + 1 :]
    date_col = header_map["date"]
    month_first = _detect_month_first([_cell(r, date_col) for r in data_rows[:200]])

    has_signed_or_type = "direction" in header_map
    if not has_signed_or_type and "amount" in header_map:
        amt_col = header_map["amount"]
        for r in data_rows[:100]:
            raw_amt = _cell(r, amt_col)
            if not raw_amt:
                continue
            try:
                _, is_neg, hint = parse_amount_to_minor(raw_amt)
                if is_neg or hint is not None:
                    has_signed_or_type = True
                    break
            except ValueError:
                continue

    if "amount" in header_map and "debit" not in header_map and "credit" not in header_map and not has_signed_or_type:
        result.warnings.append(
            "Single unsigned Amount column detected without a Type column; rows were treated as debits."
        )

    for offset, row in enumerate(data_rows, start=header_idx + 2):
        raw_date = _cell(row, header_map.get("date"))
        raw_desc = _cell(row, header_map.get("description"))
        if not raw_date and not raw_desc:
            result.skipped_rows += 1
            continue
        if _SUMMARY_SKIP_RE.match(raw_date) or _SUMMARY_SKIP_RE.match(raw_desc):
            result.skipped_rows += 1
            continue

        iso_date = parse_date(raw_date, month_first=month_first)
        if not iso_date:
            result.skipped_rows += 1
            continue

        # Detect currency per row (explicit column -> symbol -> header -> fallback).
        row_curr_raw = _cell(row, header_map.get("currency"))
        row_curr = detected_curr
        if row_curr_raw:
            row_curr = normalize_currency_code(row_curr_raw, fallback=detected_curr)
        else:
            money_probe = " ".join(
                (
                    _cell(row, header_map.get("debit")),
                    _cell(row, header_map.get("credit")),
                    _cell(row, header_map.get("amount")),
                )
            )
            sym_curr = detect_currency_from_text(money_probe, fallback="")
            if sym_curr:
                row_curr = sym_curr

        amount_minor = 0
        direction = "debit"
        parsed_ok = False

        if "debit" in header_map or "credit" in header_map:
            raw_debit = _cell(row, header_map.get("debit"))
            raw_credit = _cell(row, header_map.get("credit"))
            debit_minor = 0
            credit_minor = 0
            if raw_debit:
                try:
                    debit_minor, _, _ = parse_amount_to_minor(raw_debit)
                except ValueError:
                    debit_minor = 0
            if raw_credit:
                try:
                    credit_minor, _, _ = parse_amount_to_minor(raw_credit)
                except ValueError:
                    credit_minor = 0

            if debit_minor > 0 and credit_minor == 0:
                amount_minor = debit_minor
                direction = "debit"
                parsed_ok = True
            elif credit_minor > 0 and debit_minor == 0:
                amount_minor = credit_minor
                direction = "credit"
                parsed_ok = True
            elif debit_minor > 0 and credit_minor > 0:
                # Rare edge case: both populated on one row; pick larger with warning.
                if debit_minor >= credit_minor:
                    amount_minor, direction = debit_minor, "debit"
                else:
                    amount_minor, direction = credit_minor, "credit"
                parsed_ok = True
                result.warnings.append(f"Row {offset} had both Debit and Credit populated.")
        if not parsed_ok and "amount" in header_map:
            raw_amount = _cell(row, header_map.get("amount"))
            if raw_amount:
                try:
                    amt, is_neg, hint = parse_amount_to_minor(raw_amount)
                except ValueError:
                    amt = 0
                    is_neg = False
                    hint = None
                if amt > 0:
                    amount_minor = amt
                    dir_tok = _parse_direction_token(_cell(row, header_map.get("direction")))
                    if dir_tok:
                        direction = dir_tok
                    elif hint:
                        direction = hint
                    elif is_neg:
                        direction = "debit"
                    elif has_signed_or_type:
                        direction = "credit"
                    else:
                        direction = "debit"
                    parsed_ok = True

        if not parsed_ok or amount_minor <= 0:
            result.skipped_rows += 1
            continue

        clean_desc = re.sub(r"\s+", " ", raw_desc).strip() or "Unnamed Transaction"
        merchant = normalize_merchant(clean_desc)
        ref = _cell(row, header_map.get("reference"))
        curr_counts[row_curr] = curr_counts.get(row_curr, 0) + 1
        result.transactions.append(
            TransactionDraft(
                txn_date=iso_date,
                description=clean_desc,
                merchant=merchant,
                amount_minor=amount_minor,
                direction=direction,
                currency=row_curr,
                source_line=offset,
                reference=ref,
            )
        )

    if curr_counts:
        result.detected_currency = max(curr_counts, key=lambda c: curr_counts[c])
    else:
        result.detected_currency = detected_curr

    return result


# Best-effort line regex for text-based PDF bank statements.
_PDF_DATE_PREFIX_RE = re.compile(
    r"^\s*(?P<date>(?:\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2})|(?:\d{1,2}[\s/\-.][A-Za-z]{3,4}[\s/\-.,]+\d{2,4})|(?:\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}))\s+(?P<rest>.+)$"
)
_PDF_TRAILING_AMOUNT_RE = re.compile(
    r"(?:^|\s)(?P<amt>\(?[+\-−]?[₹$€£]?\s*(?:Rs\.?|INR|USD|EUR|GBP)?\s*[\d,]+(?:\.\d{1,2})?\)?(?:\s*(?:DR|CR|DEBIT|CREDIT)\.?)?)\s*$",
    re.IGNORECASE,
)


def parse_pdf_bytes(
    data: bytes,
    default_currency: str = "INR",
    pdf_password: str | None = None,
) -> ParseResult:
    """Extract transactions from a text-based PDF bank statement (best effort).

    Any supplied pdf_password is used strictly in memory and never stored, logged,
    or echoed in warnings or error messages.
    """
    if _PdfReader is None:
        raise RuntimeError(
            "PDF parsing requires pypdf (or PyPDF2). Install with: pip install pypdf"
        )

    pwd = pdf_password if pdf_password is not None else ""
    if len(pwd) > MAX_PDF_PASSWORD_LENGTH:
        pwd = ""
        raise ValueError(f"PDF password is too long (max {MAX_PDF_PASSWORD_LENGTH} characters).")

    fallback_curr = normalize_currency_code(default_currency)
    result = ParseResult(detected_currency=fallback_curr, detected_delimiter="pdf", file_type="pdf")

    try:
        reader = _PdfReader(io.BytesIO(data))
    except Exception as exc:
        safe_msg = _scrub_secret(str(exc), pwd)
        pwd = ""
        raise ValueError(f"Could not read PDF file: {safe_msg}") from None

    all_lines: list[str] = []
    try:
        if getattr(reader, "is_encrypted", False):
            try:
                if pwd:
                    decrypt_res = reader.decrypt(pwd)
                    if int(decrypt_res) == 0:
                        raise PdfPasswordError(
                            "Incorrect PDF password. Please double-check and try again "
                            "(the password was not saved)."
                        )
                else:
                    decrypt_res = reader.decrypt("")
                    if int(decrypt_res) == 0:
                        raise PdfPasswordRequiredError(
                            "This PDF is password-protected. Enter the PDF password to unlock "
                            "it locally (passwords are never saved)."
                        )
            except (PdfPasswordError, PdfPasswordRequiredError):
                raise
            except Exception as exc:
                if _is_unsupported_encryption_error(exc):
                    raise ValueError(
                        "This PDF uses an unsupported encryption method. "
                        "Export an unlocked PDF or CSV from your bank instead."
                    ) from None
                raise ValueError(
                    "Could not unlock this PDF. Check the password or export an unlocked PDF/CSV."
                ) from None

        try:
            pages = list(reader.pages)
        except Exception as exc:
            if _is_unsupported_encryption_error(exc):
                raise ValueError(
                    "This PDF uses an unsupported encryption method. "
                    "Export an unlocked PDF or CSV from your bank instead."
                ) from None
            if "decrypt" in str(exc).lower():
                raise PdfPasswordRequiredError(
                    "This PDF is password-protected. Enter the PDF password to unlock "
                    "it locally (passwords are never saved)."
                ) from None
            raise ValueError(
                f"Could not read PDF pages: {_scrub_secret(str(exc), pwd)}"
            ) from None

        for page_idx, page in enumerate(pages, start=1):
            try:
                page_text = page.extract_text() or ""
            except Exception as exc:
                if _is_unsupported_encryption_error(exc):
                    raise ValueError(
                        "This PDF uses an unsupported encryption method. "
                        "Export an unlocked PDF or CSV from your bank instead."
                    ) from None
                safe_err = _scrub_secret(str(exc), pwd)
                result.warnings.append(
                    f"Could not extract text from PDF page {page_idx}: {safe_err}"
                )
                continue
            all_lines.extend(page_text.splitlines())
    finally:
        # Drop local reference immediately so the password never lingers.
        pwd = ""
        pdf_password = None

    full_text = "\n".join(all_lines)
    detected_curr = detect_currency_from_text(full_text, fallback=fallback_curr)
    result.detected_currency = detected_curr

    raw_dates: list[str] = []
    for ln in all_lines:
        m = _PDF_DATE_PREFIX_RE.match(ln)
        if m:
            raw_dates.append(m.group("date"))
    month_first = _detect_month_first(raw_dates)

    prev_balance_minor: int | None = None
    for line_no, raw_line in enumerate(all_lines, start=1):
        line = re.sub(r"\s+", " ", raw_line).strip()
        if not line:
            continue
        m = _PDF_DATE_PREFIX_RE.match(line)
        if not m:
            continue
        iso_date = parse_date(m.group("date"), month_first=month_first)
        if not iso_date:
            result.skipped_rows += 1
            continue
        rest = m.group("rest").strip()
        if _SUMMARY_SKIP_RE.match(rest):
            result.skipped_rows += 1
            continue

        # Peel off up to 2 trailing money tokens (txn amount + optional running balance).
        trailing: list[tuple[str, int, bool, str | None]] = []
        working = rest
        for _ in range(2):
            am = _PDF_TRAILING_AMOUNT_RE.search(working)
            if not am:
                break
            token = am.group("amt").strip()
            try:
                minor, is_neg, hint = parse_amount_to_minor(token)
            except ValueError:
                break
            # Avoid eating plain small integers without decimals when balance already found.
            if trailing and "." not in token and "," not in token and len(token) < 4:
                break
            trailing.append((token, minor, is_neg, hint))
            working = working[: am.start()].strip()

        if not trailing:
            result.skipped_rows += 1
            continue

        # trailing[0] is the rightmost column; if 2 tokens exist, trailing[0] is balance.
        if len(trailing) == 2:
            bal_token, bal_minor, bal_neg, _ = trailing[0]
            signed_bal = -bal_minor if bal_neg else bal_minor
            amt_token, amount_minor, amt_neg, amt_hint = trailing[1]
            row_curr = detect_currency_from_text(amt_token + " " + bal_token, fallback=detected_curr)
            if amt_hint:
                direction = amt_hint
            elif amt_neg:
                direction = "debit"
            elif prev_balance_minor is not None:
                direction = "credit" if signed_bal > prev_balance_minor else "debit"
            else:
                direction = "debit"
            prev_balance_minor = signed_bal
        else:
            amt_token, amount_minor, amt_neg, amt_hint = trailing[0]
            row_curr = detect_currency_from_text(amt_token, fallback=detected_curr)
            if amt_hint:
                direction = amt_hint
            elif amt_neg:
                direction = "debit"
            else:
                direction = "debit"

        if amount_minor <= 0:
            result.skipped_rows += 1
            continue

        desc = re.sub(r"\s+", " ", working).strip() or "PDF Statement Entry"
        result.transactions.append(
            TransactionDraft(
                txn_date=iso_date,
                description=desc,
                merchant=normalize_merchant(desc),
                amount_minor=amount_minor,
                direction=direction,
                currency=row_curr,
                source_line=line_no,
            )
        )

    if not result.transactions:
        result.warnings.append(
            "No transaction lines were detected in this PDF. Scanned/image PDFs require OCR; export a CSV from your bank for best accuracy."
        )
    else:
        result.warnings.append(
            f"PDF parsed via {PDF_BACKEND} (best effort). Please double-check debit/credit direction."
        )
    return result


def parse_statement_bytes(
    filename: str,
    data: bytes,
    default_currency: str = "INR",
    pdf_password: str | None = None,
) -> ParseResult:
    """Auto-route CSV/TSV/TXT vs PDF statement bytes by extension or magic header."""
    ext = Path(filename or "").suffix.lower()
    is_pdf = ext == ".pdf" or data.lstrip()[:5] == b"%PDF-"
    if is_pdf:
        return parse_pdf_bytes(
            data, default_currency=default_currency, pdf_password=pdf_password
        )
    return parse_csv_bytes(data, default_currency=default_currency)


def parse_statement_file(
    path: str | Path,
    default_currency: str = "INR",
    pdf_password: str | None = None,
) -> ParseResult:
    """Read and parse a local CSV or PDF bank statement file."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Statement file not found: {file_path}")
    return parse_statement_bytes(
        file_path.name,
        file_path.read_bytes(),
        default_currency=default_currency,
        pdf_password=pdf_password,
    )


def generate_demo_csv(currency: str = "INR") -> str:
    """Generate a 100% fictional 4-month bank/UPI demo statement for user Alex."""
    code = normalize_currency_code(currency)
    # Exact scaled amounts (base INR converted cleanly for realistic fictional numbers).
    presets: dict[str, dict[str, str]] = {
        "INR": {
            "salary": "78500.00",
            "netflix_old": "649.00",
            "netflix_new": "799.00",
            "spotify": "119.00",
            "cloud_old": "249.00",
            "cloud_new": "299.00",
            "chatgpt": "1999.00",
            "gym": "1499.00",
            "icloud": "75.00",
            "domain": "1200.00",
            "coffee_dup": "340.00",
            "cab_dup": "485.00",
            "swiggy_1": "520.00",
            "swiggy_2": "780.50",
            "swiggy_3": "415.00",
            "zomato": "690.00",
            "grocery": "2340.75",
            "rent": "22000.00",
            "electric": "1840.25",
            "fiber": "999.00",
            "amazon_1": "2499.00",
            "amazon_2": "1649.50",
            "amazon_ref": "899.00",
            "pharmacy": "640.00",
            "metro": "450.00",
            "cinema": "720.00",
        },
        "USD": {
            "salary": "4850.00",
            "netflix_old": "15.49",
            "netflix_new": "19.99",
            "spotify": "11.99",
            "cloud_old": "9.99",
            "cloud_new": "12.99",
            "chatgpt": "20.00",
            "gym": "45.00",
            "icloud": "2.99",
            "domain": "36.00",
            "coffee_dup": "6.75",
            "cab_dup": "18.50",
            "swiggy_1": "24.20",
            "swiggy_2": "31.80",
            "swiggy_3": "19.40",
            "zomato": "28.90",
            "grocery": "112.45",
            "rent": "1450.00",
            "electric": "84.30",
            "fiber": "65.00",
            "amazon_1": "79.99",
            "amazon_2": "42.50",
            "amazon_ref": "25.00",
            "pharmacy": "31.20",
            "metro": "33.00",
            "cinema": "29.50",
        },
        "EUR": {
            "salary": "4200.00",
            "netflix_old": "13.99",
            "netflix_new": "17.99",
            "spotify": "10.99",
            "cloud_old": "8.99",
            "cloud_new": "11.99",
            "chatgpt": "22.00",
            "gym": "39.00",
            "icloud": "2.99",
            "domain": "32.00",
            "coffee_dup": "5.60",
            "cab_dup": "16.40",
            "swiggy_1": "21.50",
            "swiggy_2": "29.10",
            "swiggy_3": "17.80",
            "zomato": "24.30",
            "grocery": "98.60",
            "rent": "1280.00",
            "electric": "76.40",
            "fiber": "49.00",
            "amazon_1": "68.90",
            "amazon_2": "37.50",
            "amazon_ref": "21.00",
            "pharmacy": "26.80",
            "metro": "49.00",
            "cinema": "24.00",
        },
        "GBP": {
            "salary": "3650.00",
            "netflix_old": "10.99",
            "netflix_new": "15.99",
            "spotify": "11.99",
            "cloud_old": "7.99",
            "cloud_new": "10.99",
            "chatgpt": "20.00",
            "gym": "34.99",
            "icloud": "2.99",
            "domain": "28.00",
            "coffee_dup": "4.85",
            "cab_dup": "14.20",
            "swiggy_1": "18.40",
            "swiggy_2": "26.30",
            "swiggy_3": "15.90",
            "zomato": "22.10",
            "grocery": "86.50",
            "rent": "1150.00",
            "electric": "69.25",
            "fiber": "38.00",
            "amazon_1": "59.99",
            "amazon_2": "31.75",
            "amazon_ref": "19.99",
            "pharmacy": "21.40",
            "metro": "42.00",
            "cinema": "21.00",
        },
    }
    p = presets[code]
    sym = SUPPORTED_CURRENCIES[code]

    rows: list[tuple[str, str, str, str, str]] = [
        ("Date", "Narration", "Debit", "Credit", "Reference"),
        # --- September 2026 ---
        ("01/09/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", f"{sym}{p['salary']}", "SAL2609"),
        ("02/09/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", f"{sym}{p['rent']}", "", "RNT2609"),
        ("03/09/2026", "UPI/6091002211/NETFLIX/netflix@axis/AutoPay", f"{sym}{p['netflix_old']}", "", "NF2609"),
        ("05/09/2026", "UPI/6091002219/SPOTIFY/spotify@hdfc/AutoPay", f"{sym}{p['spotify']}", "", "SP2609"),
        ("06/09/2026", "CARD TXN CLOUDVAULT PRO HOSTING", f"{sym}{p['cloud_old']}", "", "CV2609"),
        ("07/09/2026", "UPI/6091002240/DOMAINHOST PRO/pay@icici", f"{sym}{p['domain']}", "", "DH2609"),
        ("09/09/2026", "POS 4412XX GYMPULSE FITNESS", f"{sym}{p['gym']}", "", "GM2609"),
        ("10/09/2026", "APPLE.COM/BILL ICLOUD STORAGE", f"{sym}{p['icloud']}", "", "IC2609"),
        ("11/09/2026", "OPENAI *CHATGPT PLUS", f"{sym}{p['chatgpt']}", "", "CG2609"),
        ("14/09/2026", "UPI/6091003001/SWIGGY/swiggy@ybl/Order", f"{sym}{p['swiggy_1']}", "", "SW2609A"),
        ("16/09/2026", "ACT FIBERNET BROADBAND BILL", f"{sym}{p['fiber']}", "", "FB2609"),
        ("18/09/2026", "FRESHMART SUPERMARKET GROCERY", f"{sym}{p['grocery']}", "", "GR2609"),
        ("20/09/2026", "CITY ELECTRICITY UTILITY BILL", f"{sym}{p['electric']}", "", "EL2609"),
        ("24/09/2026", "AMZN MKTP IN*9X2K1 ELECTRONICS", f"{sym}{p['amazon_1']}", "", "AM2609"),
        # --- October 2026 ---
        ("01/10/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", f"{sym}{p['salary']}", "SAL2610"),
        ("02/10/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", f"{sym}{p['rent']}", "", "RNT2610"),
        ("03/10/2026", "UPI/6101004411/NETFLIX/netflix@axis/AutoPay", f"{sym}{p['netflix_old']}", "", "NF2610"),
        ("05/10/2026", "UPI/6101004419/SPOTIFY/spotify@hdfc/AutoPay", f"{sym}{p['spotify']}", "", "SP2610"),
        ("06/10/2026", "CARD TXN CLOUDVAULT PRO HOSTING", f"{sym}{p['cloud_old']}", "", "CV2610"),
        ("09/10/2026", "POS 4412XX GYMPULSE FITNESS", f"{sym}{p['gym']}", "", "GM2610"),
        ("10/10/2026", "APPLE.COM/BILL ICLOUD STORAGE", f"{sym}{p['icloud']}", "", "IC2610"),
        ("11/10/2026", "OPENAI *CHATGPT PLUS", f"{sym}{p['chatgpt']}", "", "CG2610"),
        ("13/10/2026", "UPI/6101005112/ZOMATO/zomato@okaxis/Dinner", f"{sym}{p['zomato']}", "", "ZM2610"),
        ("16/10/2026", "ACT FIBERNET BROADBAND BILL", f"{sym}{p['fiber']}", "", "FB2610"),
        ("19/10/2026", "FRESHMART SUPERMARKET GROCERY", f"{sym}{p['grocery']}", "", "GR2610"),
        ("21/10/2026", "CITY ELECTRICITY UTILITY BILL", f"{sym}{p['electric']}", "", "EL2610"),
        ("23/10/2026", "APOLLO PHARMACY HEALTHCARE", f"{sym}{p['pharmacy']}", "", "PH2610"),
        ("26/10/2026", "PVR CINEMA MOVIE TICKETS", f"{sym}{p['cinema']}", "", "CN2610"),
        # --- November 2026 ---
        ("01/11/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", f"{sym}{p['salary']}", "SAL2611"),
        ("02/11/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", f"{sym}{p['rent']}", "", "RNT2611"),
        ("03/11/2026", "UPI/6111007711/NETFLIX/netflix@axis/AutoPay", f"{sym}{p['netflix_new']}", "", "NF2611"),
        ("05/11/2026", "UPI/6111007719/SPOTIFY/spotify@hdfc/AutoPay", f"{sym}{p['spotify']}", "", "SP2611"),
        ("06/11/2026", "CARD TXN CLOUDVAULT PRO HOSTING", f"{sym}{p['cloud_old']}", "", "CV2611"),
        ("09/11/2026", "POS 4412XX GYMPULSE FITNESS", f"{sym}{p['gym']}", "", "GM2611"),
        ("10/11/2026", "APPLE.COM/BILL ICLOUD STORAGE", f"{sym}{p['icloud']}", "", "IC2611"),
        ("11/11/2026", "OPENAI *CHATGPT PLUS", f"{sym}{p['chatgpt']}", "", "CG2611"),
        # Double-charge 1 day apart (QuickRide Cab)
        ("14/11/2026", "UPI/6111008021/QUICKRIDE CAB/qr@ybl/Ride", f"{sym}{p['cab_dup']}", "", "QR2611A"),
        ("15/11/2026", "UPI/6111008098/QUICKRIDE CAB/qr@ybl/Ride", f"{sym}{p['cab_dup']}", "", "QR2611B"),
        ("16/11/2026", "ACT FIBERNET BROADBAND BILL", f"{sym}{p['fiber']}", "", "FB2611"),
        ("18/11/2026", "METRO RAIL COMMUTE PASS", f"{sym}{p['metro']}", "", "MT2611"),
        ("20/11/2026", "CITY ELECTRICITY UTILITY BILL", f"{sym}{p['electric']}", "", "EL2611"),
        ("22/11/2026", "AMZN MKTP IN*4P8Q9 HOME GOODS", f"{sym}{p['amazon_2']}", "", "AM2611"),
        ("25/11/2026", "AMAZON REFUND ORDER #4P8Q9", "", f"{sym}{p['amazon_ref']}", "RF2611"),
        ("27/11/2026", "UPI/6111009911/SWIGGY/swiggy@ybl/Lunch", f"{sym}{p['swiggy_2']}", "", "SW2611"),
        # --- December 2026 ---
        ("01/12/2026", "NEFT/ACME TECH PAYROLL/ALEX SALARY", "", f"{sym}{p['salary']}", "SAL2612"),
        ("02/12/2026", "ACH DR/RIVERWOOD APARTMENTS RENT", f"{sym}{p['rent']}", "", "RNT2612"),
        ("03/12/2026", "UPI/6121001111/NETFLIX/netflix@axis/AutoPay", f"{sym}{p['netflix_new']}", "", "NF2612"),
        ("05/12/2026", "UPI/6121001119/SPOTIFY/spotify@hdfc/AutoPay", f"{sym}{p['spotify']}", "", "SP2612"),
        ("06/12/2026", "CARD TXN CLOUDVAULT PRO HOSTING", f"{sym}{p['cloud_new']}", "", "CV2612"),
        ("07/12/2026", "UPI/6121001140/DOMAINHOST PRO/pay@icici", f"{sym}{p['domain']}", "", "DH2612"),
        ("09/12/2026", "POS 4412XX GYMPULSE FITNESS", f"{sym}{p['gym']}", "", "GM2612"),
        ("10/12/2026", "APPLE.COM/BILL ICLOUD STORAGE", f"{sym}{p['icloud']}", "", "IC2612"),
        ("11/12/2026", "OPENAI *CHATGPT PLUS", f"{sym}{p['chatgpt']}", "", "CG2612"),
        # Same-day double charge (BlueToken Coffee)
        ("12/12/2026", "POS 4412XX BLUETOKEN COFFEE", f"{sym}{p['coffee_dup']}", "", "BT2612A"),
        ("12/12/2026", "POS 4412XX BLUETOKEN COFFEE", f"{sym}{p['coffee_dup']}", "", "BT2612B"),
        ("15/12/2026", "UPI/6121002310/SWIGGY/swiggy@ybl/Order", f"{sym}{p['swiggy_3']}", "", "SW2612"),
        ("16/12/2026", "ACT FIBERNET BROADBAND BILL", f"{sym}{p['fiber']}", "", "FB2612"),
        ("18/12/2026", "FRESHMART SUPERMARKET GROCERY", f"{sym}{p['grocery']}", "", "GR2612"),
        ("20/12/2026", "CITY ELECTRICITY UTILITY BILL", f"{sym}{p['electric']}", "", "EL2612"),
        ("21/12/2026", "AMZN MKTP IN*7K3M2 WINTER JACKET", f"{sym}{p['amazon_1']}", "", "AM2612"),
    ]

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerows(rows)
    return buf.getvalue()


def generate_demo_bundle(currency: str = "INR") -> list[tuple[str, list[TransactionDraft]]]:
    """Generate a rich multi-account fictional demo dataset for Alex (v1.1.0).

    Includes:
    - Main Checking (salary, rent, subscriptions w/ 2 price hikes, utilities, self-transfers out)
    - Rewards Credit Card (shopping w/ unusual spend spike, double-charges, client reimbursable)
    - Savings Vault (matching internal self-transfers in from Main Checking)
    """
    code = normalize_currency_code(currency)
    base_csv = generate_demo_csv(code)
    base_parsed = parse_csv_bytes(base_csv.encode("utf-8"), default_currency=code)

    card_merchants = {"Amazon", "Amazon Refund", "BlueToken Coffee", "QuickRide Cab", "Swiggy", "Zomato"}
    checking_drafts: list[TransactionDraft] = []
    card_drafts: list[TransactionDraft] = []
    for d in base_parsed.transactions:
        if d.merchant in card_merchants:
            card_drafts.append(
                TransactionDraft(
                    txn_date=d.txn_date,
                    description=d.description,
                    merchant=d.merchant,
                    amount_minor=d.amount_minor,
                    direction=d.direction,
                    currency=d.currency,
                    source_line=d.source_line,
                    reference=d.reference,
                    account_label="Rewards Credit Card",
                )
            )
        else:
            checking_drafts.append(
                TransactionDraft(
                    txn_date=d.txn_date,
                    description=d.description,
                    merchant=d.merchant,
                    amount_minor=d.amount_minor,
                    direction=d.direction,
                    currency=d.currency,
                    source_line=d.source_line,
                    reference=d.reference,
                    account_label="Main Checking",
                )
            )

    extras: dict[str, dict[str, int]] = {
        "INR": {
            "sweep": 1500000,
            "shop_small_1": 69900,
            "shop_small_2": 84900,
            "shop_spike": 649900,
            "client_flight": 845000,
        },
        "USD": {
            "sweep": 65000,
            "shop_small_1": 2499,
            "shop_small_2": 2999,
            "shop_spike": 24999,
            "client_flight": 38500,
        },
        "EUR": {
            "sweep": 55000,
            "shop_small_1": 2250,
            "shop_small_2": 2790,
            "shop_spike": 21900,
            "client_flight": 32000,
        },
        "GBP": {
            "sweep": 45000,
            "shop_small_1": 1899,
            "shop_small_2": 2350,
            "shop_spike": 18999,
            "client_flight": 27500,
        },
    }
    ex = extras[code]
    savings_drafts: list[TransactionDraft] = []

    for month_str, tag in (("2026-10", "2610"), ("2026-11", "2611"), ("2026-12", "2612")):
        checking_drafts.append(
            TransactionDraft(
                txn_date=f"{month_str}-04",
                description="IMPS/INTERNAL TRANSFER TO SAVINGS VAULT",
                merchant="Savings Vault",
                amount_minor=ex["sweep"],
                direction="debit",
                currency=code,
                reference=f"TRF{tag}A",
                account_label="Main Checking",
            )
        )
        savings_drafts.append(
            TransactionDraft(
                txn_date=f"{month_str}-04",
                description="IMPS/FROM MAIN CHECKING ACCOUNT",
                merchant="Main Checking",
                amount_minor=ex["sweep"],
                direction="credit",
                currency=code,
                reference=f"TRF{tag}B",
                account_label="Savings Vault",
            )
        )

    # Extra Shopping debits so median is grounded and spike (>2.5x median) triggers anomaly alert.
    card_drafts.extend(
        [
            TransactionDraft(
                txn_date="2026-09-29",
                description="FLIPKART RETAIL DESK LAMP",
                merchant="Flipkart",
                amount_minor=ex["shop_small_1"],
                direction="debit",
                currency=code,
                reference="FK2609",
                account_label="Rewards Credit Card",
            ),
            TransactionDraft(
                txn_date="2026-10-17",
                description="MYNTRA APPAREL BASICS",
                merchant="Myntra",
                amount_minor=ex["shop_small_2"],
                direction="debit",
                currency=code,
                reference="MY2610",
                account_label="Rewards Credit Card",
            ),
            TransactionDraft(
                txn_date="2026-12-19",
                description="AMZN MKTP IN*8R5T2 STUDIO HEADPHONES",
                merchant="Amazon",
                amount_minor=ex["shop_spike"],
                direction="debit",
                currency=code,
                reference="AM2612H",
                account_label="Rewards Credit Card",
            ),
            TransactionDraft(
                txn_date="2026-12-14",
                description="INDIGO AIRLINE CLIENT SUMMIT FLIGHT (REIMBURSABLE)",
                merchant="Indigo",
                amount_minor=ex["client_flight"],
                direction="debit",
                currency=code,
                reference="RMB2612",
                account_label="Rewards Credit Card",
                is_reimbursable=True,
            ),
        ]
    )

    return [
        (f"alex-main-checking-{code.lower()}.csv", checking_drafts),
        (f"alex-rewards-card-{code.lower()}.csv", card_drafts),
        (f"alex-savings-vault-{code.lower()}.csv", savings_drafts),
    ]
