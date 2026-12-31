import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

from subguard.analyzer import detect_internal_transfer_indices
from subguard.parser import TransactionDraft
from subguard.store import SubGuardStore, compute_fingerprint

class DeepIntegrityStress(unittest.TestCase):
    def test_same_numeric_amount_different_currency_preserves_both_and_legacy_fingerprints(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SubGuardStore(tmp)
            debit = TransactionDraft("2026-01-01","Desk","Merchant",10000,"debit","INR")
            self.assertEqual(store.import_drafts([debit],"legacy.csv")["inserted_rows"],1)
            with store._connect() as c:
                self.assertEqual(c.execute("SELECT fingerprint FROM transactions").fetchone()[0],
                                 compute_fingerprint(debit.txn_date,debit.amount_minor,debit.direction,"desk",0))
            usd = replace(debit,currency="USD")
            self.assertEqual(store.import_drafts([usd],"usd.csv",currency="USD")["inserted_rows"],1)
            self.assertEqual(store.import_drafts([usd],"usd.csv",currency="USD")["duplicate_rows"],1)
            self.assertEqual(store.import_drafts([debit],"inr.csv")["duplicate_rows"],1)
            with store._connect() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM transactions").fetchone()[0],2)
                c.execute("DELETE FROM transactions WHERE currency='INR'")
            self.assertEqual(store.import_drafts([usd],"usd.csv",currency="USD")["duplicate_rows"],1)

    def test_reference_import_replay_legacy_and_accounts(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SubGuardStore(tmp)
            one = TransactionDraft("2026-11-01", "Coffee", "Coffee", 12000, "debit", "INR", reference="TX1")
            two = replace(one, reference="TX2")
            self.assertEqual(store.import_drafts([one], "first.csv")["inserted_rows"], 1)
            # Simulate the old transaction fingerprint while retaining its bank ID.
            with store._connect() as db:
                db.execute("UPDATE transactions SET fingerprint=?", (compute_fingerprint(
                    one.txn_date, one.amount_minor, one.direction, "coffee", 0),))
            self.assertEqual(store.import_drafts([two], "second.csv")["inserted_rows"], 1)
            self.assertEqual(store.import_drafts([two, one], "reordered.csv")["duplicate_rows"], 2)
            self.assertEqual(sum(t["amount_minor"] for t in store.list_transactions()), 24000)
            self.assertEqual(store.import_drafts([one], "other.csv", account_label="Card")["inserted_rows"], 1)
            plain = replace(one, reference="", description="Cafe")
            store.import_drafts([plain], "plain.csv")
            self.assertEqual(store.import_drafts([plain], "repeat.csv")["unreferenced_duplicates"], 1)

    def test_large_equal_amount_ledger_uses_reference_index(self):
        n=2500
        left=[{"txn_date":"2026-01-01","amount_minor":100,"currency":"INR","direction":"debit",
               "account_label":"A","description":"synthetic payment","merchant":"Shop",
               "reference":f"synthetic-{i}"} for i in range(n)]
        right=[{**r,"direction":"credit","account_label":"B","description":"synthetic receipt"} for r in left]
        from subguard.analyzer import has_transfer_pair_evidence
        with patch("subguard.analyzer.has_transfer_pair_evidence", wraps=has_transfer_pair_evidence) as check:
            self.assertEqual(len(detect_internal_transfer_indices(left+right)),n*2)
            self.assertEqual(check.call_count,n)
