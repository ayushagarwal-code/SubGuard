"""Local hardened SQLite persistence with SHA-256 import deduplication."""

from __future__ import annotations

import datetime as dt
import hashlib
import os
import re
import sqlite3
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

from .categorizer import categorize_transaction, is_valid_category
from .money import decimal_str, normalize_currency_code
from .parser import TransactionDraft


def default_data_dir() -> Path:
    """Resolve platform-native local data directory (override via SUBGUARD_HOME)."""
    env_home = os.environ.get("SUBGUARD_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser().resolve()
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(local_app) / "SubGuard"
        return Path.home() / "AppData" / "Local" / "SubGuard"
    return Path.home() / ".subguard"


def compute_fingerprint(
    txn_date: str,
    amount_minor: int,
    direction: str,
    normalized_desc: str,
    occurrence_idx: int,
) -> str:
    """Deterministic SHA-256 fingerprint preventing duplicate statement re-imports."""
    payload = (
        f"{txn_date.strip()}|{int(amount_minor)}|{direction.strip().lower()}|"
        f"{normalized_desc.strip().lower()}|{int(occurrence_idx)}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _normalize_desc_key(description: str) -> str:
    return re.sub(r"\s+", " ", (description or "").strip().lower())


class SubGuardStore:
    """Thread-safe, Windows-friendly SQLite store for SubGuard."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = Path(data_dir).expanduser().resolve() if data_dir else default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.db_path = self.data_dir / "subguard.sqlite3"
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA trusted_schema=OFF")
            conn.execute("PRAGMA busy_timeout=5000")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS imports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    filename TEXT NOT NULL,
                    file_type TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    total_rows INTEGER NOT NULL,
                    inserted_rows INTEGER NOT NULL,
                    duplicate_rows INTEGER NOT NULL,
                    skipped_rows INTEGER NOT NULL,
                    imported_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    fingerprint TEXT NOT NULL UNIQUE,
                    import_id INTEGER REFERENCES imports(id) ON DELETE SET NULL,
                    txn_date TEXT NOT NULL,
                    description TEXT NOT NULL,
                    merchant TEXT NOT NULL,
                    amount_minor INTEGER NOT NULL CHECK(amount_minor >= 0),
                    direction TEXT NOT NULL CHECK(direction IN ('debit', 'credit')),
                    currency TEXT NOT NULL,
                    category TEXT NOT NULL,
                    category_locked INTEGER NOT NULL DEFAULT 0,
                    reference TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_txn_date ON transactions(txn_date);
                CREATE INDEX IF NOT EXISTS idx_txn_merchant ON transactions(merchant);
                CREATE INDEX IF NOT EXISTS idx_txn_category ON transactions(category);
                CREATE INDEX IF NOT EXISTS idx_txn_direction ON transactions(direction);

                CREATE TABLE IF NOT EXISTS rules (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    merchant_pattern TEXT NOT NULL UNIQUE,
                    display_pattern TEXT NOT NULL,
                    category TEXT NOT NULL,
                    match_type TEXT NOT NULL DEFAULT 'exact' CHECK(match_type IN ('exact', 'contains')),
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS budgets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    category TEXT NOT NULL UNIQUE,
                    limit_minor INTEGER NOT NULL CHECK(limit_minor > 0),
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS subscription_states (
                    merchant_key TEXT PRIMARY KEY,
                    status TEXT NOT NULL CHECK(status IN ('active', 'ignored', 'cancelled')),
                    note TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def get_currency(self) -> str:
        return normalize_currency_code(self.get_setting("currency", "INR"))

    def set_currency(self, currency: str) -> str:
        code = normalize_currency_code(currency)
        self.set_setting("currency", code)
        return code

    def list_rules(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, merchant_pattern, display_pattern, category, match_type, created_at "
                "FROM rules ORDER BY match_type DESC, display_pattern ASC"
            ).fetchall()
            return [dict(r) for r in rows]

    def import_drafts(
        self,
        drafts: Sequence[TransactionDraft],
        filename: str,
        file_type: str = "csv",
        currency: str = "INR",
        skipped_rows: int = 0,
    ) -> dict[str, object]:
        """Persist parsed transactions while deduplicating re-imports deterministically."""
        safe_name = Path(filename or "statement").name[:180]
        safe_curr = normalize_currency_code(currency)
        now = _utc_now_iso()

        with self._connect() as conn:
            rule_rows = conn.execute(
                "SELECT merchant_pattern, category, match_type FROM rules"
            ).fetchall()
            custom_rules = [dict(r) for r in rule_rows]

            cur = conn.execute(
                """
                INSERT INTO imports (
                    filename, file_type, currency, total_rows, inserted_rows,
                    duplicate_rows, skipped_rows, imported_at
                ) VALUES (?, ?, ?, ?, 0, 0, ?, ?)
                """,
                (safe_name, file_type, safe_curr, len(drafts), int(skipped_rows), now),
            )
            import_id = int(cur.lastrowid)

            seen_in_import: Counter[tuple[str, int, str, str]] = Counter()
            inserted = 0
            duplicates = 0

            for draft in drafts:
                norm_desc = _normalize_desc_key(draft.description)
                sig = (draft.txn_date, int(draft.amount_minor), draft.direction, norm_desc)
                occ_idx = seen_in_import[sig]
                seen_in_import[sig] += 1
                fingerprint = compute_fingerprint(
                    draft.txn_date, draft.amount_minor, draft.direction, norm_desc, occ_idx
                )
                category = categorize_transaction(
                    draft.merchant, draft.description, draft.direction, custom_rules
                )
                row_curr = normalize_currency_code(draft.currency, fallback=safe_curr)
                ins = conn.execute(
                    """
                    INSERT OR IGNORE INTO transactions (
                        fingerprint, import_id, txn_date, description, merchant,
                        amount_minor, direction, currency, category, category_locked,
                        reference, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        fingerprint,
                        import_id,
                        draft.txn_date,
                        draft.description,
                        draft.merchant,
                        int(draft.amount_minor),
                        draft.direction,
                        row_curr,
                        category,
                        (draft.reference or "")[:120],
                        now,
                    ),
                )
                if ins.rowcount > 0:
                    inserted += 1
                else:
                    duplicates += 1

            conn.execute(
                "UPDATE imports SET inserted_rows = ?, duplicate_rows = ? WHERE id = ?",
                (inserted, duplicates, import_id),
            )

        return {
            "import_id": import_id,
            "filename": safe_name,
            "file_type": file_type,
            "currency": safe_curr,
            "total_rows": len(drafts),
            "inserted_rows": inserted,
            "duplicate_rows": duplicates,
            "skipped_rows": int(skipped_rows),
            "imported_at": now,
        }

    def list_transactions(
        self,
        search: str = "",
        category: str = "",
        direction: str = "",
        month: str = "",
        sort: str = "date_desc",
        limit: int | None = None,
    ) -> list[dict[str, object]]:
        """Query stored transactions with safe parameterized filters."""
        clauses: list[str] = []
        params: list[object] = []

        if search and search.strip():
            needle = f"%{search.strip()}%"
            clauses.append(
                "(LOWER(merchant) LIKE LOWER(?) OR LOWER(description) LIKE LOWER(?) OR LOWER(reference) LIKE LOWER(?))"
            )
            params.extend([needle, needle, needle])
        if category and category.strip():
            clauses.append("category = ?")
            params.append(category.strip())
        if direction in ("debit", "credit"):
            clauses.append("direction = ?")
            params.append(direction)
        if month and re.fullmatch(r"\d{4}-\d{2}", month.strip()):
            clauses.append("substr(txn_date, 1, 7) = ?")
            params.append(month.strip())

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_map = {
            "date_desc": "txn_date DESC, id DESC",
            "date_asc": "txn_date ASC, id ASC",
            "amount_desc": "amount_minor DESC, txn_date DESC",
            "amount_asc": "amount_minor ASC, txn_date DESC",
            "merchant_asc": "LOWER(merchant) ASC, txn_date DESC",
        }
        order_sql = order_map.get(sort, order_map["date_desc"])
        limit_sql = ""
        if limit is not None:
            safe_limit = max(1, min(int(limit), 10000))
            limit_sql = f"LIMIT {safe_limit}"

        with self._connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id, import_id, txn_date, description, merchant, amount_minor,
                       direction, currency, category, category_locked, reference, created_at
                FROM transactions
                {where_sql}
                ORDER BY {order_sql}
                {limit_sql}
                """,
                tuple(params),
            ).fetchall()

        results: list[dict[str, object]] = []
        for r in rows:
            item = dict(r)
            item["amount"] = decimal_str(int(item["amount_minor"]))
            item["category_locked"] = bool(item["category_locked"])
            results.append(item)
        return results

    def update_transaction_category(
        self, txn_id: int, category: str, create_rule: bool = False
    ) -> dict[str, object] | None:
        """Manually override a transaction's category (optionally saving a merchant rule)."""
        if not is_valid_category(category):
            raise ValueError(f"Unsupported category: {category}")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, merchant FROM transactions WHERE id = ?", (int(txn_id),)
            ).fetchone()
            if not row:
                return None
            merchant = str(row["merchant"])
            conn.execute(
                "UPDATE transactions SET category = ?, category_locked = 1 WHERE id = ?",
                (category, int(txn_id)),
            )
            if create_rule and merchant:
                now = _utc_now_iso()
                pattern = merchant.strip().lower()
                conn.execute(
                    """
                    INSERT INTO rules (merchant_pattern, display_pattern, category, match_type, created_at)
                    VALUES (?, ?, ?, 'exact', ?)
                    ON CONFLICT(merchant_pattern) DO UPDATE SET
                        display_pattern = excluded.display_pattern,
                        category = excluded.category,
                        match_type = 'exact'
                    """,
                    (pattern, merchant.strip(), category, now),
                )
                # Retroactively apply to unlocked matching transactions.
                conn.execute(
                    """
                    UPDATE transactions
                    SET category = ?
                    WHERE LOWER(merchant) = ? AND category_locked = 0
                    """,
                    (category, pattern),
                )
            updated = conn.execute(
                "SELECT id, import_id, txn_date, description, merchant, amount_minor, "
                "direction, currency, category, category_locked, reference, created_at "
                "FROM transactions WHERE id = ?",
                (int(txn_id),),
            ).fetchone()
            item = dict(updated)
            item["amount"] = decimal_str(int(item["amount_minor"]))
            item["category_locked"] = bool(item["category_locked"])
            return item

    def delete_transaction(self, txn_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM transactions WHERE id = ?", (int(txn_id),))
            return cur.rowcount > 0

    def upsert_rule(
        self,
        pattern: str,
        category: str,
        match_type: str = "exact",
        recategorize: bool = True,
    ) -> dict[str, object]:
        clean = re.sub(r"\s+", " ", (pattern or "").strip())
        if not clean:
            raise ValueError("Merchant pattern cannot be empty.")
        if not is_valid_category(category):
            raise ValueError(f"Unsupported category: {category}")
        safe_type = match_type if match_type in ("exact", "contains") else "exact"
        key = clean.lower()
        now = _utc_now_iso()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO rules (merchant_pattern, display_pattern, category, match_type, created_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(merchant_pattern) DO UPDATE SET
                    display_pattern = excluded.display_pattern,
                    category = excluded.category,
                    match_type = excluded.match_type
                """,
                (key, clean, category, safe_type, now),
            )
            if recategorize:
                self._recategorize_unlocked_txns(conn)
            row = conn.execute(
                "SELECT id, merchant_pattern, display_pattern, category, match_type, created_at "
                "FROM rules WHERE merchant_pattern = ?",
                (key,),
            ).fetchone()
            return dict(row)

    def delete_rule(self, rule_id: int, recategorize: bool = True) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM rules WHERE id = ?", (int(rule_id),))
            deleted = cur.rowcount > 0
            if deleted and recategorize:
                self._recategorize_unlocked_txns(conn)
            return deleted

    def _recategorize_unlocked_txns(self, conn: sqlite3.Connection) -> None:
        rules = [
            dict(r)
            for r in conn.execute(
                "SELECT merchant_pattern, category, match_type FROM rules"
            ).fetchall()
        ]
        txns = conn.execute(
            "SELECT id, merchant, description, direction FROM transactions WHERE category_locked = 0"
        ).fetchall()
        for row in txns:
            new_cat = categorize_transaction(
                str(row["merchant"]), str(row["description"]), str(row["direction"]), rules
            )
            conn.execute(
                "UPDATE transactions SET category = ? WHERE id = ?", (new_cat, int(row["id"]))
            )

    def list_budgets(self) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT id, category, limit_minor, updated_at FROM budgets ORDER BY category ASC"
            ).fetchall()
            out: list[dict[str, object]] = []
            for r in rows:
                d = dict(r)
                d["limit"] = decimal_str(int(d["limit_minor"]))
                out.append(d)
            return out

    def upsert_budget(self, category: str, limit_minor: int) -> dict[str, object]:
        if not is_valid_category(category) or category == "Income":
            raise ValueError(f"Cannot set an expense budget for category: {category}")
        if int(limit_minor) <= 0:
            raise ValueError("Budget limit must be greater than zero.")
        now = _utc_now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO budgets (category, limit_minor, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(category) DO UPDATE SET
                    limit_minor = excluded.limit_minor,
                    updated_at = excluded.updated_at
                """,
                (category, int(limit_minor), now),
            )
            row = conn.execute(
                "SELECT id, category, limit_minor, updated_at FROM budgets WHERE category = ?",
                (category,),
            ).fetchone()
            out = dict(row)
            out["limit"] = decimal_str(int(out["limit_minor"]))
            return out

    def delete_budget(self, category: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM budgets WHERE category = ?", (category,))
            return cur.rowcount > 0

    def get_subscription_states(self) -> dict[str, dict[str, str]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT merchant_key, status, note, updated_at FROM subscription_states"
            ).fetchall()
            return {
                str(r["merchant_key"]): {
                    "status": str(r["status"]),
                    "note": str(r["note"]),
                    "updated_at": str(r["updated_at"]),
                }
                for r in rows
            }

    def set_subscription_state(self, merchant: str, status: str, note: str = "") -> dict[str, str]:
        if status not in ("active", "ignored", "cancelled"):
            raise ValueError("Status must be 'active', 'ignored', or 'cancelled'.")
        key = (merchant or "").strip().lower()
        if not key:
            raise ValueError("Merchant name cannot be empty.")
        now = _utc_now_iso()
        safe_note = (note or "").strip()[:240]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO subscription_states (merchant_key, status, note, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(merchant_key) DO UPDATE SET
                    status = excluded.status,
                    note = excluded.note,
                    updated_at = excluded.updated_at
                """,
                (key, status, safe_note, now),
            )
        return {"merchant_key": key, "status": status, "note": safe_note, "updated_at": now}

    def list_imports(self, limit: int = 30) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, filename, file_type, currency, total_rows, inserted_rows,
                       duplicate_rows, skipped_rows, imported_at
                FROM imports
                ORDER BY id DESC
                LIMIT ?
                """,
                (max(1, min(int(limit), 200)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def clear_all_data(self) -> None:
        """Delete all imported transactions, history, rules, budgets, and subscription states."""
        with self._connect() as conn:
            conn.execute("DELETE FROM transactions")
            conn.execute("DELETE FROM imports")
            conn.execute("DELETE FROM subscription_states")
            conn.execute("DELETE FROM budgets")
            conn.execute("DELETE FROM rules")
