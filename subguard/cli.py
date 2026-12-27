"""Command-line interface for SubGuard."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Sequence

from . import __app_name__, __version__
from .analyzer import (
    build_cashflow_summary,
    build_full_report,
    detect_duplicates,
    detect_subscriptions,
    export_summary_json,
    export_transactions_csv,
)
from .money import SUPPORTED_CURRENCIES, normalize_currency_code
from .parser import generate_demo_csv, parse_statement_bytes, parse_statement_file
from .store import SubGuardStore
from .web import DEFAULT_HOST, DEFAULT_PORT, run_server


def _safe_print(text: str = "", *, file=None) -> None:
    stream = sys.stdout if file is None else file
    try:
        stream.write(f"{text}\n")
    except UnicodeEncodeError:
        enc = getattr(stream, "encoding", None) or "ascii"
        safe = text.encode(enc, errors="replace").decode(enc, errors="replace")
        stream.write(f"{safe}\n")
    stream.flush()


def _open_store(data_dir: str | None) -> SubGuardStore:
    return SubGuardStore(data_dir=data_dir)


def _cmd_import(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    fallback_curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    exit_code = 0
    for file_str in args.files:
        path = Path(file_str)
        try:
            parsed = parse_statement_file(path, default_currency=fallback_curr)
        except Exception as exc:
            _safe_print(f"[ERROR] {path.name}: {exc}", file=sys.stderr)
            exit_code = 1
            continue
        if not parsed.transactions:
            _safe_print(f"[WARN] {path.name}: no transactions imported.")
            for w in parsed.warnings:
                _safe_print(f"       {w}")
            continue
        res = store.import_drafts(
            parsed.transactions,
            filename=path.name,
            file_type=parsed.file_type,
            currency=parsed.detected_currency,
            skipped_rows=parsed.skipped_rows,
        )
        _safe_print(
            f"[OK] {res['filename']} ({res['file_type'].upper()}, {res['currency']}): "
            f"inserted={res['inserted_rows']}, duplicates={res['duplicate_rows']}, skipped={res['skipped_rows']}"
        )
        for w in parsed.warnings:
            _safe_print(f"     note: {w}")
    return exit_code


def _cmd_demo(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    store.set_currency(curr)
    csv_text = generate_demo_csv(curr)
    filename = f"alex-demo-{curr.lower()}.csv"
    parsed = parse_statement_bytes(filename, csv_text.encode("utf-8"), default_currency=curr)
    res = store.import_drafts(
        parsed.transactions,
        filename=filename,
        file_type="demo",
        currency=curr,
        skipped_rows=parsed.skipped_rows,
    )
    _safe_print(
        f"[OK] Loaded fictional demo statement ({filename}): "
        f"inserted={res['inserted_rows']}, duplicates={res['duplicate_rows']}"
    )
    return 0


def _cmd_summary(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    txns = store.list_transactions()
    budgets = store.list_budgets()
    summary = build_cashflow_summary(
        txns, budgets=budgets, currency=curr, month_filter=args.month or ""
    )
    scope = summary["active_month"] or "All Months"
    _safe_print(f"{__app_name__} Cashflow Summary ({scope}, {curr})")
    _safe_print(f"  Transactions : {summary['transaction_count']} ({summary['debit_count']} debits, {summary['credit_count']} credits)")
    _safe_print(f"  Total Income : {summary['total_income_fmt']}")
    _safe_print(f"  Total Spend  : {summary['total_spend_fmt']}")
    _safe_print(f"  Net Savings  : {summary['net_savings_fmt']}")
    if summary["savings_rate_pct"] is not None:
        _safe_print(f"  Savings Rate : {summary['savings_rate_pct']}%")
    if summary["categories"]:
        _safe_print("\n  Category Breakdown (share total: " + str(summary["category_share_sum_pct"]) + "%):")
        for c in summary["categories"]:
            _safe_print(f"    {str(c['category']):<20} {str(c['amount_fmt']):>14}  ({c['share_pct']}%)")
    return 0


def _cmd_subscriptions(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    subs = detect_subscriptions(
        store.list_transactions(),
        states=store.get_subscription_states(),
        currency=curr,
    )
    _safe_print(
        f"Detected Subscriptions: {subs['active_count']} active "
        f"| Monthly Burn: {subs['total_monthly_fmt']} "
        f"| Annual Burn: {subs['total_annual_fmt']} "
        f"| Price Hikes: {subs['price_hike_count']}"
    )
    for item in subs["subscriptions"]:
        hike_flag = f" [HIKE +{item['price_hike_pct']}%]" if item["price_hike"] else ""
        _safe_print(
            f"  - {str(item['merchant']):<22} {str(item['cadence_label']):<10} "
            f"{str(item['latest_amount_fmt']):>12}  ({item['status']}){hike_flag}"
        )
    return 0


def _cmd_duplicates(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    dups = detect_duplicates(store.list_transactions(), currency=curr)
    _safe_print(
        f"Duplicate Charge Alerts: {dups['count']} "
        f"| Potential Recovery: {dups['potential_recovery_fmt']}"
    )
    for alert in dups["alerts"]:
        _safe_print(
            f"  - {str(alert['merchant']):<22} {str(alert['amount_fmt']):>12}  "
            f"{alert['date_first']} -> {alert['date_second']} ({alert['risk_label']})"
        )
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if args.format == "csv":
        txns = store.list_transactions(month=args.month or "")
        out_path.write_text(export_transactions_csv(txns), encoding="utf-8")
        _safe_print(f"[OK] Exported {len(txns)} transactions to {out_path}")
    else:
        report = build_full_report(store, currency=curr, month=args.month or "")
        out_path.write_text(export_summary_json(report), encoding="utf-8")
        _safe_print(f"[OK] Exported JSON summary to {out_path}")
    return 0


def _cmd_web(args: argparse.Namespace) -> int:
    return run_server(
        host=args.host,
        port=args.port,
        data_dir=args.data_dir,
        open_browser=not args.no_browser,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="subguard",
        description="SubGuard: 100% offline bank/UPI expense, duplicate-charge & subscription tracker.",
    )
    parser.add_argument("--version", action="version", version=f"{__app_name__} {__version__}")

    sub = parser.add_subparsers(dest="command", required=True)
    curr_choices = sorted(SUPPORTED_CURRENCIES.keys())

    p_imp = sub.add_parser("import", help="Import CSV or PDF bank/UPI statement files.")
    p_imp.add_argument("files", nargs="+", help="Path(s) to CSV or PDF statement files.")
    p_imp.add_argument("--currency", choices=curr_choices, default=None)
    p_imp.add_argument("--data-dir", default=None)
    p_imp.set_defaults(func=_cmd_import)

    p_sum = sub.add_parser("summary", help="Print cashflow and category breakdown.")
    p_sum.add_argument("--month", default="", help="Optional month filter (YYYY-MM).")
    p_sum.add_argument("--currency", choices=curr_choices, default=None)
    p_sum.add_argument("--data-dir", default=None)
    p_sum.set_defaults(func=_cmd_summary)

    p_sub = sub.add_parser("subscriptions", help="Detect recurring subscriptions and price hikes.")
    p_sub.add_argument("--currency", choices=curr_choices, default=None)
    p_sub.add_argument("--data-dir", default=None)
    p_sub.set_defaults(func=_cmd_subscriptions)

    p_dup = sub.add_parser("duplicates", help="Detect duplicate / double charges within 48 hours.")
    p_dup.add_argument("--currency", choices=curr_choices, default=None)
    p_dup.add_argument("--data-dir", default=None)
    p_dup.set_defaults(func=_cmd_duplicates)

    p_exp = sub.add_parser("export", help="Export transactions CSV (formula-safe) or JSON summary.")
    p_exp.add_argument("--format", choices=("csv", "json"), required=True)
    p_exp.add_argument("--output", required=True, help="Output file path.")
    p_exp.add_argument("--month", default="", help="Optional month filter (YYYY-MM).")
    p_exp.add_argument("--currency", choices=curr_choices, default=None)
    p_exp.add_argument("--data-dir", default=None)
    p_exp.set_defaults(func=_cmd_export)

    p_demo = sub.add_parser("demo", help="Load fictional demo bank/UPI data for Alex.")
    p_demo.add_argument("--currency", choices=curr_choices, default=None)
    p_demo.add_argument("--data-dir", default=None)
    p_demo.set_defaults(func=_cmd_demo)

    p_web = sub.add_parser("web", help="Launch loopback-only local dashboard (127.0.0.1:5064).")
    p_web.add_argument("--host", default=DEFAULT_HOST)
    p_web.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_web.add_argument("--no-browser", action="store_true")
    p_web.add_argument("--data-dir", default=None)
    p_web.set_defaults(func=_cmd_web)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
