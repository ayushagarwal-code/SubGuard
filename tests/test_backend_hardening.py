import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from subguard.store import SubGuardStore
from subguard.parser import TransactionDraft

class BackendHardening(unittest.TestCase):
    def test_invalid_statement_rolls_back_entire_import(self):
        with tempfile.TemporaryDirectory() as folder:
            store = SubGuardStore(folder)
            good = TransactionDraft("2026-01-01","Synthetic","Shop",100,"debit","INR")
            bad = TransactionDraft("2026-01-01","Invalid","Shop",-100,"debit","INR")
            with self.assertRaises(sqlite3.IntegrityError):
                store.import_drafts([good,bad],"synthetic.csv")
            self.assertEqual(store.list_imports(),[])
            with store._connect() as c:
                self.assertEqual(c.execute("SELECT count(*) FROM transactions").fetchone()[0],0)

    def test_concurrent_duplicate_imports_atomic(self):
        with tempfile.TemporaryDirectory() as folder:
            store = SubGuardStore(folder)
            tx = TransactionDraft("2026-01-01","Synthetic","Shop",100,"debit","INR")
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: store.import_drafts([tx],"sample.csv"),range(2)))
            self.assertEqual(sum(r["inserted_rows"] for r in results),1)
            self.assertEqual(sum(r["duplicate_rows"] for r in results),1)
