"""Financial analytics engine: subscriptions, double-charges, cashflow, and safe exports."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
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
from .store import SubGuardStore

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


def _parse_iso(date_str: str) -> dt.date:
    return dt.date.fromisoformat(date_str)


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
    state_map = states or {}

    grouped: dict[str, list[Mapping[str, object]]] = defaultdict(list)
    for txn in transactions:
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
        cadence, step_days = cadence_match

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
        next_date = last_date + dt.timedelta(days=step_days)
        merchant_display = str(cycles[-1].get("merchant", merchant_key))
        state_entry = state_map.get(merchant_key, {})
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


def detect_duplicates(
    transactions: Sequence[Mapping[str, object]],
    currency: str = "INR",
    max_days: int = DUPLICATE_MAX_DAYS,
) -> dict[str, object]:
    """Detect accidental double-charges: same merchant + exact amount within 48 hours."""
    code = normalize_currency_code(currency)
    grouped: dict[tuple[str, int], list[Mapping[str, object]]] = defaultdict(list)

    for txn in transactions:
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
) -> dict[str, object]:
    """Compute exact Decimal cashflow totals, monthly series, category shares, and budgets."""
    code = normalize_currency_code(currency)
    all_months_set = sorted(
        {str(t["txn_date"])[:7] for t in transactions if len(str(t.get("txn_date", ""))) >= 7},
        reverse=True,
    )
    active_month = month_filter.strip() if month_filter and month_filter in all_months_set else ""

    # Monthly cashflow always spans all months for the trend chart.
    monthly_map: dict[str, dict[str, int]] = defaultdict(lambda: {"income": 0, "spend": 0})
    for t in transactions:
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

    scoped_txns = (
        [t for t in transactions if str(t.get("txn_date", "")).startswith(active_month)]
        if active_month
        else list(transactions)
    )

    total_income = sum(int(t["amount_minor"]) for t in scoped_txns if t.get("direction") == "credit")
    total_spend = sum(int(t["amount_minor"]) for t in scoped_txns if t.get("direction") == "debit")
    net_savings = total_income - total_spend
    savings_rate = (
        f"{pct_decimal(net_savings, total_income):.1f}" if total_income > 0 else None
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
        for t in transactions:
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
        }
        for m in top_merchants_raw
    ]

    share_sum = sum((Decimal(str(c["share_pct"])) for c in categories_out), Decimal("0.0"))

    return {
        "currency": code,
        "currency_symbol": SUPPORTED_CURRENCIES[code],
        "active_month": active_month,
        "budget_month": budget_month,
        "available_months": all_months_set,
        "transaction_count": len(scoped_txns),
        "debit_count": sum(1 for t in scoped_txns if t.get("direction") == "debit"),
        "credit_count": sum(1 for t in scoped_txns if t.get("direction") == "credit"),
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
        "budgets": budget_status_list,
        "budget_alerts": budget_alerts,
    }


def build_full_report(
    store: SubGuardStore, currency: str = "", month: str = ""
) -> dict[str, object]:
    """Assemble the complete offline dashboard report from SQLite store."""
    active_currency = normalize_currency_code(currency) if currency else store.get_currency()
    all_txns = store.list_transactions(sort="date_desc")
    budgets = store.list_budgets()
    rules = store.list_rules()
    states = store.get_subscription_states()
    imports = store.list_imports()

    summary = build_cashflow_summary(
        all_txns, budgets=budgets, currency=active_currency, month_filter=month
    )
    subscriptions = detect_subscriptions(all_txns, states=states, currency=active_currency)
    duplicates = detect_duplicates(all_txns, currency=active_currency)
    price_hikes = [s for s in subscriptions["subscriptions"] if s["price_hike"] and s["status"] == "active"]

    return {
        "currency": active_currency,
        "currency_symbol": SUPPORTED_CURRENCIES[active_currency],
        "currencies": [
            {"code": k, "symbol": v, "label": CURRENCY_LABELS[k]}
            for k, v in SUPPORTED_CURRENCIES.items()
        ],
        "categories_catalog": list(DEFAULT_CATEGORIES),
        "summary": summary,
        "subscriptions": subscriptions,
        "duplicates": duplicates,
        "price_hikes": price_hikes,
        "rules": rules,
        "imports": imports,
        "alert_count": (
            int(duplicates["count"])
            + len(price_hikes)
            + len(summary["budget_alerts"])
        ),
    }


def export_transactions_csv(transactions: Sequence[Mapping[str, object]]) -> str:
    """Export transactions to CSV with formula-injection neutralization on every cell."""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(
        csv_row_safe(
            ("Date", "Merchant", "Description", "Direction", "Amount", "Currency", "Category", "Reference")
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
                    txn.get("reference", ""),
                )
            )
        )
    return buf.getvalue()


def export_summary_json(report: Mapping[str, object]) -> str:
    """Serialize summary report to formatted JSON using exact Decimal strings (no float)."""
    return json.dumps(report, indent=2, ensure_ascii=False, default=str)
