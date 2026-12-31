"""Command-line interface for SubGuard."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path
from typing import Sequence

from . import __app_name__, __version__
from .analyzer import (
    build_cashflow_summary,
    build_full_report,
    build_upcoming_renewals,
    detect_anomalies,
    detect_duplicates,
    detect_subscriptions,
    export_summary_json,
    export_transactions_csv,
    partition_personal_transactions,
)
from .categorizer import DEFAULT_CATEGORIES
from .money import SUPPORTED_CURRENCIES, normalize_currency_code
from .parser import (
    PdfPasswordError,
    PdfPasswordRequiredError,
    generate_demo_bundle,
    parse_statement_file,
)
from .store import DEFAULT_ACCOUNT_LABEL, SubGuardStore, sanitize_account_label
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
    account_label = sanitize_account_label(args.account)
    cli_pwd = args.pdf_password
    exit_code = 0
    try:
        for file_str in args.files:
            path = Path(file_str)
            prompt_pwd = ""
            try:
                try:
                    parsed = parse_statement_file(
                        path, default_currency=fallback_curr, pdf_password=cli_pwd
                    )
                except PdfPasswordRequiredError as exc:
                    if cli_pwd is None and sys.stdin.isatty():
                        prompt_pwd = getpass.getpass(
                            f"PDF password for {path.name} (memory-only, never saved): "
                        )
                        if not prompt_pwd:
                            raise
                        parsed = parse_statement_file(
                            path, default_currency=fallback_curr, pdf_password=prompt_pwd
                        )
                    else:
                        raise exc
            except (PdfPasswordRequiredError, PdfPasswordError) as exc:
                _safe_print(f"[ERROR] {path.name}: {exc}", file=sys.stderr)
                exit_code = 1
                continue
            except Exception as exc:
                msg = str(exc)
                for secret in (cli_pwd, prompt_pwd):
                    if secret:
                        msg = msg.replace(secret, "[REDACTED]")
                _safe_print(f"[ERROR] {path.name}: {msg}", file=sys.stderr)
                exit_code = 1
                continue
            finally:
                prompt_pwd = ""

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
                account_label=account_label,
            )
            trf_note = (
                f", auto_transfers={res['auto_transfers_flagged']}"
                if res.get("auto_transfers_flagged")
                else ""
            )
            _safe_print(
                f"[OK] {res['filename']} ({res['file_type'].upper()}, {res['currency']}, {res['account_label']}): "
                f"inserted={res['inserted_rows']}, duplicates={res['duplicate_rows']}, "
                f"skipped={res['skipped_rows']}{trf_note}"
            )
            if res.get("unreferenced_duplicates"):
                _safe_print(f"[Review] {res['unreferenced_duplicates']} matches lacked bank IDs. Compare with the original statement.")
            for w in parsed.warnings:
                _safe_print(f"     note: {w}")
    finally:
        cli_pwd = None
    return exit_code


def _cmd_demo(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    store.set_currency(curr)
    bundle = generate_demo_bundle(curr)
    total_ins = 0
    total_dup = 0
    total_trf = 0
    for filename, drafts in bundle:
        acct = drafts[0].account_label if drafts else DEFAULT_ACCOUNT_LABEL
        res = store.import_drafts(
            drafts,
            filename=filename,
            file_type="demo",
            currency=curr,
            skipped_rows=0,
            account_label=acct,
        )
        total_ins += int(res["inserted_rows"])
        total_dup += int(res["duplicate_rows"])
        total_trf += int(res.get("auto_transfers_flagged", 0))
    _safe_print(
        f"[OK] Loaded multi-account fictional demo dataset ({len(bundle)} statements, {curr}): "
        f"inserted={total_ins}, duplicates={total_dup}, auto_transfers={total_trf}"
    )
    return 0


def _cmd_summary(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    txns = store.list_transactions()
    budgets = store.list_budgets()
    summary = build_cashflow_summary(
        txns,
        budgets=budgets,
        currency=curr,
        month_filter=args.month or "",
        include_reimbursable=bool(args.include_reimbursable),
        account_filter=args.account or "",
    )
    scope = summary["active_month"] or "All Months"
    acct_scope = summary["active_account"] or "All Accounts"
    _safe_print(f"{__app_name__} Cashflow Summary ({scope}, {acct_scope}, {curr})")
    _safe_print(
        f"  Transactions : {summary['transaction_count']} "
        f"({summary['debit_count']} debits, {summary['credit_count']} credits)"
    )
    _safe_print(f"  Total Income : {summary['total_income_fmt']}")
    _safe_print(f"  Total Spend  : {summary['total_spend_fmt']}")
    _safe_print(f"  Net Savings  : {summary['net_savings_fmt']}")
    if summary["savings_rate_pct"] is not None:
        _safe_print(f"  Savings Rate : {summary['savings_rate_pct']}%")
    if summary["excluded_transfers_count"] > 0:
        _safe_print(
            f"  Self-Transfers Excluded : {summary['excluded_transfers_count']} rows "
            f"({summary['excluded_transfers_fmt']})"
        )
    if summary["excluded_reimbursable_count"] > 0:
        state_lbl = "included" if summary["include_reimbursable"] else "excluded"
        _safe_print(
            f"  Reimbursable ({state_lbl}) : {summary['excluded_reimbursable_count']} rows "
            f"({summary['excluded_reimbursable_fmt']})"
        )
    if summary["categories"]:
        _safe_print("\n  Category Breakdown (share total: " + str(summary["category_share_sum_pct"]) + "%):")
        for c in summary["categories"]:
            _safe_print(f"    {str(c['category']):<20} {str(c['amount_fmt']):>14}  ({c['share_pct']}%)")
    mom = summary.get("mom", {})
    if mom and mom.get("has_comparison"):
        _safe_print(
            f"\n  Month-over-Month ({mom['previous_month']} -> {mom['current_month']}): "
            f"{mom['total_delta_fmt']}"
            + (f" ({mom['total_delta_pct']}%)" if mom.get("total_delta_pct") is not None else "")
        )
        for row in mom.get("categories", [])[:6]:
            pct_str = f" ({row['delta_pct']}%)" if row.get("delta_pct") is not None else ""
            _safe_print(
                f"    [{row['arrow']:<4}] {str(row['category']):<20} "
                f"{str(row['delta_fmt']):>14}{pct_str}"
            )
    return 0


def _cmd_subscriptions(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    personal, _, _ = partition_personal_transactions(store.list_transactions())
    subs = detect_subscriptions(
        personal,
        states=store.get_subscription_states(),
        currency=curr,
    )
    renewals = build_upcoming_renewals(subs, currency=curr)
    _safe_print(
        f"Detected Subscriptions: {subs['active_count']} active "
        f"| Monthly Burn: {subs['total_monthly_fmt']} "
        f"| Annual Burn: {subs['total_annual_fmt']} "
        f"| Price Hikes: {subs['price_hike_count']}"
    )
    _safe_print(
        f"Upcoming Cash Needed: 14d={renewals['total_14d_fmt']} "
        f"| 30d={renewals['total_30d_fmt']} | 60d={renewals['total_60d_fmt']} "
        f"| 90d={renewals['total_90d_fmt']}"
    )
    for item in subs["subscriptions"]:
        hike_flag = f" [HIKE +{item['price_hike_pct']}%]" if item["price_hike"] else ""
        _safe_print(
            f"  - {str(item['merchant']):<22} {str(item['cadence_label']):<10} "
            f"{str(item['latest_amount_fmt']):>12}  ({item['status']}){hike_flag}"
        )
    return 0


def _cmd_renewals(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    personal, _, _ = partition_personal_transactions(store.list_transactions())
    if args.account:
        acct_lc = args.account.strip().lower()
        personal = [t for t in personal if t["account_label"].lower() == acct_lc]
    subs = detect_subscriptions(
        personal,
        states=store.get_subscription_states(),
        currency=curr,
    )
    renewals = build_upcoming_renewals(subs, currency=curr, as_of=args.as_of or None)
    _safe_print(
        f"Upcoming Renewals (as of {renewals['as_of']}, {curr})\n"
        f"  Due <=14d (Next Payday) : {renewals['total_14d_fmt']} ({renewals['count_14d']} charges)\n"
        f"  Next 30 Days            : {renewals['total_30d_fmt']} ({renewals['count_30d']} charges)\n"
        f"  Next 60 Days            : {renewals['total_60d_fmt']} ({renewals['count_60d']} charges)\n"
        f"  Next 90 Days            : {renewals['total_90d_fmt']} ({renewals['count_90d']} charges)"
    )
    for ev in renewals["events"]:
        soon = " [DUE SOON]" if ev["due_soon"] else ""
        _safe_print(
            f"  - {ev['due_date']} ({ev['due_label']:<7}) {str(ev['merchant']):<22} "
            f"{str(ev['amount_fmt']):>12}  {ev['cadence_label']}{soon}"
        )
    if renewals["annual_hints"]:
        _safe_print(
            f"\nAnnual-vs-Monthly Est. Savings Hints (Total est. {renewals['total_est_annual_savings_fmt']}/yr):"
        )
        for h in renewals["annual_hints"]:
            _safe_print(
                f"  - {str(h['merchant']):<22} save ~{h['est_savings_fmt']}/yr ({h['hint']})"
            )
    return 0


def _cmd_anomalies(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    personal, _, _ = partition_personal_transactions(
        store.list_transactions(), include_reimbursable=bool(args.include_reimbursable)
    )
    if args.account:
        acct_lc = args.account.strip().lower()
        personal = [t for t in personal if t["account_label"].lower() == acct_lc]
    anomalies = detect_anomalies(personal, currency=curr, month_filter=args.month or "")
    _safe_print(
        f"Unusual-Spend Anomaly Alerts: {anomalies['count']} "
        f"(>{anomalies['threshold_multiplier']}x category median, >={anomalies['min_samples']} debits)"
    )
    for a in anomalies["alerts"]:
        _safe_print(
            f"  - {a['txn_date']} {str(a['merchant']):<22} {str(a['amount_fmt']):>12}  "
            f"[{a['category']}] {a['explanation']}"
        )
    return 0


def _cmd_tag(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    reimb = None if args.reimbursable is None else (args.reimbursable == "on")
    trf = None if args.transfer is None else (args.transfer == "on")
    if args.account is None and reimb is None and trf is None and args.category is None:
        _safe_print("[ERROR] Specify at least one of --account, --reimbursable, --transfer, or --category.", file=sys.stderr)
        return 1
    try:
        updated = store.update_transaction(
            args.id,
            category=args.category,
            account_label=args.account,
            is_reimbursable=reimb,
            is_transfer=trf,
        )
    except ValueError as exc:
        _safe_print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    if not updated:
        _safe_print(f"[ERROR] Transaction #{args.id} not found.", file=sys.stderr)
        return 1
    _safe_print(
        f"[OK] Updated #{updated['id']} {updated['merchant']}: "
        f"account={updated['account_label']}, category={updated['category']}, "
        f"reimbursable={updated['is_reimbursable']}, transfer={updated['is_transfer']}"
    )
    return 0


def _cmd_duplicates(args: argparse.Namespace) -> int:
    store = _open_store(args.data_dir)
    curr = normalize_currency_code(args.currency) if args.currency else store.get_currency()
    personal, _, _ = partition_personal_transactions(store.list_transactions())
    dups = detect_duplicates(personal, currency=curr)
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
        txns = store.list_transactions(month=args.month or "", account=args.account or "")
        out_path.write_text(export_transactions_csv(txns), encoding="utf-8")
        _safe_print(f"[OK] Exported {len(txns)} transactions to {out_path}")
    else:
        report = build_full_report(
            store,
            currency=curr,
            month=args.month or "",
            include_reimbursable=bool(args.include_reimbursable),
            account=args.account or "",
        )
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
    p_imp.add_argument("--account", default=DEFAULT_ACCOUNT_LABEL, help="Account tag (default: Main Account).")
    p_imp.add_argument(
        "--pdf-password",
        default=None,
        help="Optional password for encrypted PDFs (memory-only; leave blank for interactive prompt).",
    )
    p_imp.add_argument("--data-dir", default=None)
    p_imp.set_defaults(func=_cmd_import)

    p_sum = sub.add_parser("summary", help="Print cashflow, MoM delta, and category breakdown.")
    p_sum.add_argument("--month", default="", help="Optional month filter (YYYY-MM).")
    p_sum.add_argument("--account", default="", help="Optional account label filter.")
    p_sum.add_argument("--include-reimbursable", action="store_true", help="Include reimbursable expenses.")
    p_sum.add_argument("--currency", choices=curr_choices, default=None)
    p_sum.add_argument("--data-dir", default=None)
    p_sum.set_defaults(func=_cmd_summary)

    p_sub = sub.add_parser("subscriptions", help="Detect recurring subscriptions and price hikes.")
    p_sub.add_argument("--currency", choices=curr_choices, default=None)
    p_sub.add_argument("--data-dir", default=None)
    p_sub.set_defaults(func=_cmd_subscriptions)

    p_ren = sub.add_parser("renewals", help="Project upcoming renewals over 30/60/90 days.")
    p_ren.add_argument("--as-of", default="", help="Optional reference date (YYYY-MM-DD).")
    p_ren.add_argument("--account", default="", help="Optional account label filter.")
    p_ren.add_argument("--currency", choices=curr_choices, default=None)
    p_ren.add_argument("--data-dir", default=None)
    p_ren.set_defaults(func=_cmd_renewals)

    p_ano = sub.add_parser("anomalies", help="Flag unusual debits >2.5x category median.")
    p_ano.add_argument("--month", default="", help="Optional month filter (YYYY-MM).")
    p_ano.add_argument("--account", default="", help="Optional account label filter.")
    p_ano.add_argument("--include-reimbursable", action="store_true")
    p_ano.add_argument("--currency", choices=curr_choices, default=None)
    p_ano.add_argument("--data-dir", default=None)
    p_ano.set_defaults(func=_cmd_anomalies)

    p_tag = sub.add_parser("tag", help="Edit a transaction's account, category, reimbursable, or transfer flag.")
    p_tag.add_argument("id", type=int, help="Transaction ID.")
    p_tag.add_argument("--account", default=None, help="New account label.")
    p_tag.add_argument("--category", choices=list(DEFAULT_CATEGORIES), default=None)
    p_tag.add_argument("--reimbursable", choices=("on", "off"), default=None)
    p_tag.add_argument("--transfer", choices=("on", "off"), default=None)
    p_tag.add_argument("--data-dir", default=None)
    p_tag.set_defaults(func=_cmd_tag)

    p_dup = sub.add_parser("duplicates", help="Detect duplicate / double charges within 48 hours.")
    p_dup.add_argument("--currency", choices=curr_choices, default=None)
    p_dup.add_argument("--data-dir", default=None)
    p_dup.set_defaults(func=_cmd_duplicates)

    p_exp = sub.add_parser("export", help="Export transactions CSV (formula-safe) or JSON summary.")
    p_exp.add_argument("--format", choices=("csv", "json"), required=True)
    p_exp.add_argument("--output", required=True, help="Output file path.")
    p_exp.add_argument("--month", default="", help="Optional month filter (YYYY-MM).")
    p_exp.add_argument("--account", default="", help="Optional account label filter.")
    p_exp.add_argument("--include-reimbursable", action="store_true")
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
