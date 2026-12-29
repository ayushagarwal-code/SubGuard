"""Exact Decimal and integer minor-unit monetary helpers (zero binary float)."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Iterable

QUANT_2 = Decimal("0.01")
QUANT_1 = Decimal("0.1")
HUNDRED = Decimal("100")

SUPPORTED_CURRENCIES: dict[str, str] = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
}

CURRENCY_LABELS: dict[str, str] = {
    "INR": "₹ INR",
    "USD": "$ USD",
    "EUR": "€ EUR",
    "GBP": "£ GBP",
}

CURRENCY_SYMBOL_TO_CODE: dict[str, str] = {
    "₹": "INR",
    "rs.": "INR",
    "rs": "INR",
    "inr": "INR",
    "$": "USD",
    "us$": "USD",
    "usd": "USD",
    "€": "EUR",
    "eur": "EUR",
    "£": "GBP",
    "gbp": "GBP",
}

_DANGEROUS_CSV_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_DR_SUFFIX_RE = re.compile(r"\b(DR|DEBIT)\.?$", re.IGNORECASE)
_CR_SUFFIX_RE = re.compile(r"\b(CR|CREDIT)\.?$", re.IGNORECASE)
_NUMBER_CORE_RE = re.compile(r"^[+-]?[\d.,]+$")


def normalize_currency_code(raw: str | None, fallback: str = "INR") -> str:
    """Resolve a currency code or symbol to a supported ISO code."""
    if not raw:
        return fallback if fallback in SUPPORTED_CURRENCIES else "INR"
    cleaned = raw.strip()
    upper = cleaned.upper()
    if upper in SUPPORTED_CURRENCIES:
        return upper
    lower = cleaned.lower()
    if lower in CURRENCY_SYMBOL_TO_CODE:
        return CURRENCY_SYMBOL_TO_CODE[lower]
    for symbol, code in CURRENCY_SYMBOL_TO_CODE.items():
        if symbol in lower:
            return code
    return fallback if fallback in SUPPORTED_CURRENCIES else "INR"


def detect_currency_from_text(text: str, fallback: str = "INR") -> str:
    """Detect currency symbol/code inside a header, cell, or PDF page snippet."""
    if not text:
        return fallback
    for sym, code in (("₹", "INR"), ("€", "EUR"), ("£", "GBP"), ("$", "USD")):
        if sym in text:
            return code
    lower = text.lower()
    for token, code in (
        ("inr", "INR"),
        ("rs.", "INR"),
        ("usd", "USD"),
        ("eur", "EUR"),
        ("gbp", "GBP"),
    ):
        if re.search(rf"\b{re.escape(token)}\b" if token.isalpha() else re.escape(token), lower):
            return code
    return fallback


def parse_amount_to_minor(raw: str | Decimal | int) -> tuple[int, bool, str | None]:
    """Parse a monetary string/Decimal/int into (abs_minor_units, is_negative, drcr_hint).

    Uses strictly decimal.Decimal and integer arithmetic — never binary float.
    Handles symbols (₹, $, €, £, Rs.), commas (1,250.50 / 1,00,000.00 / 1.250,50),
    accounting parentheses (125.00), trailing signs (125.00-), and DR/CR suffixes.
    """
    if isinstance(raw, bool):
        raise ValueError("Boolean is not a valid amount")

    if isinstance(raw, int):
        is_neg = raw < 0
        return abs(raw) * 100, is_neg, None

    if isinstance(raw, Decimal):
        if not raw.is_finite():
            raise ValueError(f"Non-finite amount: {raw!r}")
        quantized = raw.quantize(QUANT_2, rounding=ROUND_HALF_UP)
        minor = int((abs(quantized) * HUNDRED).to_integral_exact())
        return minor, quantized < 0, None

    text = str(raw).strip()
    if not text or text in {"-", "--", "N/A", "n/a", "nil", "NIL", "null", "NULL"}:
        raise ValueError(f"Empty or placeholder amount: {raw!r}")

    # Normalize Unicode minus / non-breaking spaces / thin spaces.
    text = text.replace("\u2212", "-").replace("\u2013", "-").replace("\u00a0", "").replace("\u202f", "")
    text = text.strip()

    drcr_hint: str | None = None
    if _DR_SUFFIX_RE.search(text):
        drcr_hint = "debit"
        text = _DR_SUFFIX_RE.sub("", text).strip()
    elif _CR_SUFFIX_RE.search(text):
        drcr_hint = "credit"
        text = _CR_SUFFIX_RE.sub("", text).strip()

    is_negative = False
    if text.startswith("(") and text.endswith(")"):
        is_negative = True
        text = text[1:-1].strip()

    # Strip currency word prefixes (including Rs. and US$) before bare symbols.
    text = re.sub(r"(?<![A-Za-z])(?:US\$|Rs\.?|INR|USD|EUR|GBP)(?![A-Za-z])", "", text, flags=re.IGNORECASE)
    text = re.sub(r"[₹$€£]", "", text)
    text = text.replace(" ", "").strip()

    if not text:
        raise ValueError(f"No numeric value found in {raw!r}")

    if text.endswith("-") and not text.startswith("-"):
        is_negative = True
        text = text[:-1]
    elif text.endswith("+") and not text.startswith("+"):
        text = text[:-1]

    if text.startswith("-"):
        is_negative = True
        text = text[1:]
    elif text.startswith("+"):
        text = text[1:]

    if not _NUMBER_CORE_RE.match(text):
        raise ValueError(f"Unrecognized monetary format: {raw!r}")

    grouping = r"(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})*,\d{3})"
    if "," in text and "." in text:
        whole = text.rsplit("," if text.rfind(",") > text.rfind(".") else ".", 1)[0]
        if not re.fullmatch(r"\d{1,3}(?:\.\d{3})+" if "." in whole else grouping, whole):
            raise ValueError(f"Invalid grouping: {raw!r}")
    elif "," in text and not re.fullmatch(r"\d+,\d{1,2}", text) and not re.fullmatch(grouping, text):
        raise ValueError(f"Invalid grouping: {raw!r}")
    elif text.count(".") > 1 and not re.fullmatch(r"\d{1,3}(?:\.\d{3})+", text):
        raise ValueError(f"Invalid grouping: {raw!r}")

    # Disambiguate decimal vs thousands separator.
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            # European format: 1.250,50
            text = text.replace(".", "").replace(",", ".")
        else:
            # US/IN/UK format: 1,250.50 or 1,00,000.50
            text = text.replace(",", "")
    elif "," in text:
        parts = text.split(",")
        if len(parts) == 2 and len(parts[1]) in (1, 2):
            text = f"{parts[0]}.{parts[1]}"
        else:
            text = text.replace(",", "")
    elif "." in text and text.count(".") > 1:
        text = text.replace(".", "")

    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"Invalid decimal amount: {raw!r}") from exc

    if not dec.is_finite():
        raise ValueError(f"Non-finite amount: {raw!r}")

    quantized = dec.quantize(QUANT_2, rounding=ROUND_HALF_UP)
    minor = int((abs(quantized) * HUNDRED).to_integral_exact())
    if minor == 0:
        is_negative = False
    return minor, is_negative, drcr_hint


def minor_to_decimal(minor: int) -> Decimal:
    """Convert integer minor units (e.g. 12550) to exact Decimal('125.50')."""
    return (Decimal(int(minor)) / HUNDRED).quantize(QUANT_2, rounding=ROUND_HALF_UP)


def decimal_str(minor: int) -> str:
    """Return canonical plain decimal string without grouping (e.g. '1250.50')."""
    return f"{minor_to_decimal(minor):.2f}"


def _group_integer_str(digits: str, indian: bool = False) -> str:
    if len(digits) <= 3:
        return digits
    if not indian:
        parts: list[str] = []
        while digits:
            parts.append(digits[-3:])
            digits = digits[:-3]
        return ",".join(reversed(parts))
    # Indian numbering system: last 3 digits, then pairs.
    tail = digits[-3:]
    head = digits[:-3]
    pairs: list[str] = []
    while head:
        pairs.append(head[-2:])
        head = head[:-2]
    return ",".join(reversed(pairs)) + "," + tail


def format_minor(minor: int, currency_code: str = "INR", signed: bool = False) -> str:
    """Format integer minor units as a human-readable currency string."""
    code = normalize_currency_code(currency_code)
    symbol = SUPPORTED_CURRENCIES[code]
    value = int(minor)
    abs_val = abs(value)
    whole, frac = divmod(abs_val, 100)
    grouped = _group_integer_str(str(whole), indian=(code == "INR"))
    sign = ""
    if value < 0:
        sign = "-"
    elif signed and value > 0:
        sign = "+"
    return f"{sign}{symbol}{grouped}.{frac:02d}"


def allocate_percentages_tenths(values: list[int]) -> list[Decimal]:
    """Compute percentage shares rounded to 0.1% summing strictly to 100.0%.

    Uses Hamilton's largest-remainder method with pure integer arithmetic.
    """
    if not values:
        return []
    safe_values = [max(0, int(v)) for v in values]
    total = sum(safe_values)
    if total == 0:
        return [Decimal("0.0") for _ in safe_values]

    target_units = 1000  # 100.0% in tenths of a percent
    floors: list[int] = []
    remainders: list[tuple[int, int, int]] = []
    for idx, val in enumerate(safe_values):
        scaled = val * target_units
        floor_unit, rem = divmod(scaled, total)
        floors.append(floor_unit)
        remainders.append((rem, val, -idx))

    shortfall = target_units - sum(floors)
    if shortfall > 0:
        order = sorted(range(len(safe_values)), key=lambda i: remainders[i], reverse=True)
        for i in order[:shortfall]:
            floors[i] += 1

    return [(Decimal(u) / Decimal("10")).quantize(QUANT_1) for u in floors]


def pct_decimal(numerator: int, denominator: int) -> Decimal:
    """Exact percentage rounded to 1 decimal place using Decimal arithmetic."""
    if denominator == 0:
        return Decimal("0.0")
    return ((Decimal(int(numerator)) * HUNDRED) / Decimal(int(denominator))).quantize(
        QUANT_1, rounding=ROUND_HALF_UP
    )


def monthly_equivalent_minor(amount_minor: int, cadence: str) -> int:
    """Convert a recurring amount in integer minor units to monthly equivalent."""
    amt = Decimal(int(amount_minor))
    factors = {
        "weekly": Decimal("52") / Decimal("12"),
        "biweekly": Decimal("26") / Decimal("12"),
        "monthly": Decimal("1"),
        "quarterly": Decimal("1") / Decimal("3"),
        "yearly": Decimal("1") / Decimal("12"),
    }
    factor = factors.get(cadence, Decimal("1"))
    return int((amt * factor).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def annual_equivalent_minor(amount_minor: int, cadence: str) -> int:
    """Convert a recurring amount in integer minor units to annual equivalent."""
    amt = Decimal(int(amount_minor))
    multipliers = {
        "weekly": Decimal("52"),
        "biweekly": Decimal("26"),
        "monthly": Decimal("12"),
        "quarterly": Decimal("4"),
        "yearly": Decimal("1"),
    }
    return int((amt * multipliers.get(cadence, Decimal("12"))).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def sanitize_csv_cell(value: object) -> str:
    """Neutralize spreadsheet formula injection (=, +, -, @, \\t, \\r) on CSV cells."""
    if value is None:
        return ""
    text = str(value).replace("\x00", "")
    if not text:
        return ""
    stripped = text.lstrip(" ")
    if text[0] in _DANGEROUS_CSV_PREFIXES or (stripped and stripped[0] in _DANGEROUS_CSV_PREFIXES):
        return "'" + text
    return text


def csv_row_safe(values: Iterable[object]) -> list[str]:
    """Sanitize every cell in a CSV output row."""
    return [sanitize_csv_cell(v) for v in values]
