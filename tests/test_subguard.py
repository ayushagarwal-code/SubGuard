"""Comprehensive test suite for SubGuard v1.2.0."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

from subguard import __version__
from subguard.analyzer import (
    build_cashflow_summary,
    build_full_report,
    build_mom_comparison,
    build_upcoming_renewals,
    detect_anomalies,
    detect_duplicates,
    detect_subscriptions,
    export_summary_json,
    export_transactions_csv,
)
from subguard.categorizer import categorize_transaction
from subguard.cli import main as cli_main
from subguard.money import (
    allocate_percentages_tenths,
    format_minor,
    minor_to_decimal,
    parse_amount_to_minor,
    sanitize_csv_cell,
)
from subguard.parser import (
    PDF_BACKEND,
    PdfPasswordError,
    PdfPasswordRequiredError,
    TransactionDraft,
    generate_demo_bundle,
    generate_demo_csv,
    normalize_merchant,
    parse_csv_bytes,
    parse_date,
    parse_pdf_bytes,
)
from subguard.store import SubGuardStore
from subguard.web import _resource_base_dir, create_app, is_loopback_host

REPO_ROOT = Path(__file__).resolve().parent.parent


def _build_minimal_pdf(lines: list[str]) -> bytes:
    """Build a valid minimal single-page PDF containing extractable text lines."""
    def _pdf_escape(text: str) -> str:
        return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    content_parts = ["BT", "/F1 10 Tf", "40 760 Td", "14 TL"]
    for idx, line in enumerate(lines):
        escaped = _pdf_escape(line)
        if idx == 0:
            content_parts.append(f"({escaped}) Tj")
        else:
            content_parts.append(f"T* ({escaped}) Tj")
    content_parts.append("ET")
    stream_bytes = "\n".join(content_parts).encode("latin-1")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    buf = io.BytesIO()
    buf.write(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(buf.tell())
        buf.write(obj)
    xref_pos = buf.tell()
    buf.write(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.write(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.write(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.write(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return buf.getvalue()


def _encrypt_pdf(raw_pdf: bytes, password: str, use_128bit: bool = True) -> bytes:
    """Encrypt a minimal PDF using whichever backend (pypdf or PyPDF2) is installed."""
    if PDF_BACKEND == "pypdf":
        from pypdf import PdfReader, PdfWriter
    else:
        from PyPDF2 import PdfReader, PdfWriter
    reader = PdfReader(io.BytesIO(raw_pdf))
    writer = PdfWriter()
    for page in reader.pages:
        writer.add_page(page)
    writer.encrypt(password, use_128bit=use_128bit)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _assert_no_floats(obj: object, path: str = "root") -> None:
    if isinstance(obj, float):
        raise AssertionError(f"Unexpected binary float at {path}: {obj!r}")
    if isinstance(obj, dict):
        for k, v in obj.items():
            _assert_no_floats(v, f"{path}.{k}")
    elif isinstance(obj, list):
        for idx, v in enumerate(obj):
            _assert_no_floats(v, f"{path}[{idx}]")


class MoneyMathTests(unittest.TestCase):
    def test_decimal_exactness_no_float_drift(self) -> None:
        a, _, _ = parse_amount_to_minor("0.10")
        b, _, _ = parse_amount_to_minor("0.20")
        self.assertEqual(a + b, 30)
        self.assertEqual(minor_to_decimal(a + b), Decimal("0.30"))
        self.assertEqual(format_minor(a + b, "USD"), "$0.30")

    def test_parse_amount_formats(self) -> None:
        self.assertEqual(parse_amount_to_minor("₹1,250.50"), (125050, False, None))
        self.assertEqual(parse_amount_to_minor("Rs. 1,00,000.25"), (10000025, False, None))
        self.assertEqual(parse_amount_to_minor("Rs.100"), (10000, False, None))
        self.assertEqual(parse_amount_to_minor("US$ 25.00"), (2500, False, None))
        self.assertEqual(parse_amount_to_minor("€1.250,50"), (125050, False, None))
        self.assertEqual(parse_amount_to_minor("£49,99"), (4999, False, None))
        self.assertEqual(parse_amount_to_minor("(125.00)"), (12500, True, None))
        self.assertEqual(parse_amount_to_minor("649.00 DR"), (64900, False, "debit"))
        self.assertEqual(parse_amount_to_minor("75000.00 CR"), (7500000, False, "credit"))
        self.assertEqual(parse_amount_to_minor("\u221219.99"), (1999, True, None))
        self.assertEqual(parse_amount_to_minor("42.50-"), (4250, True, None))
        with self.assertRaises(ValueError):
            parse_amount_to_minor("N/A")
        with self.assertRaises(ValueError):
            parse_amount_to_minor("NaN")

    def test_currency_formatting_grouping(self) -> None:
        self.assertEqual(format_minor(12345678, "INR"), "₹1,23,456.78")
        self.assertEqual(format_minor(12345678, "USD"), "$123,456.78")
        self.assertEqual(format_minor(-5000, "EUR", signed=True), "-€50.00")
        self.assertEqual(format_minor(5000, "GBP", signed=True), "+£50.00")

    def test_largest_remainder_shares_sum_to_100(self) -> None:
        for sample in ([1, 1, 1], [10, 20, 30, 41], [7, 13, 19, 23, 29], [500]):
            shares = allocate_percentages_tenths(sample)
            self.assertEqual(sum(shares, Decimal("0.0")), Decimal("100.0"))
        self.assertEqual(allocate_percentages_tenths([0, 0]), [Decimal("0.0"), Decimal("0.0")])


class ParserTests(unittest.TestCase):
    def test_normalize_merchant_upi_and_brands(self) -> None:
        self.assertEqual(
            normalize_merchant("UPI/6091002211/NETFLIX/netflix@axis/AutoPay"), "Netflix"
        )
        self.assertEqual(normalize_merchant("AMZN MKTP IN*9X2K1 ELECTRONICS"), "Amazon")
        self.assertEqual(normalize_merchant("AMAZON REFUND ORDER #4P8Q9"), "Amazon Refund")
        self.assertEqual(normalize_merchant("UPI/6101001/SWIGGY*INSTAMART/ybl"), "Swiggy Instamart")
        self.assertEqual(normalize_merchant("OPENAI *CHATGPT PLUS"), "ChatGPT Plus")

    def test_parse_dates_multiple_formats(self) -> None:
        self.assertEqual(parse_date("2026-12-05"), "2026-12-05")
        self.assertEqual(parse_date("05/12/2026"), "2026-12-05")
        self.assertEqual(parse_date("12/25/2026"), "2026-12-25")
        self.assertEqual(parse_date("05-Dec-2026"), "2026-12-05")
        self.assertEqual(parse_date("Dec 5, 2026"), "2026-12-05")
        self.assertEqual(parse_date("05/12/2026 14:22:10"), "2026-12-05")
        self.assertIsNone(parse_date("31/02/2026"))

    def test_csv_utf8_bom_semicolon_separate_debit_credit(self) -> None:
        raw = (
            "\ufeffTxn Date;Narration;Withdrawal Amt;Deposit Amt\n"
            "01/11/2026;Salary Acme Tech Payroll;;₹75,000.00\n"
            "03/11/2026;UPI/123456/NETFLIX/pay@axis;₹649.00;\n"
            "Closing Balance;;;₹74,351.00\n"
        ).encode("utf-8")
        res = parse_csv_bytes(raw)
        self.assertEqual(res.detected_delimiter, ";")
        self.assertEqual(res.detected_currency, "INR")
        self.assertEqual(len(res.transactions), 2)
        self.assertEqual(res.skipped_rows, 1)
        self.assertEqual(res.transactions[0].direction, "credit")
        self.assertEqual(res.transactions[0].amount_minor, 7500000)
        self.assertEqual(res.transactions[1].merchant, "Netflix")
        self.assertEqual(res.transactions[1].direction, "debit")

    def test_csv_cp1252_tab_signed_amount_and_preamble(self) -> None:
        raw = (
            "Bank Statement Export\n"
            "Account Holder: Alex\n"
            "Value Date\tParticulars\tAmount\n"
            "2026-11-01\tCafé Bistro\t-€12.50\n"
            "2026-11-02\tPayroll Deposit\t+€2,500.00\n"
        ).encode("cp1252")
        res = parse_csv_bytes(raw, default_currency="EUR")
        self.assertEqual(res.detected_delimiter, "\t")
        self.assertEqual(res.detected_encoding, "cp1252")
        self.assertEqual(res.detected_currency, "EUR")
        self.assertEqual(len(res.transactions), 2)
        self.assertEqual(res.transactions[0].direction, "debit")
        self.assertEqual(res.transactions[0].amount_minor, 1250)
        self.assertEqual(res.transactions[1].direction, "credit")
        self.assertEqual(res.transactions[1].amount_minor, 250000)

    def test_csv_single_unsigned_amount_warns(self) -> None:
        raw = b"Date,Description,Amount\n2026-11-10,Coffee Shop,4.50\n"
        res = parse_csv_bytes(raw, default_currency="USD")
        self.assertEqual(len(res.transactions), 1)
        self.assertEqual(res.transactions[0].direction, "debit")
        self.assertTrue(any("unsigned" in w.lower() for w in res.warnings))

    def test_pdf_statement_extraction_via_shim(self) -> None:
        self.assertIn(PDF_BACKEND, ("pypdf", "PyPDF2"))
        pdf_bytes = _build_minimal_pdf(
            [
                "Statement of Account - Alex",
                "01/11/2026 SALARY ACME TECH PAYROLL 75,000.00 CR 85,000.00",
                "03/11/2026 UPI/123456/NETFLIX/pay@axis 649.00 DR 84,351.00",
                "05/11/2026 SPOTIFY PREMIUM -119.00 84,232.00",
            ]
        )
        res = parse_pdf_bytes(pdf_bytes, default_currency="INR")
        self.assertEqual(res.file_type, "pdf")
        self.assertEqual(len(res.transactions), 3)
        self.assertEqual(res.transactions[0].direction, "credit")
        self.assertEqual(res.transactions[0].amount_minor, 7500000)
        self.assertEqual(res.transactions[1].merchant, "Netflix")
        self.assertEqual(res.transactions[1].direction, "debit")
        self.assertEqual(res.transactions[1].amount_minor, 64900)
        self.assertEqual(res.transactions[2].merchant, "Spotify")
        self.assertEqual(res.transactions[2].direction, "debit")


class StoreAndAnalyticsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.store = SubGuardStore(data_dir=self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_reimport_dedup_preserves_legitimate_same_day_double_charge(self) -> None:
        drafts = [
            TransactionDraft("2026-12-12", "POS BLUETOKEN COFFEE", "BlueToken Coffee", 34000, "debit", "INR"),
            TransactionDraft("2026-12-12", "POS BLUETOKEN COFFEE", "BlueToken Coffee", 34000, "debit", "INR"),
        ]
        first = self.store.import_drafts(drafts, "stmt.csv", "csv", "INR")
        self.assertEqual(first["inserted_rows"], 2)
        self.assertEqual(first["duplicate_rows"], 0)

        second = self.store.import_drafts(drafts, "stmt.csv", "csv", "INR")
        self.assertEqual(second["inserted_rows"], 0)
        self.assertEqual(second["duplicate_rows"], 2)
        self.assertEqual(len(self.store.list_transactions()), 2)

        dups = detect_duplicates(self.store.list_transactions(), currency="INR")
        self.assertEqual(dups["count"], 1)
        self.assertEqual(dups["potential_recovery_minor"], 34000)

    def test_subscription_cadences_price_hike_and_state(self) -> None:
        txns = [
            # Monthly with >2% hike (649 -> 799)
            {"id": 1, "txn_date": "2026-09-03", "merchant": "Netflix", "amount_minor": 64900, "direction": "debit", "category": "Subscriptions"},
            {"id": 2, "txn_date": "2026-10-03", "merchant": "Netflix", "amount_minor": 64900, "direction": "debit", "category": "Subscriptions"},
            {"id": 3, "txn_date": "2026-11-03", "merchant": "Netflix", "amount_minor": 79900, "direction": "debit", "category": "Subscriptions"},
            # Monthly with <=2% change (100.00 -> 102.00) must NOT flag hike
            {"id": 4, "txn_date": "2026-10-01", "merchant": "MinorPlan", "amount_minor": 10000, "direction": "debit", "category": "Subscriptions"},
            {"id": 5, "txn_date": "2026-11-01", "merchant": "MinorPlan", "amount_minor": 10200, "direction": "debit", "category": "Subscriptions"},
            # Quarterly
            {"id": 6, "txn_date": "2026-09-07", "merchant": "DomainHost Pro", "amount_minor": 120000, "direction": "debit", "category": "Subscriptions"},
            {"id": 7, "txn_date": "2026-12-07", "merchant": "DomainHost Pro", "amount_minor": 120000, "direction": "debit", "category": "Subscriptions"},
            # Weekly with accidental duplicate same-day charge (must still detect weekly!)
            {"id": 8, "txn_date": "2026-11-01", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            {"id": 9, "txn_date": "2026-11-01", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            {"id": 10, "txn_date": "2026-11-08", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            {"id": 11, "txn_date": "2026-11-15", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            # Erratic amounts (should NOT be flagged)
            {"id": 12, "txn_date": "2026-09-10", "merchant": "RandomCafe", "amount_minor": 15000, "direction": "debit", "category": "Food & Dining"},
            {"id": 13, "txn_date": "2026-10-10", "merchant": "RandomCafe", "amount_minor": 98000, "direction": "debit", "category": "Food & Dining"},
            {"id": 14, "txn_date": "2026-11-10", "merchant": "RandomCafe", "amount_minor": 22000, "direction": "debit", "category": "Food & Dining"},
        ]
        res = detect_subscriptions(txns, states={"minorplan": {"status": "cancelled"}}, currency="INR")
        by_key = {s["merchant_key"]: s for s in res["subscriptions"]}
        self.assertIn("netflix", by_key)
        self.assertTrue(by_key["netflix"]["price_hike"])
        self.assertEqual(by_key["netflix"]["price_hike_pct"], "23.1")
        self.assertEqual(by_key["netflix"]["annual_minor"], 79900 * 12)

        self.assertIn("minorplan", by_key)
        self.assertFalse(by_key["minorplan"]["price_hike"])
        self.assertEqual(by_key["minorplan"]["status"], "cancelled")

        self.assertEqual(by_key["domainhost pro"]["cadence"], "quarterly")
        self.assertEqual(by_key["domainhost pro"]["monthly_minor"], 40000)

        self.assertEqual(by_key["mealbox"]["cadence"], "weekly")
        self.assertNotIn("randomcafe", by_key)

        # Active monthly burn excludes cancelled MinorPlan.
        self.assertEqual(res["active_count"], 3)
        self.assertEqual(res["cancelled_count"], 1)
        expected_monthly = 79900 + 40000 + round(50000 * 52 / 12)
        self.assertEqual(res["total_monthly_minor"], expected_monthly)

    def test_duplicate_detector_48h_boundary_and_no_false_positive_weekly(self) -> None:
        txns = [
            {"id": 1, "txn_date": "2026-12-01", "merchant": "CabCo", "amount_minor": 25000, "direction": "debit", "description": "ride 1"},
            {"id": 2, "txn_date": "2026-12-03", "merchant": "CabCo", "amount_minor": 25000, "direction": "debit", "description": "ride 2"},
            {"id": 3, "txn_date": "2026-12-10", "merchant": "Gym", "amount_minor": 50000, "direction": "debit", "description": "wk 1"},
            {"id": 4, "txn_date": "2026-12-17", "merchant": "Gym", "amount_minor": 50000, "direction": "debit", "description": "wk 2"},
            {"id": 5, "txn_date": "2026-12-20", "merchant": "Shop", "amount_minor": 10000, "direction": "debit", "description": "a"},
            {"id": 6, "txn_date": "2026-12-23", "merchant": "Shop", "amount_minor": 10000, "direction": "debit", "description": "b"},
        ]
        dups = detect_duplicates(txns, currency="INR")
        self.assertEqual(dups["count"], 1)
        self.assertEqual(dups["alerts"][0]["merchant"], "CabCo")
        self.assertEqual(dups["alerts"][0]["risk_level"], "medium")

    def test_custom_rules_override_and_budget_thresholds(self) -> None:
        drafts = [
            TransactionDraft("2026-12-01", "MYSTERY SHOP", "Mystery Shop", 400000, "debit", "INR"),
            TransactionDraft("2026-12-02", "MYSTERY SHOP", "Mystery Shop", 450000, "debit", "INR"),
        ]
        self.store.import_drafts(drafts, "r.csv", "csv", "INR")
        self.assertEqual(self.store.list_transactions()[0]["category"], "Other")

        self.store.upsert_rule("mystery", "Shopping", match_type="contains", recategorize=True)
        self.assertTrue(all(t["category"] == "Shopping" for t in self.store.list_transactions()))

        self.store.upsert_budget("Shopping", 1000000)
        summary = build_cashflow_summary(
            self.store.list_transactions(), self.store.list_budgets(), currency="INR"
        )
        self.assertEqual(summary["budget_alerts"][0]["status"], "warning")
        self.assertEqual(summary["budget_alerts"][0]["pct_used"], "85.0")

        self.store.upsert_budget("Shopping", 500000)
        summary2 = build_cashflow_summary(
            self.store.list_transactions(), self.store.list_budgets(), currency="INR"
        )
        self.assertEqual(summary2["budget_alerts"][0]["status"], "over")

        # Verify locked transaction stays untouched when rule changes.
        txns = self.store.list_transactions()
        self.store.update_transaction_category(int(txns[0]["id"]), "Health", create_rule=False)
        self.store.upsert_rule("mystery", "Entertainment", match_type="contains", recategorize=True)
        refreshed = {int(t["id"]): t["category"] for t in self.store.list_transactions()}
        self.assertEqual(refreshed[int(txns[0]["id"])], "Health")
        self.assertEqual(refreshed[int(txns[1]["id"])], "Entertainment")

    def test_categorizer_word_boundary(self) -> None:
        self.assertEqual(categorize_transaction("Chocolate Shop", "Dark chocolate", "debit"), "Other")
        self.assertEqual(categorize_transaction("OLA CABS", "Airport ride", "debit"), "Travel & Transport")

    def test_csv_formula_injection_neutralized_and_json_no_floats(self) -> None:
        dangerous = [
            "=SUM(A1:A2)",
            "+cmd|' /C calc'!A0",
            "-2+3",
            "@SUM(1+1)",
            "\t=1+1",
            "\r=1+1",
            "  =1+1",
        ]
        for payload in dangerous:
            self.assertTrue(sanitize_csv_cell(payload).startswith("'"), f"Missed: {payload!r}")

        exported = export_transactions_csv(
            [
                {
                    "txn_date": "2026-12-01",
                    "merchant": "=HYPERLINK(\"http://bad.example\")",
                    "description": "+1+1",
                    "direction": "debit",
                    "amount_minor": 10050,
                    "currency": "INR",
                    "category": "Other",
                    "reference": "@ref",
                }
            ]
        )
        rows = list(csv.reader(io.StringIO(exported)))
        ref_col = rows[0].index("Reference")
        self.assertTrue(rows[1][1].startswith("'="))
        self.assertTrue(rows[1][2].startswith("'+"))
        self.assertTrue(rows[1][ref_col].startswith("'@"))

        # Load demo into store and check exact JSON has ZERO floats.
        parsed = parse_csv_bytes(generate_demo_csv("INR").encode("utf-8"))
        self.store.import_drafts(parsed.transactions, "demo.csv", "demo", "INR")
        report = build_full_report(self.store, currency="INR")
        decoded = json.loads(export_summary_json(report))
        _assert_no_floats(decoded)

    def test_demo_dataset_all_currencies(self) -> None:
        for curr in ("INR", "USD", "EUR", "GBP"):
            res = parse_csv_bytes(generate_demo_csv(curr).encode("utf-8"), default_currency=curr)
            self.assertEqual(res.detected_currency, curr)
            txns = [
                {
                    "id": i,
                    "txn_date": d.txn_date,
                    "description": d.description,
                    "merchant": d.merchant,
                    "amount_minor": d.amount_minor,
                    "direction": d.direction,
                    "category": categorize_transaction(d.merchant, d.description, d.direction),
                }
                for i, d in enumerate(res.transactions, start=1)
            ]
            subs = detect_subscriptions(txns, currency=curr)
            dups = detect_duplicates(txns, currency=curr)
            self.assertGreaterEqual(subs["active_count"], 6, curr)
            self.assertEqual(subs["price_hike_count"], 2, curr)
            self.assertEqual(dups["count"], 2, curr)

    def test_decimal_sum_in_cashflow_with_point_one_and_two(self) -> None:
        txns = [
            {"id": 1, "txn_date": "2026-12-01", "merchant": "A", "amount_minor": 10, "direction": "debit", "category": "Other"},
            {"id": 2, "txn_date": "2026-12-02", "merchant": "B", "amount_minor": 20, "direction": "debit", "category": "Other"},
            {"id": 3, "txn_date": "2026-12-03", "merchant": "Salary", "amount_minor": 100, "direction": "credit", "category": "Income"},
        ]
        summary = build_cashflow_summary(txns, currency="USD")
        self.assertEqual(summary["total_spend"], "0.30")
        self.assertEqual(summary["total_income"], "1.00")
        self.assertEqual(summary["net_savings"], "0.70")


class WebSecurityAndApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.app = create_app(data_dir=self.tmp.name, port=5064)
        self.client = self.app.test_client()

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _get_csrf(self) -> str:
        resp = self.client.get("/", headers={"Host": "127.0.0.1:5064"})
        self.assertEqual(resp.status_code, 200)
        html = resp.get_data(as_text=True)
        match = re.search(r'<meta name="csrf-token" content="([^"]+)"', html)
        self.assertIsNotNone(match)
        return match.group(1)

    def test_security_headers_csp_cookies_and_host_allowlist(self) -> None:
        bad_host = self.client.get("/", headers={"Host": "evil.example"})
        self.assertEqual(bad_host.status_code, 403)

        resp = self.client.get("/", headers={"Host": "127.0.0.1:5064"})
        self.assertEqual(resp.status_code, 200)
        csp = resp.headers.get("Content-Security-Policy", "")
        self.assertIn("default-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertNotIn("unsafe-eval", csp)
        self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertIn("no-store", resp.headers.get("Cache-Control", ""))
        set_cookie = resp.headers.get("Set-Cookie", "")
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Strict", set_cookie)

    def test_csrf_and_origin_enforcement(self) -> None:
        token = self._get_csrf()
        no_csrf = self.client.post(
            "/api/demo",
            headers={"Host": "127.0.0.1:5064"},
            json={"currency": "INR"},
        )
        self.assertEqual(no_csrf.status_code, 403)

        bad_origin = self.client.post(
            "/api/demo",
            headers={
                "Host": "127.0.0.1:5064",
                "X-CSRF-Token": token,
                "Origin": "https://attacker.example",
            },
            json={"currency": "INR"},
        )
        self.assertEqual(bad_origin.status_code, 403)

        ok = self.client.post(
            "/api/demo",
            headers={
                "Host": "127.0.0.1:5064",
                "X-CSRF-Token": token,
                "Origin": "http://127.0.0.1:5064",
            },
            json={"currency": "USD"},
        )
        self.assertEqual(ok.status_code, 200)

    def test_zero_inline_styles_and_zero_innerhtml(self) -> None:
        html = self.client.get("/", headers={"Host": "127.0.0.1:5064"}).get_data(as_text=True)
        self.assertNotRegex(html, r'\bstyle\s*=')
        self.assertNotRegex(html, r'<script(?![^>]*\bsrc=)[^>]*>')
        self.assertNotRegex(html, r'\bon[a-z]+\s*=')
        self.assertIn('/static/theme.js', html)
        self.assertIn('data-theme="light"', html)
        self.assertIn('id="btn-theme-toggle"', html)

        for js_name in ("app.js", "theme.js"):
            js_src = (REPO_ROOT / "subguard" / "static" / js_name).read_text(encoding="utf-8")
            for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", ".style.", "eval("):
                self.assertNotIn(forbidden, js_src, f"{forbidden} found in {js_name}")

        css_src = (REPO_ROOT / "subguard" / "static" / "styles.css").read_text(encoding="utf-8")
        favicon_src = (REPO_ROOT / "subguard" / "static" / "favicon.svg").read_text(encoding="utf-8")
        self.assertIn("prefers-reduced-motion", css_src)
        self.assertIn('data-theme="dark"', css_src)
        self.assertIn("tabular-nums", css_src)
        for asset_name, content in (("index.html", html), ("styles.css", css_src), ("favicon.svg", favicon_src)):
            self.assertNotIn("#0f172a", content.lower(), f"Generic navy found in {asset_name}")
            self.assertNotIn("#0b1019", content.lower(), f"Old navy found in {asset_name}")

        theme_resp = self.client.get("/static/theme.js", headers={"Host": "127.0.0.1:5064"})
        try:
            self.assertEqual(theme_resp.status_code, 200)
        finally:
            theme_resp.close()

    def test_end_to_end_api_and_upload_validation(self) -> None:
        token = self._get_csrf()
        hdrs = {"Host": "127.0.0.1:5064", "X-CSRF-Token": token}

        # Reject invalid extension
        bad_ext = self.client.post(
            "/api/import",
            headers=hdrs,
            data={"file": (io.BytesIO(b"hello"), "malware.exe")},
            content_type="multipart/form-data",
        )
        self.assertEqual(bad_ext.status_code, 400)

        # Import valid CSV containing XSS attempt
        xss_csv = (
            "Date,Description,Amount\n"
            "2026-12-01,<script>alert(1)</script>,-99.95\n"
        ).encode("utf-8")
        up = self.client.post(
            "/api/import",
            headers=hdrs,
            data={"file": (io.BytesIO(xss_csv), "xss.csv"), "currency": "USD"},
            content_type="multipart/form-data",
        )
        self.assertEqual(up.status_code, 200)
        self.assertEqual(up.get_json()["import"]["inserted_rows"], 1)

        # Re-upload skips duplicate
        up2 = self.client.post(
            "/api/import",
            headers=hdrs,
            data={"file": (io.BytesIO(xss_csv), "xss.csv"), "currency": "USD"},
            content_type="multipart/form-data",
        )
        self.assertEqual(up2.get_json()["import"]["inserted_rows"], 0)
        self.assertEqual(up2.get_json()["import"]["duplicate_rows"], 1)

        # Load demo, budget, rule, export CSV/JSON, and clear guard
        self.assertEqual(self.client.post("/api/demo", headers=hdrs, json={"currency": "INR"}).status_code, 200)
        self.assertEqual(
            self.client.post("/api/budgets", headers=hdrs, json={"category": "Food & Dining", "limit": "2000"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/rules", headers=hdrs, json={"pattern": "BlueToken Coffee", "category": "Entertainment", "match_type": "exact"}
            ).status_code,
            200,
        )

        dash = self.client.get("/api/dashboard", headers={"Host": "127.0.0.1:5064"}).get_json()
        self.assertEqual(dash["summary"]["category_share_sum_pct"], "100.0")
        _assert_no_floats(dash)

        csv_exp = self.client.get("/api/export/csv", headers={"Host": "127.0.0.1:5064"})
        self.assertEqual(csv_exp.status_code, 200)
        self.assertIn("attachment;", csv_exp.headers.get("Content-Disposition", ""))

        json_exp = self.client.get("/api/export/json", headers={"Host": "127.0.0.1:5064"})
        self.assertEqual(json_exp.status_code, 200)
        _assert_no_floats(json.loads(json_exp.get_data(as_text=True)))

        # Clear without confirm rejected
        self.assertEqual(self.client.post("/api/clear", headers=hdrs, json={}).status_code, 400)
        self.assertEqual(self.client.post("/api/clear", headers=hdrs, json={"confirm": True}).status_code, 200)
        empty_dash = self.client.get("/api/dashboard", headers={"Host": "127.0.0.1:5064"}).get_json()
        self.assertEqual(empty_dash["summary"]["transaction_count"], 0)

    def test_loopback_host_check_and_pyinstaller_resource_dir(self) -> None:
        self.assertTrue(is_loopback_host("127.0.0.1"))
        self.assertTrue(is_loopback_host("localhost"))
        self.assertTrue(is_loopback_host("::1"))
        self.assertFalse(is_loopback_host("0.0.0.0"))
        self.assertFalse(is_loopback_host("192.168.1.50"))

        with tempfile.TemporaryDirectory() as fake_meipass:
            pkg_dir = Path(fake_meipass) / "subguard"
            pkg_dir.mkdir()
            with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
                sys, "_MEIPASS", fake_meipass, create=True
            ):
                self.assertEqual(_resource_base_dir(), pkg_dir)


class CliSmokeTests(unittest.TestCase):
    def test_cli_demo_summary_subs_dups_export_and_loopback_refusal(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            csv_out = Path(tmpdir) / "out.csv"
            json_out = Path(tmpdir) / "out.json"
            self.assertEqual(cli_main(["demo", "--currency", "INR", "--data-dir", tmpdir]), 0)
            self.assertEqual(cli_main(["summary", "--data-dir", tmpdir]), 0)
            self.assertEqual(cli_main(["subscriptions", "--data-dir", tmpdir]), 0)
            self.assertEqual(cli_main(["duplicates", "--data-dir", tmpdir]), 0)
            self.assertEqual(
                cli_main(["export", "--format", "csv", "--output", str(csv_out), "--data-dir", tmpdir]),
                0,
            )
            self.assertEqual(
                cli_main(["export", "--format", "json", "--output", str(json_out), "--data-dir", tmpdir]),
                0,
            )
            self.assertTrue(csv_out.is_file() and csv_out.stat().st_size > 100)
            _assert_no_floats(json.loads(json_out.read_text(encoding="utf-8")))
            # Non-loopback web bind refused
            self.assertEqual(
                cli_main(["web", "--host", "0.0.0.0", "--no-browser", "--data-dir", tmpdir]),
                2,
            )

    def test_cli_cp1252_stdout_does_not_crash_on_rupee(self) -> None:
        import io

        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(cli_main(["demo", "--currency", "INR", "--data-dir", tmpdir]), 0)
            raw = io.BytesIO()
            cp1252_out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
            with mock.patch.object(sys, "stdout", cp1252_out):
                self.assertEqual(cli_main(["summary", "--data-dir", tmpdir]), 0)
                self.assertEqual(cli_main(["subscriptions", "--data-dir", tmpdir]), 0)
                self.assertEqual(cli_main(["duplicates", "--data-dir", tmpdir]), 0)
            cp1252_out.flush()
            decoded = raw.getvalue().decode("cp1252")
            self.assertIn("Total Income", decoded)
            self.assertIn("Detected Subscriptions", decoded)
            self.assertIn("Duplicate Charge Alerts", decoded)

    def test_cli_version_subprocess(self) -> None:
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "subguard", "--version"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0)
        self.assertIn(__version__, proc.stdout)
        self.assertEqual(__version__, "1.2.3")


class EncryptedPdfTests(unittest.TestCase):
    def setUp(self) -> None:
        self.secret = "S3cr3t!Bank#2026"
        self.wrong = "Wr0ng!Pass#9999"
        base_pdf = _build_minimal_pdf(
            [
                "Statement of Account - Alex",
                "01/12/2026 SALARY ACME TECH PAYROLL 78,500.00 CR 90,000.00",
                "03/12/2026 UPI/123456/NETFLIX/pay@axis 799.00 DR 89,201.00",
            ]
        )
        self.encrypted = _encrypt_pdf(base_pdf, self.secret, use_128bit=True)

    def test_encrypted_pdf_decrypt_correct_wrong_and_missing(self) -> None:
        # Missing password -> PdfPasswordRequiredError
        with self.assertRaises(PdfPasswordRequiredError) as missing_ctx:
            parse_pdf_bytes(self.encrypted, default_currency="INR")
        self.assertNotIn(self.secret, str(missing_ctx.exception))

        # Wrong password -> PdfPasswordError, never echoed
        with self.assertRaises(PdfPasswordError) as wrong_ctx:
            parse_pdf_bytes(self.encrypted, default_currency="INR", pdf_password=self.wrong)
        self.assertNotIn(self.wrong, str(wrong_ctx.exception))
        self.assertNotIn(self.secret, str(wrong_ctx.exception))

        # Correct password -> extracts transactions cleanly
        res = parse_pdf_bytes(self.encrypted, default_currency="INR", pdf_password=self.secret)
        self.assertEqual(len(res.transactions), 2)
        self.assertEqual(res.transactions[0].direction, "credit")
        self.assertEqual(res.transactions[1].merchant, "Netflix")
        self.assertEqual(res.transactions[1].amount_minor, 79900)
        for warning in res.warnings:
            self.assertNotIn(self.secret, warning)

    def test_encrypted_pdf_length_limit_and_unsupported_algorithm(self) -> None:
        with self.assertRaises(ValueError):
            parse_pdf_bytes(self.encrypted, pdf_password="x" * 300)

        with mock.patch("subguard.parser._PdfReader") as mock_reader_cls:
            fake_reader = mock.MagicMock()
            fake_reader.is_encrypted = True
            fake_reader.decrypt.side_effect = NotImplementedError(
                f"only algorithm code 5 supported for {self.secret}"
            )
            mock_reader_cls.return_value = fake_reader
            with self.assertRaises(ValueError) as ctx:
                parse_pdf_bytes(b"%PDF-1.4 fake", pdf_password=self.secret)
            self.assertIn("unsupported encryption", str(ctx.exception).lower())
            self.assertNotIn(self.secret, str(ctx.exception))

    def test_web_encrypted_pdf_memory_only_and_never_persisted(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(data_dir=tmpdir, port=5064)
            client = app.test_client()
            html = client.get("/", headers={"Host": "127.0.0.1:5064"}).get_data(as_text=True)
            self.assertIn('id="pdf-password"', html)
            self.assertIn('type="password"', html)
            self.assertIn('autocomplete="off"', html)
            token = re.search(r'<meta name="csrf-token" content="([^"]+)"', html).group(1)
            hdrs = {"Host": "127.0.0.1:5064", "X-CSRF-Token": token}

            # Missing password
            r_missing = client.post(
                "/api/import",
                headers=hdrs,
                data={"file": (io.BytesIO(self.encrypted), "locked.pdf"), "currency": "INR"},
                content_type="multipart/form-data",
            )
            self.assertEqual(r_missing.status_code, 400)
            self.assertTrue(r_missing.get_json()["needs_password"])

            # Wrong password never echoed
            r_wrong = client.post(
                "/api/import",
                headers=hdrs,
                data={
                    "file": (io.BytesIO(self.encrypted), "locked.pdf"),
                    "currency": "INR",
                    "pdf_password": self.wrong,
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(r_wrong.status_code, 400)
            self.assertTrue(r_wrong.get_json()["needs_password"])
            self.assertNotIn(self.wrong, r_wrong.get_data(as_text=True))

            # Correct password unlocks and never stores password in SQLite
            r_ok = client.post(
                "/api/import",
                headers=hdrs,
                data={
                    "file": (io.BytesIO(self.encrypted), "locked.pdf"),
                    "currency": "INR",
                    "account_label": "HDFC Checking",
                    "pdf_password": self.secret,
                },
                content_type="multipart/form-data",
            )
            self.assertEqual(r_ok.status_code, 200)
            self.assertEqual(r_ok.get_json()["import"]["inserted_rows"], 2)
            self.assertNotIn(self.secret, r_ok.get_data(as_text=True))

            db_bytes = (Path(tmpdir) / "subguard.sqlite3").read_bytes()
            self.assertNotIn(self.secret.encode("utf-8"), db_bytes)
            self.assertNotIn(self.wrong.encode("utf-8"), db_bytes)

    def test_cli_encrypted_pdf_flag_and_getpass_prompt(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = Path(tmpdir) / "secure.pdf"
            pdf_path.write_bytes(self.encrypted)

            # Wrong --pdf-password returns 1 and never echoes password
            err_buf = io.StringIO()
            with mock.patch.object(sys, "stderr", err_buf):
                rc = cli_main(["import", str(pdf_path), "--pdf-password", self.wrong, "--data-dir", tmpdir])
            self.assertEqual(rc, 1)
            self.assertNotIn(self.wrong, err_buf.getvalue())

            # Interactive prompt via getpass
            with mock.patch.object(sys.stdin, "isatty", return_value=True), mock.patch(
                "subguard.cli.getpass.getpass", return_value=self.secret
            ):
                rc_ok = cli_main(["import", str(pdf_path), "--account", "Salary Bank", "--data-dir", tmpdir])
            self.assertEqual(rc_ok, 0)
            db_bytes = (Path(tmpdir) / "subguard.sqlite3").read_bytes()
            self.assertNotIn(self.secret.encode("utf-8"), db_bytes)


class RenewalsAndInsightsTests(unittest.TestCase):
    def test_upcoming_renewals_30_60_90_month_clamping_and_annual_hints(self) -> None:
        txns = [
            # Monthly on 31st -> clamps to Feb 28 and Mar 31 cleanly
            {"id": 1, "txn_date": "2026-10-31", "merchant": "StreamX", "amount_minor": 100000, "direction": "debit", "category": "Subscriptions"},
            {"id": 2, "txn_date": "2026-11-30", "merchant": "StreamX", "amount_minor": 100000, "direction": "debit", "category": "Subscriptions"},
            {"id": 3, "txn_date": "2026-12-31", "merchant": "StreamX", "amount_minor": 100000, "direction": "debit", "category": "Subscriptions"},
            # Weekly -> hits multiple times in 30/60/90
            {"id": 4, "txn_date": "2026-12-10", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            {"id": 5, "txn_date": "2026-12-17", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            {"id": 6, "txn_date": "2026-12-24", "merchant": "MealBox", "amount_minor": 50000, "direction": "debit", "category": "Food & Dining"},
            # Cancelled -> excluded
            {"id": 7, "txn_date": "2026-11-05", "merchant": "OldApp", "amount_minor": 49900, "direction": "debit", "category": "Subscriptions"},
            {"id": 8, "txn_date": "2026-12-05", "merchant": "OldApp", "amount_minor": 49900, "direction": "debit", "category": "Subscriptions"},
            # Stale (>400d old monthly) -> skipped
            {"id": 9, "txn_date": "2024-01-01", "merchant": "AncientSub", "amount_minor": 29900, "direction": "debit", "category": "Subscriptions"},
            {"id": 10, "txn_date": "2024-02-01", "merchant": "AncientSub", "amount_minor": 29900, "direction": "debit", "category": "Subscriptions"},
        ]
        subs = detect_subscriptions(txns, states={"oldapp": {"status": "cancelled"}}, currency="INR")
        ren = build_upcoming_renewals(subs, currency="INR", as_of="2027-01-01", payday_days=14)
        _assert_no_floats(ren)

        self.assertEqual(ren["count_90d"], len(ren["window_30"]) + len(ren["window_60"]) + len(ren["window_90"]))
        self.assertEqual(ren["count_60d"], len(ren["window_30"]) + len(ren["window_60"]))
        merchants = {e["merchant"] for e in ren["events"]}
        self.assertIn("StreamX", merchants)
        self.assertIn("MealBox", merchants)
        self.assertNotIn("OldApp", merchants)
        self.assertNotIn("AncientSub", merchants)

        streamx_dates = [e["due_date"] for e in ren["events"] if e["merchant"] == "StreamX"]
        self.assertEqual(streamx_dates, ["2027-01-31", "2027-02-28", "2027-03-31"])
        # MealBox next due 2027-01-07 (6d) and 2027-01-14 (13d) -> both due soon!
        self.assertEqual(ren["count_14d"], 2)
        self.assertEqual(ren["total_14d_minor"], 100000)

        # Annual savings hint: StreamX annual = 12,000.00 -> 16% = 1,920.00
        streamx_hint = next(h for h in ren["annual_hints"] if h["merchant"] == "StreamX")
        self.assertEqual(streamx_hint["est_savings_minor"], 192000)

    def test_mom_comparison_year_boundary_and_statuses(self) -> None:
        txns = [
            {"id": 1, "txn_date": "2025-12-05", "merchant": "A", "amount_minor": 10000, "direction": "debit", "category": "Food & Dining"},
            {"id": 2, "txn_date": "2025-12-10", "merchant": "B", "amount_minor": 5000, "direction": "debit", "category": "Entertainment"},
            {"id": 3, "txn_date": "2025-12-12", "merchant": "C", "amount_minor": 8000, "direction": "debit", "category": "Health"},
            {"id": 4, "txn_date": "2026-01-05", "merchant": "A", "amount_minor": 15000, "direction": "debit", "category": "Food & Dining"},
            {"id": 5, "txn_date": "2026-01-08", "merchant": "C", "amount_minor": 4000, "direction": "debit", "category": "Health"},
            {"id": 6, "txn_date": "2026-01-11", "merchant": "D", "amount_minor": 6000, "direction": "debit", "category": "Shopping"},
        ]
        mom = build_mom_comparison(txns, currency="USD", active_month="2026-01")
        _assert_no_floats(mom)
        self.assertTrue(mom["has_comparison"])
        self.assertEqual(mom["previous_month"], "2025-12")
        by_cat = {r["category"]: r for r in mom["categories"]}
        self.assertEqual(by_cat["Food & Dining"]["status"], "up")
        self.assertEqual(by_cat["Food & Dining"]["delta_pct"], "50.0")
        self.assertEqual(by_cat["Health"]["status"], "down")
        self.assertEqual(by_cat["Health"]["delta_pct"], "-50.0")
        self.assertEqual(by_cat["Entertainment"]["status"], "stopped")
        self.assertEqual(by_cat["Shopping"]["status"], "new")
        self.assertEqual(mom["total_delta_minor"], 2000)

    def test_anomaly_threshold_boundary_and_min_samples(self) -> None:
        txns = [
            # Only 3 debits -> must NOT flag even huge outlier
            {"id": 1, "txn_date": "2026-12-01", "merchant": "X", "amount_minor": 10000, "direction": "debit", "category": "Health"},
            {"id": 2, "txn_date": "2026-12-02", "merchant": "X", "amount_minor": 10000, "direction": "debit", "category": "Health"},
            {"id": 3, "txn_date": "2026-12-03", "merchant": "X", "amount_minor": 90000, "direction": "debit", "category": "Health"},
            # 5 debits with median 100.00 -> 250.00 (exactly 2.5x) must NOT flag; 251.00 (>2.5x) MUST flag
            {"id": 4, "txn_date": "2026-12-01", "merchant": "Cafe", "amount_minor": 10000, "direction": "debit", "category": "Food & Dining"},
            {"id": 5, "txn_date": "2026-12-02", "merchant": "Cafe", "amount_minor": 10000, "direction": "debit", "category": "Food & Dining"},
            {"id": 6, "txn_date": "2026-12-03", "merchant": "Cafe", "amount_minor": 10000, "direction": "debit", "category": "Food & Dining"},
            {"id": 7, "txn_date": "2026-12-04", "merchant": "Exact", "amount_minor": 25000, "direction": "debit", "category": "Food & Dining"},
            {"id": 8, "txn_date": "2026-12-05", "merchant": "Spike", "amount_minor": 25100, "direction": "debit", "category": "Food & Dining"},
        ]
        res = detect_anomalies(txns, currency="USD")
        _assert_no_floats(res)
        self.assertEqual(res["count"], 1)
        self.assertEqual(res["alerts"][0]["merchant"], "Spike")
        self.assertIn("2.5×", res["alerts"][0]["explanation"])


class MultiAccountMigrationAndTransfersTests(unittest.TestCase):
    def test_v1_0_0_sqlite_migration_preserves_data_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "subguard.sqlite3"
            conn = sqlite3.connect(str(db_path))
            try:
                conn.executescript(
                    """
                    CREATE TABLE imports (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        filename TEXT NOT NULL, file_type TEXT NOT NULL, currency TEXT NOT NULL,
                        total_rows INTEGER NOT NULL, inserted_rows INTEGER NOT NULL,
                        duplicate_rows INTEGER NOT NULL, skipped_rows INTEGER NOT NULL,
                        imported_at TEXT NOT NULL
                    );
                    CREATE TABLE transactions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        fingerprint TEXT NOT NULL UNIQUE,
                        import_id INTEGER REFERENCES imports(id) ON DELETE SET NULL,
                        txn_date TEXT NOT NULL, description TEXT NOT NULL, merchant TEXT NOT NULL,
                        amount_minor INTEGER NOT NULL CHECK(amount_minor >= 0),
                        direction TEXT NOT NULL CHECK(direction IN ('debit', 'credit')),
                        currency TEXT NOT NULL, category TEXT NOT NULL,
                        category_locked INTEGER NOT NULL DEFAULT 0,
                        reference TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
                    );
                    """
                )
                from subguard.store import compute_fingerprint

                fp = compute_fingerprint("2026-12-01", 64900, "debit", "netflix", 0)
                conn.execute(
                    "INSERT INTO transactions (fingerprint, txn_date, description, merchant, "
                    "amount_minor, direction, currency, category, category_locked, reference, created_at) "
                    "VALUES (?, '2026-12-01', 'NETFLIX', 'Netflix', 64900, 'debit', 'INR', 'Subscriptions', 0, '', '2026-12-01T00:00:00+00:00')",
                    (fp,),
                )
                conn.commit()
            finally:
                conn.close()

            store = SubGuardStore(data_dir=tmpdir)
            txns = store.list_transactions()
            self.assertEqual(len(txns), 1)
            self.assertEqual(txns[0]["account_label"], "Main Account")
            self.assertFalse(txns[0]["is_reimbursable"])
            self.assertFalse(txns[0]["is_transfer"])

            # Re-importing identical v1.0.0 row into Main Account deduplicates cleanly
            reimp = store.import_drafts(
                [TransactionDraft("2026-12-01", "NETFLIX", "Netflix", 64900, "debit", "INR")],
                "old.csv",
            )
            self.assertEqual(reimp["inserted_rows"], 0)
            self.assertEqual(reimp["duplicate_rows"], 1)

    def test_self_transfers_reimbursables_and_refund_not_confused(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = SubGuardStore(data_dir=tmpdir)
            # Cross-account pair within 1 day -> auto-flagged as internal self-transfer
            store.import_drafts(
                [
                    TransactionDraft("2026-12-01", "PAYROLL", "Acme Payroll", 5000000, "credit", "INR"),
                    TransactionDraft("2026-12-04", "MOVE TO VAULT", "Vault", 1000000, "debit", "INR"),
                    # Same-account refund (NOT a self-transfer!)
                    TransactionDraft("2026-12-06", "AMAZON ORDER", "Amazon", 89900, "debit", "INR"),
                    TransactionDraft("2026-12-07", "AMAZON REFUND", "Amazon Refund", 89900, "credit", "INR"),
                    # Reimbursable expense
                    TransactionDraft("2026-12-08", "CLIENT HOTEL", "City Hotel", 400000, "debit", "INR", is_reimbursable=True),
                    # Single-account keyword transfer
                    TransactionDraft("2026-12-09", "SELF TRANSFER TO FD", "FD Sweep", 500000, "debit", "INR"),
                ],
                "checking.csv",
                account_label="Main Checking",
            )
            res2 = store.import_drafts(
                [
                    TransactionDraft("2026-12-05", "FROM CHECKING", "Main Checking", 1000000, "credit", "INR"),
                ],
                "vault.csv",
                account_label="Savings Vault",
            )
            self.assertGreaterEqual(res2["auto_transfers_flagged"], 1)

            # Default summary excludes transfers (3 rows: 2 paired + 1 keyword) and reimbursable (1 row)
            summary_excl = build_cashflow_summary(store.list_transactions(), currency="INR", include_reimbursable=False)
            self.assertEqual(summary_excl["excluded_transfers_count"], 3)
            self.assertEqual(summary_excl["excluded_reimbursable_count"], 1)
            self.assertEqual(summary_excl["total_income_minor"], 5000000 + 89900)
            self.assertEqual(summary_excl["total_spend_minor"], 89900)

            # Including reimbursable adds 4000.00 to personal spend
            summary_incl = build_cashflow_summary(store.list_transactions(), currency="INR", include_reimbursable=True)
            self.assertEqual(summary_incl["total_spend_minor"], 89900 + 400000)

            # Unlock/override manual transfer=False sticks across refresh
            kw_row = next(t for t in store.list_transactions() if "FD Sweep" in str(t["merchant"]))
            updated = store.update_transaction(int(kw_row["id"]), is_transfer=False)
            self.assertFalse(updated["is_transfer"])
            self.assertTrue(updated["transfer_locked"])
            store.refresh_auto_transfers()
            reloaded = next(t for t in store.list_transactions() if int(t["id"]) == int(kw_row["id"]))
            self.assertFalse(reloaded["is_transfer"])

            # Non-default account fingerprint isolation
            store.import_drafts(
                [TransactionDraft("2026-12-10", "COFFEE", "Coffee", 25000, "debit", "INR")],
                "a.csv",
                account_label="Main Checking",
            )
            iso = store.import_drafts(
                [TransactionDraft("2026-12-10", "COFFEE", "Coffee", 25000, "debit", "INR")],
                "b.csv",
                account_label="Rewards Credit Card",
            )
            self.assertEqual(iso["inserted_rows"], 1)

            # Export CSV includes Account, Reimbursable, Transfer & sanitizes formulas
            store.update_transaction(int(kw_row["id"]), account_label="=CMD|' /C calc'!A0")
            exported = export_transactions_csv(store.list_transactions())
            rows = list(csv.reader(io.StringIO(exported)))
            self.assertIn("Account", rows[0])
            self.assertIn("Reimbursable", rows[0])
            self.assertIn("Transfer", rows[0])
            self.assertTrue(any(r[7].startswith("'=") for r in rows[1:]))

    def test_demo_bundle_all_currencies_and_full_report_no_floats(self) -> None:
        for curr in ("INR", "USD", "EUR", "GBP"):
            with tempfile.TemporaryDirectory() as tmpdir:
                store = SubGuardStore(data_dir=tmpdir)
                bundle = generate_demo_bundle(curr)
                for fname, drafts in bundle:
                    store.import_drafts(drafts, fname, "demo", curr, account_label=drafts[0].account_label)
                report = build_full_report(store, currency=curr, as_of="2026-12-27")
                _assert_no_floats(json.loads(export_summary_json(report)))
                self.assertEqual(report["summary"]["category_share_sum_pct"], "100.0")
                self.assertGreaterEqual(report["summary"]["excluded_transfers_count"], 6)
                self.assertEqual(report["summary"]["excluded_reimbursable_count"], 1)
                self.assertGreaterEqual(report["anomalies"]["count"], 1, curr)
                self.assertGreaterEqual(report["renewals"]["count_30d"], 5, curr)
                self.assertGreaterEqual(report["renewals"]["count_14d"], 3, curr)
                self.assertTrue(report["summary"]["mom"]["has_comparison"], curr)
                self.assertIn("share_pct", report["summary"]["top_merchants"][0])

    def test_cli_v11_commands_and_cp1252(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            self.assertEqual(cli_main(["demo", "--currency", "INR", "--data-dir", tmpdir]), 0)
            store = SubGuardStore(data_dir=tmpdir)
            first_id = int(store.list_transactions(limit=1)[0]["id"])
            raw = io.BytesIO()
            cp1252_out = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
            with mock.patch.object(sys, "stdout", cp1252_out):
                self.assertEqual(cli_main(["summary", "--data-dir", tmpdir]), 0)
                self.assertEqual(cli_main(["subscriptions", "--data-dir", tmpdir]), 0)
                self.assertEqual(cli_main(["renewals", "--as-of", "2026-12-27", "--data-dir", tmpdir]), 0)
                self.assertEqual(cli_main(["anomalies", "--data-dir", tmpdir]), 0)
                self.assertEqual(
                    cli_main(
                        [
                            "tag",
                            str(first_id),
                            "--account",
                            "Travel Card",
                            "--reimbursable",
                            "on",
                            "--data-dir",
                            tmpdir,
                        ]
                    ),
                    0,
                )
            cp1252_out.flush()
            decoded = raw.getvalue().decode("cp1252")
            self.assertIn("Upcoming Renewals", decoded)
            self.assertIn("Unusual-Spend Anomaly Alerts", decoded)
            self.assertIn("Month-over-Month", decoded)
            self.assertIn("Travel Card", decoded)

    def test_web_api_multi_account_flags_and_filters(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            app = create_app(data_dir=tmpdir, port=5064)
            client = app.test_client()
            html = client.get("/", headers={"Host": "127.0.0.1:5064"}).get_data(as_text=True)
            token = re.search(r'<meta name="csrf-token" content="([^"]+)"', html).group(1)
            hdrs = {"Host": "127.0.0.1:5064", "X-CSRF-Token": token}

            self.assertEqual(client.post("/api/demo", headers=hdrs, json={"currency": "INR"}).status_code, 200)
            accts = client.get("/api/accounts", headers={"Host": "127.0.0.1:5064"}).get_json()
            self.assertEqual(
                accts["accounts"],
                ["Main Checking", "Rewards Credit Card", "Savings Vault"],
            )

            dash_excl = client.get("/api/dashboard", headers={"Host": "127.0.0.1:5064"}).get_json()
            dash_incl = client.get(
                "/api/dashboard?include_reimbursable=1", headers={"Host": "127.0.0.1:5064"}
            ).get_json()
            self.assertEqual(
                dash_incl["summary"]["total_spend_minor"] - dash_excl["summary"]["total_spend_minor"],
                845000,
            )

            dash_card = client.get(
                "/api/dashboard?account=Rewards+Credit+Card", headers={"Host": "127.0.0.1:5064"}
            ).get_json()
            self.assertEqual(dash_card["summary"]["active_account"], "Rewards Credit Card")

            trfs = client.get(
                "/api/transactions?transfer=1", headers={"Host": "127.0.0.1:5064"}
            ).get_json()
            self.assertEqual(trfs["count"], 6)

            # PATCH account_label + is_reimbursable + is_transfer independently (no category required)
            target_id = int(trfs["transactions"][0]["id"])
            patched = client.patch(
                f"/api/transactions/{target_id}",
                headers=hdrs,
                json={"account_label": "Joint Account", "is_reimbursable": True, "is_transfer": False},
            ).get_json()
            self.assertTrue(patched["ok"])
            self.assertEqual(patched["transaction"]["account_label"], "Joint Account")
            self.assertTrue(patched["transaction"]["is_reimbursable"])
            self.assertFalse(patched["transaction"]["is_transfer"])

            # Empty PATCH rejected cleanly
            bad_patch = client.patch(f"/api/transactions/{target_id}", headers=hdrs, json={})
            self.assertEqual(bad_patch.status_code, 400)


if __name__ == "__main__":
    unittest.main()
