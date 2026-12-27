"""Rule-based merchant categorization with user custom overrides."""

from __future__ import annotations

import re
from typing import Iterable, Mapping

DEFAULT_CATEGORIES: tuple[str, ...] = (
    "Food & Dining",
    "Subscriptions",
    "Shopping",
    "Bills & Utilities",
    "Travel & Transport",
    "Health",
    "Entertainment",
    "Transfers",
    "Income",
    "Other",
)

# Ordered intentionally so more specific categories (Subscriptions, Food, Health)
# take precedence over generic merchants (e.g., Amazon Prime vs Amazon).
_CATEGORY_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Subscriptions",
        (
            "netflix",
            "spotify",
            "amazon prime",
            "prime video",
            "disney+",
            "disney plus",
            "hotstar",
            "hulu",
            "youtube premium",
            "yt premium",
            "icloud",
            "google one",
            "dropbox",
            "notion",
            "github",
            "openai",
            "chatgpt",
            "claude",
            "anthropic",
            "adobe",
            "figma",
            "microsoft 365",
            "office 365",
            "cloudvault",
            "domainhost",
            "substack",
            "patreon",
            "gympulse",
            "planet fitness",
            "audible",
            "kindle unlimited",
            "linkedin premium",
            "slack",
            "zoom.us",
            "apple.com/bill",
            "apple one",
            "crunchyroll",
            "nordvpn",
            "proton",
            "1password",
            "bitwarden",
            "medium membership",
            "canva pro",
            "cursor",
            "playstation plus",
            "xbox game pass",
            "subscription",
            "autopay",
            "membership",
        ),
    ),
    (
        "Transfers",
        (
            "self transfer",
            "transfer to",
            "transfer from",
            "sent to",
            "p2p transfer",
            "wallet topup",
            "wallet load",
            "atm withdrawal",
            "cash withdrawal",
            "venmo",
            "zelle",
            "cash app",
            "neft",
            "rtgs",
            "imps",
            "savings sweep",
            "mutual fund",
            "sip ",
        ),
    ),
    (
        "Bills & Utilities",
        (
            "electricity",
            "electric bill",
            "bescom",
            "tata power",
            "adani power",
            "power grid",
            "water bill",
            "gas bill",
            "piped gas",
            "broadband",
            "act fibernet",
            "jiofiber",
            "airtel",
            "jio ",
            "vodafone",
            "verizon",
            "at&t",
            "t-mobile",
            "comcast",
            "xfinity",
            "fiber",
            "internet",
            "mobile recharge",
            "postpaid",
            "insurance",
            "rent ",
            "house rent",
            "landlord",
            "maintenance",
            "municipal",
            "property tax",
            "loan emi",
            "credit card bill",
            "utility",
            "utilities",
        ),
    ),
    (
        "Travel & Transport",
        (
            "uber",
            "lyft",
            "ola cabs",
            "ola ",
            "rapido",
            "quickride",
            "metro rail",
            "namma metro",
            "irctc",
            "railway",
            "amtrak",
            "indigo",
            "air india",
            "vistara",
            "delta air",
            "united air",
            "emirates",
            "flight",
            "airline",
            "booking.com",
            "airbnb",
            "hotel",
            "makemytrip",
            "expedia",
            "shell oil",
            "fuel",
            "petrol",
            "diesel",
            "gas station",
            "indian oil",
            "hpcl",
            "bpcl",
            "parking",
            "fastag",
            "toll plaza",
        ),
    ),
    (
        "Health",
        (
            "pharmacy",
            "apollo",
            "1mg",
            "pharmeasy",
            "medplus",
            "cvs",
            "walgreens",
            "clinic",
            "hospital",
            "doctor",
            "dental",
            "dentist",
            "diagnostic",
            "pathology",
            "optician",
            "medicine",
            "health",
            "wellness",
            "therapy",
            "gym ",
            "fitness",
            "cult.fit",
        ),
    ),
    (
        "Food & Dining",
        (
            "swiggy",
            "zomato",
            "ubereats",
            "uber eats",
            "doordash",
            "deliveroo",
            "grubhub",
            "starbucks",
            "bluetoken",
            "blue token",
            "coffee",
            "cafe",
            "bakery",
            "pizza",
            "burger",
            "domino",
            "kfc",
            "mcdonald",
            "subway",
            "chipotle",
            "restaurant",
            "dining",
            "bistro",
            "kitchen",
            "eatery",
            "chai",
            "blinkit",
            "instamart",
            "zepto",
            "bigbasket",
            "grocery",
            "groceries",
            "supermarket",
            "trader joe",
            "whole foods",
            "tesco",
            "sainsbury",
            "freshmart",
        ),
    ),
    (
        "Entertainment",
        (
            "cinema",
            "pvr",
            "inox",
            "movie",
            "bookmyshow",
            "ticketmaster",
            "steam ",
            "steamgames",
            "playstation",
            "nintendo",
            "concert",
            "eventbrite",
            "bowling",
            "arcade",
            "amc theatre",
            "odeon",
        ),
    ),
    (
        "Shopping",
        (
            "amazon",
            "amzn",
            "flipkart",
            "myntra",
            "ajio",
            "target",
            "walmart",
            "bestbuy",
            "best buy",
            "ikea",
            "zara",
            "h&m",
            "nike",
            "adidas",
            "uniqlo",
            "apple store",
            "ebay",
            "etsy",
            "shopify",
            "decathlon",
            "nykaa",
            "mall",
            "retail",
            "gadget",
        ),
    ),
    (
        "Income",
        (
            "salary",
            "payroll",
            "dividend",
            "interest credit",
            "interest paid",
            "cashback",
            "refund",
            "reimbursement",
            "bonus",
            "stipend",
        ),
    ),
)

_CREDIT_TRANSFER_KEYWORDS = ("self transfer", "transfer from", "wallet refund", "own account")


def is_valid_category(category: str) -> bool:
    """Check whether a category name belongs to the supported list."""
    return category in DEFAULT_CATEGORIES


def _matches_keyword(haystack: str, keyword: str) -> bool:
    kw = keyword.strip().lower()
    if not kw:
        return False
    if " " in kw or "." in kw or "+" in kw or "/" in kw or "&" in kw:
        return kw in haystack
    # Short tokens use word boundaries so "ola" does not match "chocolate".
    if len(kw) <= 4:
        return re.search(rf"(?<![a-z0-9]){re.escape(kw)}(?![a-z0-9])", haystack) is not None
    return kw in haystack


def categorize_transaction(
    merchant: str,
    description: str,
    direction: str,
    custom_rules: Iterable[Mapping[str, str]] | None = None,
) -> str:
    """Classify a transaction using user custom rules first, then built-in rules."""
    merchant_lc = (merchant or "").strip().lower()
    desc_lc = (description or "").strip().lower()
    combined = f"{merchant_lc} {desc_lc}".strip()

    if custom_rules:
        rules_list = list(custom_rules)
        # Exact merchant match rules take highest priority.
        for rule in rules_list:
            pattern = str(rule.get("merchant_pattern", "")).strip().lower()
            category = str(rule.get("category", "")).strip()
            match_type = str(rule.get("match_type", "exact")).strip().lower()
            if not pattern or not is_valid_category(category):
                continue
            if match_type == "exact" and merchant_lc == pattern:
                return category
        # Contains rules ordered longest-pattern-first so specific overrides win.
        contains_rules = sorted(
            (
                r
                for r in rules_list
                if str(r.get("match_type", "exact")).strip().lower() == "contains"
            ),
            key=lambda r: len(str(r.get("merchant_pattern", ""))),
            reverse=True,
        )
        for rule in contains_rules:
            pattern = str(rule.get("merchant_pattern", "")).strip().lower()
            category = str(rule.get("category", "")).strip()
            if pattern and is_valid_category(category) and pattern in combined:
                return category

    if direction == "credit":
        if any(kw in combined for kw in _CREDIT_TRANSFER_KEYWORDS):
            return "Transfers"
        return "Income"

    for category, keywords in _CATEGORY_KEYWORDS:
        if category == "Income":
            continue
        if any(_matches_keyword(combined, kw) for kw in keywords):
            return category

    return "Other"
