import tempfile
import unittest
from subguard.analyzer import build_cashflow_summary, detect_internal_transfer_indices, detect_duplicates, build_full_report
from subguard.money import parse_amount_to_minor
from subguard.parser import TransactionDraft
from subguard.store import SubGuardStore

class QARegressions(unittest.TestCase):
    def test_mixed_currency_and_false_transfer(self):
        debit={"id":1,"txn_date":"2026-12-01","description":"QA debit","merchant":"Store","currency":"INR","account_label":"Checking","direction":"debit","amount_minor":10000}
        credit={**debit,"id":2,"description":"QA credit","currency":"USD","account_label":"Card","direction":"credit"}
        self.assertEqual(detect_internal_transfer_indices([debit,credit]),set())
        self.assertEqual(detect_internal_transfer_indices([debit,{**credit,"currency":"INR"}]),set())
        self.assertEqual(detect_internal_transfer_indices([{**debit,"reference":"TEST-REFERENCE"},{**credit,"currency":"INR","reference":"TEST-REFERENCE"}]),{0,1})
        txns=[debit,{**debit,"id":2,"currency":"USD"}]
        self.assertEqual(build_cashflow_summary(txns,currency="INR")["total_spend_minor"],10000)
        self.assertEqual(build_cashflow_summary(txns,currency="USD")["total_spend_minor"],10000)
        self.assertEqual(detect_duplicates(txns,currency="INR")["count"],0)
        with self.assertRaises(ValueError):
            parse_amount_to_minor("1,2,3")
    def test_budget_currencies_are_independent(self):
        with tempfile.TemporaryDirectory() as folder:
            store=SubGuardStore(data_dir=folder)
            store.set_currency("INR")
            store.upsert_budget("Shopping",10000)
            store.set_currency("USD")
            self.assertFalse(build_full_report(store)["summary"]["budgets"])
            store.upsert_budget("Shopping",5000)
            store.set_currency("INR")
            self.assertEqual(build_full_report(store)["summary"]["budgets"][0]["limit_minor"],10000)
            self.assertEqual(len(store.list_budgets()),2)
