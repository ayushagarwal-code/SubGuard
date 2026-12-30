"""Financial analytics engine: subscriptions, double-charges, cashflow, and safe exports."""

from __future__ import annotations

import calendar
import csv
import datetime as dt
import io
import json
import re
from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from typing import Mapping, Sequence

from .categorizer import DEFAULT_CATEGORIES
from .money import (
    CURRENCY_LABELS,
    SUPPORTED_CURRENCIES,
    allocate_percentages_tenths,
    annual_equivalent_minor,
    csv_row_safe,
    decimal_str,
    format_minor,
    monthly_equivalent_minor,
    normalize_currency_code,
    pct_decimal,
)
from .store import (
    DEFAULT_ACCOUNT_LABEL,
    SubGuardStore,
    is_self_transfer_narration,
    has_transfer_pair_evidence,
    sanitize_account_label,
)

# (cadence_name, min_gap_days, max_gap_days, expected_step_days)
_CADENCE_WINDOWS: tuple[tuple[str, int, int, int], ...] = (
    ("weekly", 5, 9, 7),
    ("biweekly", 12, 17, 14),
    ("monthly", 24, 37, 30),
    ("quarterly", 80, 105, 91),
    ("yearly", 350, 380, 365),
)

PRICE_HIKE_THRESHOLD = Decimal("1.02")  # Flag latest > previous average by strictly >2%
DUPLICATE_MAX_DAYS = 2  # Within 48 hours
ANOMALY_MULTIPLIER = Decimal("2.5")  # Flag debit > 2.5x category median
ANOMALY_MIN_SAMPLES = 4  # Require >= 4 historical debits in the category
ANNUAL_HINT_SAVINGS_PCT = Decimal("16")  # Typical ~2 months free (~16%) annual billing estimate
TRANSFER_MATCH_MAX_DAYS = 2


def _parse_iso(date_str: str) -> dt.date:
    return dt.date.fromisoformat(date_str)


def _add_months(base: dt.date, months: int) -> dt.date:
    """Advance date by calendar months clamping end-of-month days safely."""
    total_month = (base.month - 1) + months
    year = base.year + total_month // 12
    month = total_month % 12 + 1
    last_day = calendar.monthrange(year, month)[1]
    return dt.date(year, month, min(base.day, last_day))


def _advance_renewal_date(base: dt.date, cadence: str, steps: int = 1) -> dt.date:
    """Advance base date by `steps` billing cycles without end-of-month clamping drift."""
    if cadence == "weekly":
        return base + dt.timedelta(days=7 * steps)
    if cadence == "biweekly":
        return base + dt.timedelta(days=14 * steps)
    if cadence == "monthly":
        return _add_months(base, steps)
    if cadence == "quarterly":
        return _add_months(base, 3 * steps)
    if cadence == "yearly":
        return _add_months(base, 12 * steps)
    return _add_months(base, steps)


def _prev_month_key(month_key: str) -> str:
    year, month = int(month_key[:4]), int(month_key[5:7])
    if month == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{month - 1:02d}"


def detect_internal_transfer_indices(
    transactions: Sequence[Mapping[str, object]],
    max_days: int = TRANSFER_MATCH_MAX_DAYS,
) -> set[int]:
    """Identify indices of internal self-transfers (honoring manual locks).

    Detects:
    - explicit is_transfer=True (persisted or manually locked)
    - self-transfer narration keywords (when not transfer_locked=False)
    - one-to-one exact-amount debit + credit pairs across DIFFERENT accounts within <= 2 days
    """
    flagged: set[int] = set()
    by_amount: dict[tuple[str, int], list[int]] = defaultdict(list)

    for idx, txn in enumerate(transactions):
        if bool(txn.get("transfer_locked", False)):
            if bool(txn.get("is_transfer", False)):
                flagged.add(idx)
            continue
        if is_self_transfer_narration(
            str(txn.get("merchant", "")), str(txn.get("description", ""))
        ):
            flagged.add(idx)
        amt = int(txn.get("amount_minor", 0))
        if amt > 0:
            by_amount[(normalize_currency_code(str(txn.get("currency", "INR"))), amt)].append(idx)

    for _amt, idxs in by_amount.items():
        if len(idxs) < 2:
            continue
        debits = [i for i in idxs if transactions[i].get("direction") == "debit"]
        credits = [i for i in idxs if transactions[i].get("direction") == "credit"]
        if not debits or not credits:
            continue
        pairs: list[tuple[int, int, int]] = []
        # Index by date and corroborating evidence first. A busy ledger with
        # thousands of equal-value independent payments must not compare every
        # debit to every credit before discovering different dates/references.
        by_ref_day: dict[tuple[str, int], list[int]] = defaultdict(list)
        complements_by_day: dict[int, list[int]] = defaultdict(list)
        credit_accounts: dict[int, str] = {}
        credit_dates: dict[int, int] = {}
        for ci in credits:
            credit = transactions[ci]
            try:
                day = _parse_iso(str(credit.get("txn_date", ""))).toordinal()
            except ValueError:
                continue
            credit_dates[ci] = day
            credit_accounts[ci] = sanitize_account_label(str(credit.get("account_label", ""))).lower()
            ref = str(credit.get("reference") or "").strip().casefold()
            if ref:
                by_ref_day[(ref, day)].append(ci)
            if re.search(r"\bfrom\b", str(credit.get("description") or "").casefold()):
                complements_by_day[day].append(ci)
        for di in debits:
            debit = transactions[di]
            dr_acct = sanitize_account_label(str(debit.get("account_label", ""))).lower()
            try:
                dr_day = _parse_iso(str(debit.get("txn_date", ""))).toordinal()
            except ValueError:
                continue
            dr_ref = str(debit.get("reference") or "").strip().casefold()
            complementary = re.search(r"\b(?:move|transfer|sweep)\b", str(debit.get("description") or "").casefold())
            candidates: set[int] = set()
            for day in range(dr_day - max_days, dr_day + max_days + 1):
                if dr_ref:
                    candidates.update(by_ref_day.get((dr_ref, day), ()))
                if complementary:
                    candidates.update(complements_by_day.get(day, ()))
            for ci in candidates:
                if dr_acct == credit_accounts[ci]:
                    continue
                if has_transfer_pair_evidence(debit, transactions[ci]):
                    pairs.append((abs(credit_dates[ci] - dr_day), di, ci))
        pairs.sort()
        used_d: set[int] = set()
        used_c: set[int] = set()
        for _gap, di, ci in pairs:
            if di in used_d or ci in used_c:
                continue
            used_d.add(di)
            used_c.add(ci)
            flagged.add(di)
            flagged.add(ci)

    return flagged


def partition_personal_transactions(
    transactions: Sequence[Mapping[str, object]],
    *,
    include_reimbursable: bool = False,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Split transactions into (personal, transfers, reimbursables).

    Internal self-transfers are always separated so moving own money never double-counts.
    Reimbursable transactions are separated unless include_reimbursable=True.
    """
    transfer_idxs = detect_internal_transfer_indices(transactions)
    personal: list[dict[str, object]] = []
    transfers: list[dict[str, object]] = []
    reimbursables: list[dict[str, object]] = []

    for idx, txn in enumerate(transactions):
        row = dict(txn)
        is_trf = idx in transfer_idxs
        is_rmb = bool(row.get("is_reimbursable", False))
        row["is_transfer"] = is_trf
        row["is_reimbursable"] = is_rmb
        row["account_label"] = sanitize_account_label(str(row.get("account_label", "")))
        if is_trf:
            transfers.append(row)
            continue
        if is_rmb:
            reimbursables.append(row)
            if not include_reimbursable:
                continue
        personal.append(row)

    return personal, transfers, reimbursables


def _int_median(values: Sequence[int]) -> Decimal:
    ordered = sorted(int(v) for v in values)
    n = len(ordered)
    if n == 0:
        return Decimal("0")
    mid = n // 2
    if n % 2 == 1:
        return Decimal(ordered[mid])
    return (Decimal(ordered[mid - 1]) + Decimal(ordered[mid])) / Decimal("2")


def _decimal_median(values: Sequence[int]) -> Decimal:
    return _int_median(values)


def _collapse_near_duplicates(rows: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Collapse same-merchant identical charges <=2 days apart before cadence analysis."""
    collapsed: list[dict[str, object]] = []
    for row in rows:
        item = dict(row)
        cur_date = _parse_iso(str(item["txn_date"]))
        cur_amt = int(item["amount_minor"])
        if collapsed:
            prev_date = _parse_iso(str(collapsed[-1]["txn_date"]))
            prev_amt = int(collapsed[-1]["amount_minor"])
            if (cur_date - prev_date).days <= DUPLICATE_MAX_DAYS and cur_amt == prev_amt:
                continue
        collapsed.append(item)
    return collapsed


def _match_cadence(gaps: Sequence[int]) -> tuple[str, int] | None:
    if not gaps:
        return None
    median_gap = _int_median(gaps)
    for name, min_d, max_d, step_d in _CADENCE_WINDOWS:
        if not (Decimal(min_d) <= median_gap <= Decimal(max_d)):
            continue
        in_window = sum(1 for g in gaps if min_d <= g <= max_d)
        # Require >= 60% of gaps consistent with the detected cadence window.
        if Decimal(in_window) * Decimal("100") >= Decimal(len(gaps)) * Decimal("60"):
            return name, step_d
    return None


def _is_amount_recurring_like(amounts: Sequence[int], category: str) -> bool:
    """Filter out erratic dining/shopping habits while keeping steady or hiked subscriptions."""
    if not amounts:
        return False
    if category == "Subscriptions":
        return True
    min_amt = min(amounts)
    max_amt = max(amounts)
    if min_amt <= 0:
        return False
    # Exact same price at least twice is a strong recurring signal.
    unique_counts = defaultdict(int)
    for a in amounts:
        unique_counts[a] += 1
    if max(unique_counts.values()) >= 2 and Decimal(max_amt) <= Decimal(min_amt) * Decimal("2"):
        return True
    # Allow price hikes up to 65% when deviation from median is tight.
    ratio = Decimal(max_amt) / Decimal(min_amt)
    if ratio > Decimal("1.65"):
        return False
    med = _decimal_median(amounts)
    if med <= 0:
        return False
    close = sum(1 for a in amounts if abs(Decimal(a) - med) <= med * Decimal("0.28"))
    return Decimal(close) * Decimal("100") >= Decimal(len(amounts)) * Decimal("60")


def detect_subscriptions(
    transactions: Sequence[Mapping[str, object]],
    states: Mapping[str, Mapping[str, str]] | None = None,
    currency: str = "INR",
) -> dict[str, object]:
    """Detect recurring debits, cadence, price hikes (>2%), and monthly/annual burn."""
    code = normalize_currency_code(currency)
    transactions = [t for t in transactions if normalize_currency_code(str(t.get("currency", code))) == code]
    state_map = states or {}
    transfer_idxs = detect_internal_transfer_indices(transactions)

    grouped: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for idx, txn in enumerate(transactions):
        if idx in transfer_idxs:
            continue
        if txn.get("direction") != "debit":
            continue
        amt = int(txn.get("amount_minor", 0))
        if amt <= 0:
            continue
        key = str(txn.get("merchant", "")).strip().lower()
        if not key:
            continue
        grouped[key].append(txn)

    items: list[dict[str, object]] = []
    for merchant_key, rows in grouped.items():
        if len(rows) < 2:
            continue
        ordered = sorted(rows, key=lambda r: (str(r["txn_date"]), int(r.get("id", 0))))
        cycles = _collapse_near_duplicates(ordered)
        if len(cycles) < 2:
            continue

        dates = [_parse_iso(str(c["txn_date"])) for c in cycles]
        gaps = [(dates[i] - dates[i - 1]).days for i in range(1, len(dates))]
        meaningful_gaps = [g for g in gaps if g >= 5]
        if not meaningful_gaps:
            continue

        cadence_match = _match_cadence(meaningful_gaps)
        if not cadence_match:
            continue
        cadence, _step_days = cadence_match

        amounts = [int(c["amount_minor"]) for c in cycles]
        latest_cat = str(cycles[-1].get("category", "Other"))
        if not _is_amount_recurring_like(amounts, latest_cat):
            continue

        latest_amt = amounts[-1]
        prev_amounts = amounts[:-1]
        prev_avg_dec = (Decimal(sum(prev_amounts)) / Decimal(len(prev_amounts))).quantize(
            Decimal("1"), rounding=ROUND_HALF_UP
        )
        prev_avg_minor = int(prev_avg_dec)
        # Strict unrounded comparison: latest > previous_avg * 1.02
        exact_prev_avg = Decimal(sum(prev_amounts)) / Decimal(len(prev_amounts))
        price_hike = Decimal(latest_amt) > exact_prev_avg * PRICE_HIKE_THRESHOLD
        price_hike_delta = latest_amt - prev_avg_minor if price_hike else 0
        price_hike_pct = (
            (
                ((Decimal(latest_amt) - exact_prev_avg) * Decimal("100")) / exact_prev_avg
            ).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            if price_hike and exact_prev_avg > 0
            else Decimal("0.0")
        )

        monthly_minor = monthly_equivalent_minor(latest_amt, cadence)
        annual_minor = annual_equivalent_minor(latest_amt, cadence)
        last_date = dates[-1]
        next_date = _advance_renewal_date(last_date, cadence)
        merchant_display = str(cycles[-1].get("merchant", merchant_key))
        state_entry = state_map.get(code.lower() + "|" + merchant_key, state_map.get(merchant_key, {}))
        status = str(state_entry.get("status", "active"))
        note = str(state_entry.get("note", ""))

        items.append(
            {
                "merchant": merchant_display,
                "merchant_key": merchant_key,
                "category": latest_cat,
                "cadence": cadence,
                "cadence_label": cadence.capitalize(),
                "occurrences": len(cycles),
                "latest_amount_minor": latest_amt,
                "latest_amount": decimal_str(latest_amt),
                "latest_amount_fmt": format_minor(latest_amt, code),
                "previous_avg_minor": prev_avg_minor,
                "previous_avg": decimal_str(prev_avg_minor),
                "previous_avg_fmt": format_minor(prev_avg_minor, code),
                "price_hike": price_hike,
                "price_hike_delta_minor": price_hike_delta,
                "price_hike_delta": decimal_str(price_hike_delta),
                "price_hike_delta_fmt": format_minor(price_hike_delta, code, signed=True),
                "price_hike_pct": f"{price_hike_pct:.1f}",
                "monthly_minor": monthly_minor,
                "monthly": decimal_str(monthly_minor),
                "monthly_fmt": format_minor(monthly_minor, code),
                "annual_minor": annual_minor,
                "annual": decimal_str(annual_minor),
                "annual_fmt": format_minor(annual_minor, code),
                "first_date": dates[0].isoformat(),
                "last_date": last_date.isoformat(),
                "next_expected_date": next_date.isoformat(),
                "status": status,
                "note": note,
                "review_suggested": status == "active" and (price_hike or latest_cat == "Subscriptions"),
                "history": [
                    {
                        "date": str(c["txn_date"]),
                        "amount_minor": int(c["amount_minor"]),
                        "amount": decimal_str(int(c["amount_minor"])),
                        "amount_fmt": format_minor(int(c["amount_minor"]), code),
                    }
                    for c in cycles
                ],
            }
        )

    status_rank = {"active": 0, "ignored": 1, "cancelled": 2}
    items.sort(
        key=lambda s: (
            status_rank.get(str(s["status"]), 0),
            0 if s["price_hike"] else 1,
            -int(s["monthly_minor"]),
            str(s["merchant"]).lower(),
        )
    )

    active_items = [s for s in items if s["status"] == "active"]
    total_monthly = sum(int(s["monthly_minor"]) for s in active_items)
    total_annual = sum(int(s["annual_minor"]) for s in active_items)

    return {
        "subscriptions": items,
        "count": len(items),
        "active_count": len(active_items),
        "ignored_count": sum(1 for s in items if s["status"] == "ignored"),
        "cancelled_count": sum(1 for s in items if s["status"] == "cancelled"),
        "price_hike_count": sum(1 for s in active_items if s["price_hike"]),
        "total_monthly_minor": total_monthly,
        "total_monthly": decimal_str(total_monthly),
        "total_monthly_fmt": format_minor(total_monthly, code),
        "total_annual_minor": total_annual,
        "total_annual": decimal_str(total_annual),
        "total_annual_fmt": format_minor(total_annual, code),
    }


def build_upcoming_renewals(
    subscriptions_result: Mapping[str, object],
    currency: str = "INR",
    as_of: dt.date | str | None = None,
    payday_days: int = 14,
) -> dict[str, object]:
    """Project upcoming renewal dates over 30/60/90 days + annual-plan savings hints."""
    code = normalize_currency_code(currency)
    if isinstance(as_of, str) and as_of.strip():
        ref_date = _parse_iso(as_of.strip())
    elif isinstance(as_of, dt.date):
        ref_date = as_of
    else:
        ref_date = dt.date.today()

    end_90 = ref_date + dt.timedelta(days=90)
    max_stale_days = {
        "weekly": 180,
        "biweekly": 240,
        "monthly": 400,
        "quarterly": 480,
        "yearly": 800,
    }

    events: list[dict[str, object]] = []
    annual_hints: list[dict[str, object]] = []
    subs_list = subscriptions_result.get("subscriptions", [])

    for sub in subs_list:
        if sub.get("status") != "active":
            continue
        cadence = str(sub.get("cadence", "monthly"))
        try:
            last_date = _parse_iso(str(sub["last_date"]))
        except Exception:
            continue
        if (ref_date - last_date).days > max_stale_days.get(cadence, 400):
            continue

        amt_minor = int(sub["latest_amount_minor"])
        # Always step from last_date by cycle index so Jan 31 -> Feb 28 -> Mar 31 stays anchored.
        step_idx = 1
        due = _advance_renewal_date(last_date, cadence, steps=step_idx)
        while due < ref_date and step_idx < 80:
            step_idx += 1
            due = _advance_renewal_date(last_date, cadence, steps=step_idx)

        occ_count = 0
        while due <= end_90 and occ_count < 20:
            days_until = (due - ref_date).days
            bucket = "30" if days_until <= 30 else ("60" if days_until <= 60 else "90")
            events.append(
                {
                    "merchant": str(sub["merchant"]),
                    "category": str(sub["category"]),
                    "cadence": cadence,
                    "cadence_label": str(sub["cadence_label"]),
                    "due_date": due.isoformat(),
                    "days_until": days_until,
                    "due_label": "Today" if days_until == 0 else f"In {days_until}d",
                    "due_soon": days_until <= payday_days,
                    "window_bucket": bucket,
                    "amount_minor": amt_minor,
                    "amount": decimal_str(amt_minor),
                    "amount_fmt": format_minor(amt_minor, code),
                    "price_hike": bool(sub.get("price_hike", False)),
                }
            )
            step_idx += 1
            occ_count += 1
            due = _advance_renewal_date(last_date, cadence, steps=step_idx)

        if cadence in ("monthly", "weekly", "biweekly") and str(sub.get("category", "")) == "Subscriptions":
            annual_minor = int(sub["annual_minor"])
            est_savings_minor = int(
                ((Decimal(annual_minor) * ANNUAL_HINT_SAVINGS_PCT) / Decimal("100")).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            )
            est_annual_plan_minor = annual_minor - est_savings_minor
            if est_savings_minor > 0:
                annual_hints.append(
                    {
                        "merchant": str(sub["merchant"]),
                        "cadence_label": str(sub["cadence_label"]),
                        "current_annual_minor": annual_minor,
                        "current_annual": decimal_str(annual_minor),
                        "current_annual_fmt": format_minor(annual_minor, code),
                        "est_annual_plan_minor": est_annual_plan_minor,
                        "est_annual_plan_fmt": format_minor(est_annual_plan_minor, code),
                        "est_savings_minor": est_savings_minor,
                        "est_savings": decimal_str(est_savings_minor),
                        "est_savings_fmt": format_minor(est_savings_minor, code),
                        "hint": f"Est. ~{ANNUAL_HINT_SAVINGS_PCT}% annual-plan discount (≈2 months free)",
                    }
                )

    events.sort(key=lambda e: (str(e["due_date"]), str(e["merchant"]).lower()))
    annual_hints.sort(key=lambda h: (-int(h["est_savings_minor"]), str(h["merchant"]).lower()))
    annual_hints = annual_hints[:6]

    ev_14 = [e for e in events if int(e["days_until"]) <= payday_days]
    ev_30 = [e for e in events if int(e["days_until"]) <= 30]
    ev_60 = [e for e in events if int(e["days_until"]) <= 60]
    ev_90 = events

    total_14 = sum(int(e["amount_minor"]) for e in ev_14)
    total_30 = sum(int(e["amount_minor"]) for e in ev_30)
    total_60 = sum(int(e["amount_minor"]) for e in ev_60)
    total_90 = sum(int(e["amount_minor"]) for e in ev_90)
    total_hint_savings = sum(int(h["est_savings_minor"]) for h in annual_hints)

    return {
        "as_of": ref_date.isoformat(),
        "payday_days": int(payday_days),
        "events": events,
        "window_30": [e for e in events if e["window_bucket"] == "30"],
        "window_60": [e for e in events if e["window_bucket"] == "60"],
        "window_90": [e for e in events if e["window_bucket"] == "90"],
        "count_14d": len(ev_14),
        "count_30d": len(ev_30),
        "count_60d": len(ev_60),
        "count_90d": len(ev_90),
        "total_14d_minor": total_14,
        "total_14d": decimal_str(total_14),
        "total_14d_fmt": format_minor(total_14, code),
        "total_30d_minor": total_30,
        "total_30d": decimal_str(total_30),
        "total_30d_fmt": format_minor(total_30, code),
        "total_60d_minor": total_60,
        "total_60d": decimal_str(total_60),
        "total_60d_fmt": format_minor(total_60, code),
        "total_90d_minor": total_90,
        "total_90d": decimal_str(total_90),
        "total_90d_fmt": format_minor(total_90, code),
        "annual_hints": annual_hints,
        "total_est_annual_savings_minor": total_hint_savings,
        "total_est_annual_savings": decimal_str(total_hint_savings),
        "total_est_annual_savings_fmt": format_minor(total_hint_savings, code),
    }


def build_mom_comparison(
    transactions: Sequence[Mapping[str, object]],
    currency: str = "INR",
    active_month: str = "",
) -> dict[str, object]:
    """Compare active month vs previous calendar month by category using exact Decimal math."""
    code = normalize_currency_code(currency)
    transactions = [t for t in transactions if normalize_currency_code(str(t.get("currency", code))) == code]
    months = sorted(
        {str(t.get("txn_date", ""))[:7] for t in transactions if len(str(t.get("txn_date", ""))) >= 7},
        reverse=True,
    )
    target_month = active_month.strip() if active_month and active_month in months else (months[0] if months else "")
    if not target_month:
        return {
            "has_comparison": False,
            "current_month": "",
            "previous_month": "",
            "total_current_minor": 0,
            "total_current_fmt": format_minor(0, code),
            "total_prev_minor": 0,
            "total_prev_fmt": format_minor(0, code),
            "total_delta_minor": 0,
            "total_delta": decimal_str(0),
            "total_delta_fmt": format_minor(0, code, signed=True),
            "total_delta_pct": None,
            "total_status": "flat",
            "categories": [],
        }

    prev_month = _prev_month_key(target_month)
    curr_map: dict[str, int] = defaultdict(int)
    prev_map: dict[str, int] = defaultdict(int)
    has_prev = False

    for t in transactions:
        if t.get("direction") != "debit":
            continue
        t_month = str(t.get("txn_date", ""))[:7]
        cat = str(t.get("category", "Other"))
        amt = int(t.get("amount_minor", 0))
        if t_month == target_month:
            curr_map[cat] += amt
        elif t_month == prev_month:
            prev_map[cat] += amt
            has_prev = True

    if not has_prev:
        has_prev = any(str(t.get("txn_date", ""))[:7] == prev_month for t in transactions)

    all_cats = sorted(set(curr_map.keys()) | set(prev_map.keys()))
    rows: list[dict[str, object]] = []
    for cat in all_cats:
        c_val = curr_map.get(cat, 0)
        p_val = prev_map.get(cat, 0)
        delta = c_val - p_val
        if c_val > 0 and p_val == 0:
            status, arrow, delta_pct = "new", "NEW", None
        elif c_val == 0 and p_val > 0:
            status, arrow, delta_pct = "stopped", "STOP", "-100.0"
        elif delta > 0:
            status, arrow = "up", "↑"
            delta_pct = f"{pct_decimal(delta, p_val):.1f}"
        elif delta < 0:
            status, arrow = "down", "↓"
            delta_pct = f"{pct_decimal(delta, p_val):.1f}"
        else:
            status, arrow, delta_pct = "flat", "→", "0.0"

        rows.append(
            {
                "category": cat,
                "current_minor": c_val,
                "current": decimal_str(c_val),
                "current_fmt": format_minor(c_val, code),
                "prev_minor": p_val,
                "prev": decimal_str(p_val),
                "prev_fmt": format_minor(p_val, code),
                "delta_minor": delta,
                "delta": decimal_str(delta),
                "delta_fmt": format_minor(delta, code, signed=True),
                "delta_pct": delta_pct,
                "status": status,
                "arrow": arrow,
            }
        )

    rows.sort(key=lambda r: (-abs(int(r["delta_minor"])), str(r["category"])))
    total_curr = sum(curr_map.values())
    total_prev = sum(prev_map.values())
    total_delta = total_curr - total_prev
    total_pct = f"{pct_decimal(total_delta, total_prev):.1f}" if total_prev > 0 else None
    total_status = "up" if total_delta > 0 else ("down" if total_delta < 0 else "flat")

    return {
        "has_comparison": has_prev,
        "current_month": target_month,
        "previous_month": prev_month,
        "total_current_minor": total_curr,
        "total_current": decimal_str(total_curr),
        "total_current_fmt": format_minor(total_curr, code),
        "total_prev_minor": total_prev,
        "total_prev": decimal_str(total_prev),
        "total_prev_fmt": format_minor(total_prev, code),
        "total_delta_minor": total_delta,
        "total_delta": decimal_str(total_delta),
        "total_delta_fmt": format_minor(total_delta, code, signed=True),
        "total_delta_pct": total_pct,
        "total_status": total_status,
        "categories": rows,
    }


def detect_anomalies(
    transactions: Sequence[Mapping[str, object]],
    currency: str = "INR",
    month_filter: str = "",
    multiplier: Decimal = ANOMALY_MULTIPLIER,
    min_samples: int = ANOMALY_MIN_SAMPLES,
) -> dict[str, object]:
    """Flag one-off debits strictly > multiplier * category median when category has >= min_samples debits.

    Suppresses recurring fixed charges (same merchant + exact amount occurring >= 2 times
    at least 10 days apart, e.g. monthly rent or steady subscriptions) so alerts stay actionable.
    """
    code = normalize_currency_code(currency)
    transactions = [t for t in transactions if normalize_currency_code(str(t.get("currency", code))) == code]
    transfer_idxs = detect_internal_transfer_indices(transactions)
    by_cat: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    pair_dates: dict[tuple[str, int], list[dt.date]] = defaultdict(list)

    for idx, txn in enumerate(transactions):
        if idx in transfer_idxs:
            continue
        if txn.get("direction") != "debit":
            continue
        amt = int(txn.get("amount_minor", 0))
        if amt <= 0:
            continue
        cat = str(txn.get("category", "Other"))
        by_cat[cat].append(txn)
        m_key = str(txn.get("merchant", "")).strip().lower()
        if m_key:
            try:
                pair_dates[(m_key, amt)].append(_parse_iso(str(txn.get("txn_date", ""))))
            except ValueError:
                pass

    recurring_pairs: set[tuple[str, int]] = set()
    for pair, dates in pair_dates.items():
        if len(dates) >= 2 and (max(dates) - min(dates)).days >= 10:
            recurring_pairs.add(pair)

    alerts: list[dict[str, object]] = []
    for cat, rows in by_cat.items():
        if len(rows) < min_samples:
            continue
        amounts = [int(r["amount_minor"]) for r in rows]
        median_dec = _int_median(amounts)
        if median_dec <= 0:
            continue
        threshold = median_dec * multiplier
        med_rounded = int(median_dec.quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        for r in rows:
            t_date = str(r.get("txn_date", ""))
            if month_filter and not t_date.startswith(month_filter):
                continue
            amt = int(r["amount_minor"])
            m_key = str(r.get("merchant", "")).strip().lower()
            if (m_key, amt) in recurring_pairs:
                continue
            if Decimal(amt) <= threshold:
                continue
            ratio = (Decimal(amt) / median_dec).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)
            excess = max(0, amt - med_rounded)
            alerts.append(
                {
                    "txn_id": r.get("id"),
                    "txn_date": t_date,
                    "merchant": str(r.get("merchant", "Unknown")),
                    "description": str(r.get("description", "")),
                    "category": cat,
                    "account_label": sanitize_account_label(str(r.get("account_label", ""))),
                    "amount_minor": amt,
                    "amount": decimal_str(amt),
                    "amount_fmt": format_minor(amt, code),
                    "category_median_minor": med_rounded,
                    "category_median": decimal_str(med_rounded),
                    "category_median_fmt": format_minor(med_rounded, code),
                    "multiplier": f"{ratio:.1f}",
                    "sample_size": len(rows),
                    "excess_minor": excess,
                    "excess": decimal_str(excess),
                    "excess_fmt": format_minor(excess, code),
                    "explanation": (
                        f"{ratio:.1f}× your {cat} median "
                        f"({format_minor(med_rounded, code)} across {len(rows)} debits)"
                    ),
                }
            )

    alerts.sort(
        key=lambda a: (
            Decimal(str(a["multiplier"])),
            int(a["amount_minor"]),
            str(a["txn_date"]),
        ),
        reverse=True,
    )
    total_excess = sum(int(a["excess_minor"]) for a in alerts)
    return {
        "alerts": alerts,
        "count": len(alerts),
        "threshold_multiplier": f"{multiplier:.1f}",
        "min_samples": int(min_samples),
        "total_excess_minor": total_excess,
        "total_excess": decimal_str(total_excess),
        "total_excess_fmt": format_minor(total_excess, code),
    }


def detect_duplicates(
    transactions: Sequence[Mapping[str, object]],
    currency: str = "INR",
    max_days: int = DUPLICATE_MAX_DAYS,
) -> dict[str, object]:
    """Detect accidental double-charges: same merchant + exact amount within 48 hours."""
    code = normalize_currency_code(currency)
    transactions = [t for t in transactions if normalize_currency_code(str(t.get("currency", code))) == code]
    transfer_idxs = detect_internal_transfer_indices(transactions)
    grouped: dict[tuple[str, int], list[Mapping[str, object]]] = defaultdict(list)

    for idx, txn in enumerate(transactions):
        if idx in transfer_idxs:
            continue
        if txn.get("direction") != "debit":
            continue
        amt = int(txn.get("amount_minor", 0))
        if amt <= 0:
            continue
        key = str(txn.get("merchant", "")).strip().lower()
        if not key:
            continue
        grouped[(key, amt)].append(txn)

    alerts: list[dict[str, object]] = []
    for (merchant_key, amt), rows in grouped.items():
        if len(rows) < 2:
            continue
        ordered = sorted(rows, key=lambda r: (str(r["txn_date"]), int(r.get("id", 0))))
        for i in range(1, len(ordered)):
            prev_row = ordered[i - 1]
            curr_row = ordered[i]
            d1 = _parse_iso(str(prev_row["txn_date"]))
            d2 = _parse_iso(str(curr_row["txn_date"]))
            gap_days = (d2 - d1).days
            # Exclude anything outside the 48-hour window (legitimate weekly+ recurring never matches).
            if gap_days < 0 or gap_days > max_days:
                continue
            risk = "high" if gap_days == 0 else "medium"
            alerts.append(
                {
                    "merchant": str(curr_row.get("merchant", merchant_key)),
                    "merchant_key": merchant_key,
                    "amount_minor": amt,
                    "amount": decimal_str(amt),
                    "amount_fmt": format_minor(amt, code),
                    "date_first": d1.isoformat(),
                    "date_second": d2.isoformat(),
                    "days_apart": gap_days,
                    "risk_level": risk,
                    "risk_label": "Same Day" if gap_days == 0 else f"{gap_days}d Apart",
                    "txn_ids": [prev_row.get("id"), curr_row.get("id")],
                    "descriptions": [
                        str(prev_row.get("description", "")),
                        str(curr_row.get("description", "")),
                    ],
                }
            )

    alerts.sort(
        key=lambda a: (
            str(a["date_second"]),
            0 if a["risk_level"] == "high" else 1,
            int(a["amount_minor"]),
        ),
        reverse=True,
    )
    recovery_minor = sum(int(a["amount_minor"]) for a in alerts)
    return {
        "alerts": alerts,
        "count": len(alerts),
        "potential_recovery_minor": recovery_minor,
        "potential_recovery": decimal_str(recovery_minor),
        "potential_recovery_fmt": format_minor(recovery_minor, code),
    }


def build_cashflow_summary(
    transactions: Sequence[Mapping[str, object]],
    budgets: Sequence[Mapping[str, object]] | None = None,
    currency: str = "INR",
    month_filter: str = "",
    *,
    include_reimbursable: bool = False,
    account_filter: str = "",
) -> dict[str, object]:
    """Compute exact Decimal cashflow totals, monthly series, category shares, and budgets.

    Internal self-transfers are always excluded from personal Income/Spend totals.
    Reimbursable expenses are excluded from personal burn unless include_reimbursable=True.
    """
    code = normalize_currency_code(currency)
    transactions = [t for t in transactions if normalize_currency_code(str(t.get("currency", code))) == code]
    budgets = [b for b in (budgets or []) if normalize_currency_code(str(b.get("currency", code))) == code]
    acct_filter_clean = account_filter.strip()
    acct_filter_lc = acct_filter_clean.lower()

    # Partition across all accounts first so cross-account self-transfers always match!
    all_personal, all_transfers, all_reimbursables = partition_personal_transactions(
        transactions, include_reimbursable=include_reimbursable
    )

    # Account directory summary across all stored rows (for multi-account dropdown & badges).
    acct_stats: dict[str, dict[str, object]] = {}
    transfer_idxs_all = detect_internal_transfer_indices(transactions)
    for idx, t in enumerate(transactions):
        label = sanitize_account_label(str(t.get("account_label", "")))
        key = label.lower()
        if key not in acct_stats:
            acct_stats[key] = {
                "account_label": label,
                "txn_count": 0,
                "spend_minor": 0,
                "income_minor": 0,
                "transfer_count": 0,
                "reimbursable_count": 0,
            }
        entry = acct_stats[key]
        entry["txn_count"] = int(entry["txn_count"]) + 1
        amt = int(t.get("amount_minor", 0))
        if idx in transfer_idxs_all:
            entry["transfer_count"] = int(entry["transfer_count"]) + 1
            continue
        if bool(t.get("is_reimbursable", False)):
            entry["reimbursable_count"] = int(entry["reimbursable_count"]) + 1
            if not include_reimbursable:
                continue
        if t.get("direction") == "credit":
            entry["income_minor"] = int(entry["income_minor"]) + amt
        else:
            entry["spend_minor"] = int(entry["spend_minor"]) + amt

    accounts_out: list[dict[str, object]] = []
    for item in sorted(acct_stats.values(), key=lambda x: str(x["account_label"]).lower()):
        accounts_out.append(
            {
                "account_label": item["account_label"],
                "txn_count": item["txn_count"],
                "spend_minor": item["spend_minor"],
                "spend_fmt": format_minor(int(item["spend_minor"]), code),
                "income_minor": item["income_minor"],
                "income_fmt": format_minor(int(item["income_minor"]), code),
                "transfer_count": item["transfer_count"],
                "reimbursable_count": item["reimbursable_count"],
            }
        )

    if acct_filter_lc:
        personal_txns = [
            t for t in all_personal if t["account_label"].lower() == acct_filter_lc
        ]
        transfer_txns = [
            t for t in all_transfers if t["account_label"].lower() == acct_filter_lc
        ]
        reimb_txns = [
            t for t in all_reimbursables if t["account_label"].lower() == acct_filter_lc
        ]
    else:
        personal_txns = all_personal
        transfer_txns = all_transfers
        reimb_txns = all_reimbursables

    all_months_set = sorted(
        {str(t["txn_date"])[:7] for t in personal_txns if len(str(t.get("txn_date", ""))) >= 7},
        reverse=True,
    )
    active_month = month_filter.strip() if month_filter and month_filter in all_months_set else ""

    # Monthly cashflow always spans all months for the trend chart.
    monthly_map: dict[str, dict[str, int]] = defaultdict(lambda: {"income": 0, "spend": 0})
    for t in personal_txns:
        mkey = str(t.get("txn_date", ""))[:7]
        if not mkey:
            continue
        amt = int(t.get("amount_minor", 0))
        if t.get("direction") == "credit":
            monthly_map[mkey]["income"] += amt
        else:
            monthly_map[mkey]["spend"] += amt

    monthly_series: list[dict[str, object]] = []
    for mkey in sorted(monthly_map.keys()):
        inc = monthly_map[mkey]["income"]
        spd = monthly_map[mkey]["spend"]
        net = inc - spd
        monthly_series.append(
            {
                "month": mkey,
                "income_minor": inc,
                "income": decimal_str(inc),
                "income_fmt": format_minor(inc, code),
                "spend_minor": spd,
                "spend": decimal_str(spd),
                "spend_fmt": format_minor(spd, code),
                "net_minor": net,
                "net": decimal_str(net),
                "net_fmt": format_minor(net, code, signed=True),
            }
        )

    def _in_month(rows: Sequence[Mapping[str, object]]) -> list[Mapping[str, object]]:
        if not active_month:
            return list(rows)
        return [r for r in rows if str(r.get("txn_date", "")).startswith(active_month)]

    scoped_txns = _in_month(personal_txns)
    scoped_transfers = _in_month(transfer_txns)
    scoped_reimb = _in_month(reimb_txns)

    total_income = sum(int(t["amount_minor"]) for t in scoped_txns if t.get("direction") == "credit")
    total_spend = sum(int(t["amount_minor"]) for t in scoped_txns if t.get("direction") == "debit")
    net_savings = total_income - total_spend
    savings_rate = (
        f"{pct_decimal(net_savings, total_income):.1f}" if total_income > 0 else None
    )

    excluded_transfers_minor = sum(int(t["amount_minor"]) for t in scoped_transfers)
    excluded_reimb_minor = sum(
        int(t["amount_minor"]) for t in scoped_reimb if t.get("direction") == "debit"
    )

    # Category totals (debits only).
    cat_totals: dict[str, dict[str, int]] = defaultdict(lambda: {"minor": 0, "count": 0})
    merchant_totals: dict[str, dict[str, object]] = {}
    for t in scoped_txns:
        if t.get("direction") != "debit":
            continue
        amt = int(t["amount_minor"])
        cat = str(t.get("category", "Other"))
        cat_totals[cat]["minor"] += amt
        cat_totals[cat]["count"] += 1

        m_name = str(t.get("merchant", "Unknown"))
        m_key = m_name.lower()
        if m_key not in merchant_totals:
            merchant_totals[m_key] = {
                "merchant": m_name,
                "category": cat,
                "amount_minor": 0,
                "count": 0,
            }
        merchant_totals[m_key]["amount_minor"] = int(merchant_totals[m_key]["amount_minor"]) + amt
        merchant_totals[m_key]["count"] = int(merchant_totals[m_key]["count"]) + 1

    # Monthly budget comparison always evaluates one month (selected or latest).
    budget_month = active_month or (all_months_set[0] if all_months_set else "")
    budget_month_spend: dict[str, int] = defaultdict(int)
    if budget_month:
        for t in personal_txns:
            if t.get("direction") == "debit" and str(t.get("txn_date", "")).startswith(budget_month):
                budget_month_spend[str(t.get("category", "Other"))] += int(t["amount_minor"])

    budget_map: dict[str, int] = {
        str(b["category"]): int(b["limit_minor"]) for b in (budgets or [])
    }

    ordered_cats = sorted(
        cat_totals.items(), key=lambda kv: (-kv[1]["minor"], kv[0])
    )
    cat_shares = allocate_percentages_tenths([stats["minor"] for _, stats in ordered_cats])
    categories_out: list[dict[str, object]] = []
    for (cat_name, stats), share in zip(ordered_cats, cat_shares):
        limit_minor = budget_map.get(cat_name)
        entry: dict[str, object] = {
            "category": cat_name,
            "amount_minor": stats["minor"],
            "amount": decimal_str(stats["minor"]),
            "amount_fmt": format_minor(stats["minor"], code),
            "count": stats["count"],
            "share_pct": f"{share:.1f}",
            "budget_limit_minor": limit_minor,
            "budget_limit": decimal_str(limit_minor) if limit_minor else None,
            "budget_limit_fmt": format_minor(limit_minor, code) if limit_minor else None,
            "budget_month": budget_month,
            "budget_spend_minor": None,
            "budget_spend_fmt": None,
            "budget_pct_used": None,
            "budget_status": "none",
        }
        if limit_minor and limit_minor > 0:
            b_spend = budget_month_spend.get(cat_name, 0)
            used_pct = pct_decimal(b_spend, limit_minor)
            entry["budget_spend_minor"] = b_spend
            entry["budget_spend_fmt"] = format_minor(b_spend, code)
            entry["budget_pct_used"] = f"{used_pct:.1f}"
            if b_spend > limit_minor:
                entry["budget_status"] = "over"
            elif used_pct >= Decimal("80.0"):
                entry["budget_status"] = "warning"
            else:
                entry["budget_status"] = "ok"
        categories_out.append(entry)

    # Full budget progress list (includes budgeted categories with zero spend in month).
    budget_status_list: list[dict[str, object]] = []
    budget_alerts: list[dict[str, object]] = []
    for b in sorted(budgets or [], key=lambda x: str(x["category"])):
        cat_name = str(b["category"])
        limit_minor = int(b["limit_minor"])
        b_spend = budget_month_spend.get(cat_name, 0)
        used_pct = pct_decimal(b_spend, limit_minor)
        if b_spend > limit_minor:
            status = "over"
        elif used_pct >= Decimal("80.0"):
            status = "warning"
        else:
            status = "ok"
        b_item = {
            "category": cat_name,
            "budget_month": budget_month,
            "limit_minor": limit_minor,
            "limit": decimal_str(limit_minor),
            "limit_fmt": format_minor(limit_minor, code),
            "spend_minor": b_spend,
            "spend": decimal_str(b_spend),
            "spend_fmt": format_minor(b_spend, code),
            "remaining_minor": limit_minor - b_spend,
            "remaining_fmt": format_minor(limit_minor - b_spend, code, signed=True),
            "pct_used": f"{used_pct:.1f}",
            "status": status,
        }
        budget_status_list.append(b_item)
        if status in ("warning", "over"):
            budget_alerts.append(b_item)

    top_merchants_raw = sorted(
        merchant_totals.values(),
        key=lambda m: (-int(m["amount_minor"]), str(m["merchant"]).lower()),
    )[:10]
    top_merchants = [
        {
            "merchant": m["merchant"],
            "category": m["category"],
            "count": m["count"],
            "amount_minor": int(m["amount_minor"]),
            "amount": decimal_str(int(m["amount_minor"])),
            "amount_fmt": format_minor(int(m["amount_minor"]), code),
            "share_pct": f"{pct_decimal(int(m['amount_minor']), total_spend):.1f}",
        }
        for m in top_merchants_raw
    ]

    share_sum = sum((Decimal(str(c["share_pct"])) for c in categories_out), Decimal("0.0"))
    mom = build_mom_comparison(personal_txns, currency=code, active_month=active_month)

    return {
        "currency": code,
        "currency_symbol": SUPPORTED_CURRENCIES[code],
        "active_month": active_month,
        "active_account": acct_filter_clean,
        "include_reimbursable": bool(include_reimbursable),
        "budget_month": budget_month,
        "available_months": all_months_set,
        "accounts": accounts_out,
        "transaction_count": len(scoped_txns),
        "debit_count": sum(1 for t in scoped_txns if t.get("direction") == "debit"),
        "credit_count": sum(1 for t in scoped_txns if t.get("direction") == "credit"),
        "excluded_transfers_count": len(scoped_transfers),
        "excluded_transfers_minor": excluded_transfers_minor,
        "excluded_transfers_fmt": format_minor(excluded_transfers_minor, code),
        "excluded_reimbursable_count": len(scoped_reimb),
        "excluded_reimbursable_minor": excluded_reimb_minor,
        "excluded_reimbursable_fmt": format_minor(excluded_reimb_minor, code),
        "total_income_minor": total_income,
        "total_income": decimal_str(total_income),
        "total_income_fmt": format_minor(total_income, code),
        "total_spend_minor": total_spend,
        "total_spend": decimal_str(total_spend),
        "total_spend_fmt": format_minor(total_spend, code),
        "net_savings_minor": net_savings,
        "net_savings": decimal_str(net_savings),
        "net_savings_fmt": format_minor(net_savings, code, signed=True),
        "savings_rate_pct": savings_rate,
        "category_share_sum_pct": f"{share_sum:.1f}",
        "categories": categories_out,
        "monthly_series": monthly_series,
        "top_merchants": top_merchants,
        "mom": mom,
        "budgets": budget_status_list,
        "budget_alerts": budget_alerts,
    }


def build_full_report(
    store: SubGuardStore,
    currency: str = "",
    month: str = "",
    *,
    include_reimbursable: bool = False,
    account: str = "",
    as_of: dt.date | str | None = None,
) -> dict[str, object]:
    """Assemble the complete offline dashboard report from SQLite store."""
    active_currency = normalize_currency_code(currency) if currency else store.get_currency()
    all_txns = store.list_transactions(sort="date_desc")
    all_txns = [t for t in all_txns if normalize_currency_code(str(t.get("currency", active_currency))) == active_currency]
    budgets = store.list_budgets()
    rules = store.list_rules()
    states = store.get_subscription_states()
    imports = store.list_imports()

    personal_all, _transfers_all, _reimb_all = partition_personal_transactions(
        all_txns, include_reimbursable=include_reimbursable
    )
    if account and account.strip():
        acct_lc = account.strip().lower()
        scoped_personal = [t for t in personal_all if t["account_label"].lower() == acct_lc]
    else:
        scoped_personal = personal_all

    summary = build_cashflow_summary(
        all_txns,
        budgets=budgets,
        currency=active_currency,
        month_filter=month,
        include_reimbursable=include_reimbursable,
        account_filter=account,
    )
    subscriptions = detect_subscriptions(scoped_personal, states=states, currency=active_currency)
    renewals = build_upcoming_renewals(
        subscriptions, currency=active_currency, as_of=as_of
    )
    duplicates = detect_duplicates(scoped_personal, currency=active_currency)
    anomalies = detect_anomalies(
        scoped_personal, currency=active_currency, month_filter=summary["active_month"]
    )
    price_hikes = [s for s in subscriptions["subscriptions"] if s["price_hike"] and s["status"] == "active"]

    return {
        "currency": active_currency,
        "currency_symbol": SUPPORTED_CURRENCIES[active_currency],
        "currencies": [
            {"code": k, "symbol": v, "label": CURRENCY_LABELS[k]}
            for k, v in SUPPORTED_CURRENCIES.items()
        ],
        "categories_catalog": list(DEFAULT_CATEGORIES),
        "default_account_label": DEFAULT_ACCOUNT_LABEL,
        "summary": summary,
        "subscriptions": subscriptions,
        "renewals": renewals,
        "duplicates": duplicates,
        "anomalies": anomalies,
        "price_hikes": price_hikes,
        "rules": rules,
        "imports": imports,
        "alert_count": (
            int(duplicates["count"])
            + len(price_hikes)
            + len(summary["budget_alerts"])
            + int(anomalies["count"])
        ),
    }


def export_transactions_csv(transactions: Sequence[Mapping[str, object]]) -> str:
    """Export transactions to CSV with formula-injection neutralization on every cell."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        csv_row_safe(
            (
                "Date",
                "Merchant",
                "Description",
                "Direction",
                "Amount",
                "Currency",
                "Category",
                "Account",
                "Reimbursable",
                "Transfer",
                "Reference",
            )
        )
    )
    for txn in transactions:
        amt_str = decimal_str(int(txn.get("amount_minor", 0)))
        writer.writerow(
            csv_row_safe(
                (
                    txn.get("txn_date", ""),
                    txn.get("merchant", ""),
                    txn.get("description", ""),
                    txn.get("direction", ""),
                    amt_str,
                    txn.get("currency", ""),
                    txn.get("category", ""),
                    txn.get("account_label", DEFAULT_ACCOUNT_LABEL),
                    "yes" if bool(txn.get("is_reimbursable", False)) else "no",
                    "yes" if bool(txn.get("is_transfer", False)) else "no",
                    txn.get("reference", ""),
                )
            )
        )
    return buf.getvalue()


def export_summary_json(report: Mapping[str, object]) -> str:
    """Serialize summary report to formatted JSON using exact Decimal strings (no float)."""
    return json.dumps(report, indent=2, ensure_ascii=False, default=str)
