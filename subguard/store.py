"""Local hardened SQLite persistence with SHA-256 import deduplication."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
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


DEFAULT_ACCOUNT_LABEL = "Main Account"

SELF_TRANSFER_KEYWORDS: tuple[str, ...] = (
    "self transfer",
    "internal transfer",
    "own account",
    "own a/c",
    "to own acc",
    "from own acc",
    "transfer to savings",
    "transfer from savings",
    "transfer to checking",
    "transfer from checking",
    "transfer to main",
    "transfer from main",
    "account transfer",
    "savings sweep",
    "sweep to fd",
    "sweep from fd",
    "moved to savings",
    "moved from savings",
)


def sanitize_account_label(raw: str | None) -> str:
    """Normalize and bound user-supplied account tag safely."""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return DEFAULT_ACCOUNT_LABEL
    return cleaned[:60]


def is_self_transfer_narration(merchant: str, description: str) -> bool:
    """Return True if narration contains explicit self-transfer keywords."""
    combined = f"{merchant or ''} {description or ''}".lower()
    return any(kw in combined for kw in SELF_TRANSFER_KEYWORDS)


def has_transfer_pair_evidence(debit, credit) -> bool:
    """Require a matched reference or complementary own-account narration."""
    dr_ref = str(debit.get("reference") or "").strip().casefold()
    cr_ref = str(credit.get("reference") or "").strip().casefold()
    if dr_ref and dr_ref == cr_ref:
        return True
    dr_desc = str(debit.get("description") or "").casefold()
    cr_desc = str(credit.get("description") or "").casefold()
    dr_merchant = str(debit.get("merchant") or "").casefold().strip()
    cr_merchant = str(credit.get("merchant") or "").casefold().strip()
    dr_account = sanitize_account_label(debit.get("account_label")).casefold()
    cr_account = sanitize_account_label(credit.get("account_label")).casefold()
    # Account names corroborate transfer directions; same amounts alone never qualify.
    return bool(dr_merchant and cr_merchant
                and dr_merchant in cr_account and cr_merchant in dr_account
                and re.search(r"\b(?:move|transfer|sweep)\b", dr_desc)
                and re.search(r"\bfrom\b", cr_desc))


def default_data_dir() -> Path:
    """Resolve platform-native local data directory (override via SUBGUARD_HOME)."""
    env_home = os.environ.get("SUBGUARD_HOME", "").strip()
    if env_home:
        return Path(os.path.realpath(os.path.expanduser(env_home)))
    if os.name == "nt":
        local_app = os.environ.get("LOCALAPPDATA", "").strip()
        if local_app:
            return Path(os.path.realpath(local_app)) / "SubGuard"
        return Path(os.path.realpath(Path.home())) / "AppData" / "Local" / "SubGuard"
    return Path(os.path.realpath(Path.home())) / ".subguard"


def compute_fingerprint(
    txn_date: str,
    amount_minor: int,
    direction: str,
    normalized_desc: str,
    occurrence_idx: int,
    account_label: str = DEFAULT_ACCOUNT_LABEL,
) -> str:
    """Deterministic SHA-256 fingerprint preventing duplicate statement re-imports.

    Keeps the exact v1.0.0 payload for the default 'Main Account' label so
    migrated v1.0.0 databases remain 100% deduplication-compatible.
    """
    acct = sanitize_account_label(account_label).lower()
    payload = (
        f"{txn_date.strip()}|{int(amount_minor)}|{direction.strip().lower()}|"
        f"{normalized_desc.strip().lower()}|{int(occurrence_idx)}"
    )
    if acct != DEFAULT_ACCOUNT_LABEL.lower():
        payload = f"{payload}|{acct}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def _normalize_desc_key(description: str) -> str:
    return re.sub(r"\s+", " ", (description or "").strip().lower())


class SubGuardStore:
    """Thread-safe, Windows-friendly SQLite store for SubGuard."""

    def __init__(self, data_dir: str | Path | None = None) -> None:
        self.data_dir = (
            Path(os.path.realpath(os.path.expanduser(str(data_dir))))
            if data_dir
            else default_data_dir()
        )
        self.data_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.db_path = self.data_dir / "subguard.sqlite3"
        self._init_schema()
        if os.name != "nt":
            try:
                self.db_path.chmod(0o600)
            except OSError:
                pass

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
                    account_label TEXT NOT NULL DEFAULT 'Main Account',
                    is_reimbursable INTEGER NOT NULL DEFAULT 0 CHECK(is_reimbursable IN (0, 1)),
                    is_transfer INTEGER NOT NULL DEFAULT 0 CHECK(is_transfer IN (0, 1)),
                    transfer_locked INTEGER NOT NULL DEFAULT 0 CHECK(transfer_locked IN (0, 1)),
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
                    category TEXT NOT NULL,
                    currency TEXT NOT NULL,
                    limit_minor INTEGER NOT NULL CHECK(limit_minor > 0),
                    updated_at TEXT NOT NULL,
                    UNIQUE(category, currency)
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
            conn.execute("BEGIN IMMEDIATE")
            self._migrate_transactions_table(conn)
            self._migrate_budget_currency(conn)
            old_currency = conn.execute("SELECT value FROM settings WHERE key='currency'").fetchone()
            code = normalize_currency_code(old_currency["value"] if old_currency else "INR").lower()
            for state in conn.execute("SELECT merchant_key FROM subscription_states").fetchall():
                key = state["merchant_key"]
                if not re.match(r"^(?:inr|usd|eur|gbp)\|", key):
                    conn.execute("UPDATE OR IGNORE subscription_states SET merchant_key=? WHERE merchant_key=?", (code + "|" + key, key))

    def _migrate_budget_currency(self, conn):
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(budgets)")}
        if "currency" in cols:
            return
        row = conn.execute("SELECT value FROM settings WHERE key='currency'").fetchone()
        code = normalize_currency_code(row["value"] if row else "INR")
        conn.execute("ALTER TABLE budgets RENAME TO budgets_legacy")
        conn.execute("""CREATE TABLE budgets (
            id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL,
            currency TEXT NOT NULL, limit_minor INTEGER NOT NULL CHECK(limit_minor > 0),
            updated_at TEXT NOT NULL, UNIQUE(category,currency))""")
        conn.execute("""INSERT INTO budgets (id,category,currency,limit_minor,updated_at)
            SELECT id,category,?,limit_minor,updated_at FROM budgets_legacy""", (code,))
        conn.execute("DROP TABLE budgets_legacy")

    def _migrate_transactions_table(self, conn: sqlite3.Connection) -> None:
        """Safe, idempotent additive SQLite migration from v1.0.0 -> v1.1.0."""
        existing_cols = {
            str(r["name"]) for r in conn.execute("PRAGMA table_info(transactions)").fetchall()
        }
        if "account_label" not in existing_cols:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN account_label TEXT NOT NULL DEFAULT 'Main Account'"
            )
        if "is_reimbursable" not in existing_cols:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN is_reimbursable INTEGER NOT NULL DEFAULT 0 "
                "CHECK(is_reimbursable IN (0, 1))"
            )
        if "is_transfer" not in existing_cols:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN is_transfer INTEGER NOT NULL DEFAULT 0 "
                "CHECK(is_transfer IN (0, 1))"
            )
        if "transfer_locked" not in existing_cols:
            conn.execute(
                "ALTER TABLE transactions ADD COLUMN transfer_locked INTEGER NOT NULL DEFAULT 0 "
                "CHECK(transfer_locked IN (0, 1))"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_txn_account ON transactions(account_label)"
        )
        self._refresh_auto_transfers(conn)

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
        account_label: str = DEFAULT_ACCOUNT_LABEL,
    ) -> dict[str, object]:
        """Persist parsed transactions while deduplicating re-imports deterministically."""
        safe_name = Path(filename or "statement").name[:180]
        safe_curr = normalize_currency_code(currency)
        default_acct = sanitize_account_label(account_label)
        now = _utc_now_iso()

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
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

            # Existing versions stored the reference but did not hash it.
            # Match these rows as well, without rewriting users' prior imports.
            referenced = {
                (r["txn_date"], r["amount_minor"], r["direction"], r["currency"],
                 r["account_label"].lower(), r["reference"].strip(), _normalize_desc_key(r["description"]))
                for r in conn.execute(
                    "SELECT txn_date, amount_minor, direction, currency, account_label, reference, description "
                    "FROM transactions WHERE reference != ''"
                )
            }
            seen_in_import: Counter[tuple] = Counter()
            uncertain = 0
            inserted = 0
            duplicates = 0

            for draft in drafts:
                norm_desc = _normalize_desc_key(draft.description)
                row_acct = sanitize_account_label(draft.account_label or default_acct)
                row_curr = normalize_currency_code(draft.currency, fallback=safe_curr)
                reference = str(draft.reference or "").strip()[:120]
                sig = (draft.txn_date, int(draft.amount_minor), draft.direction,
                       row_curr, row_acct.lower())
                if reference:
                    # Reference distinguishes otherwise identical purchases. Scope
                    # by account and charge so refunds and split amounts survive.
                    key = (*sig, reference, norm_desc)
                    if key in referenced:
                        duplicates += 1
                        continue
                    referenced.add(key)
                    payload = json.dumps(["reference-v1", *key], ensure_ascii=False, separators=(",", ":"))
                    fingerprint = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                else:
                    # Retain legacy occurrence handling for statements with no IDs.
                    occurrence_key = (*sig, norm_desc)
                    occ_idx = seen_in_import[occurrence_key]
                    seen_in_import[occurrence_key] += 1
                    fingerprint = compute_fingerprint(
                        draft.txn_date, draft.amount_minor, draft.direction,
                        norm_desc, occ_idx, account_label=row_acct,
                    )
                    alternate = hashlib.sha256(f"currency-v2|{fingerprint}|{row_curr}".encode("utf-8")).hexdigest()
                    existing = conn.execute("SELECT currency FROM transactions WHERE fingerprint = ?", (fingerprint,)).fetchone()
                    if (existing and existing["currency"] != row_curr) or conn.execute(
                        "SELECT 1 FROM transactions WHERE fingerprint = ?", (alternate,)
                    ).fetchone():
                        fingerprint = alternate
                category = categorize_transaction(
                    draft.merchant, draft.description, draft.direction, custom_rules
                )
                is_reimb = 1 if getattr(draft, "is_reimbursable", False) else 0
                is_kw_transfer = 1 if is_self_transfer_narration(draft.merchant, draft.description) else 0
                ins = conn.execute(
                    """
                    INSERT INTO transactions (
                        fingerprint, import_id, txn_date, description, merchant,
                        amount_minor, direction, currency, category, category_locked,
                        reference, account_label, is_reimbursable, is_transfer,
                        transfer_locked, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 0, ?)
                    ON CONFLICT(fingerprint) DO NOTHING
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
                        reference,
                        row_acct,
                        is_reimb,
                        is_kw_transfer,
                        now,
                    ),
                )
                if ins.rowcount > 0:
                    inserted += 1
                else:
                    duplicates += 1
                    if not reference:
                        uncertain += 1

            conn.execute(
                "UPDATE imports SET inserted_rows = ?, duplicate_rows = ? WHERE id = ?",
                (inserted, duplicates, import_id),
            )
            auto_flagged = self._refresh_auto_transfers(conn)

        return {
            "import_id": import_id,
            "filename": safe_name,
            "file_type": file_type,
            "currency": safe_curr,
            "account_label": default_acct,
            "total_rows": len(drafts),
            "inserted_rows": inserted,
            "duplicate_rows": duplicates,
            "unreferenced_duplicates": uncertain,
            "skipped_rows": int(skipped_rows),
            "auto_transfers_flagged": auto_flagged,
            "imported_at": now,
        }

    def _refresh_auto_transfers(self, conn: sqlite3.Connection) -> int:
        """Auto-detect internal self-transfers on unlocked rows (keywords or cross-account pairs)."""
        rows = conn.execute(
            """
            SELECT id, txn_date, merchant, description, amount_minor, direction,
                   account_label, currency, reference, is_transfer, transfer_locked
            FROM transactions
            ORDER BY txn_date ASC, id ASC
            """
        ).fetchall()
        from .analyzer import detect_internal_transfer_indices

        records = [dict(row) for row in rows]
        matched_ids = {records[i]["id"] for i in detect_internal_transfer_indices(records)}

        updated_count = 0
        for r in rows:
            if int(r["transfer_locked"]) == 1:
                continue
            tid = int(r["id"])
            desired = 1 if tid in matched_ids else 0
            if int(r["is_transfer"]) != desired:
                conn.execute(
                    "UPDATE transactions SET is_transfer = ? WHERE id = ?", (desired, tid)
                )
                if desired == 1:
                    updated_count += 1
        return updated_count

    def refresh_auto_transfers(self) -> int:
        """Public helper to re-run cross-account / keyword self-transfer detection."""
        with self._connect() as conn:
            return self._refresh_auto_transfers(conn)

    def list_accounts(self) -> list[str]:
        """Return sorted list of distinct transaction account labels."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT account_label FROM transactions ORDER BY LOWER(account_label) ASC"
            ).fetchall()
        accounts = [sanitize_account_label(str(r["account_label"])) for r in rows]
        seen: list[str] = []
        for a in accounts:
            if a not in seen:
                seen.append(a)
        return seen or [DEFAULT_ACCOUNT_LABEL]

    def _row_to_txn(self, row: sqlite3.Row) -> dict[str, object]:
        item = dict(row)
        item["amount"] = decimal_str(int(item["amount_minor"]))
        item["category_locked"] = bool(item["category_locked"])
        item["account_label"] = sanitize_account_label(str(item.get("account_label", "")))
        item["is_reimbursable"] = bool(item.get("is_reimbursable", 0))
        item["is_transfer"] = bool(item.get("is_transfer", 0))
        item["transfer_locked"] = bool(item.get("transfer_locked", 0))
        return item

    def list_transactions(
        self,
        search: str = "",
        category: str = "",
        direction: str = "",
        month: str = "",
        account: str = "",
        reimbursable: str = "",
        transfer: str = "",
        sort: str = "date_desc",
        limit: int | None = None,
        currency: str = "",
    ) -> list[dict[str, object]]:
        """Query stored transactions with safe parameterized filters."""
        clauses: list[str] = []
        params: list[object] = []

        if search and search.strip():
            needle = f"%{search.strip()}%"
            clauses.append(
                "(LOWER(merchant) LIKE LOWER(?) OR LOWER(description) LIKE LOWER(?) "
                "OR LOWER(reference) LIKE LOWER(?) OR LOWER(account_label) LIKE LOWER(?))"
            )
            params.extend([needle, needle, needle, needle])
        if category and category.strip():
            clauses.append("category = ?")
            params.append(category.strip())
        if currency:
            clauses.append("currency = ?")
            params.append(normalize_currency_code(currency))
        if direction in ("debit", "credit"):
            clauses.append("direction = ?")
            params.append(direction)
        if month and re.fullmatch(r"\d{4}-\d{2}", month.strip()):
            clauses.append("substr(txn_date, 1, 7) = ?")
            params.append(month.strip())
        if account and account.strip():
            clauses.append("LOWER(account_label) = LOWER(?)")
            params.append(sanitize_account_label(account))
        if reimbursable in ("1", "true", "yes"):
            clauses.append("is_reimbursable = 1")
        elif reimbursable in ("0", "false", "no"):
            clauses.append("is_reimbursable = 0")
        if transfer in ("1", "true", "yes"):
            clauses.append("is_transfer = 1")
        elif transfer in ("0", "false", "no"):
            clauses.append("is_transfer = 0")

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
                       direction, currency, category, category_locked, reference,
                       account_label, is_reimbursable, is_transfer, transfer_locked, created_at
                FROM transactions
                {where_sql}
                ORDER BY {order_sql}
                {limit_sql}
                """,
                tuple(params),
            ).fetchall()

        return [self._row_to_txn(r) for r in rows]

    def update_transaction(
        self,
        txn_id: int,
        *,
        category: str | None = None,
        create_rule: bool = False,
        account_label: str | None = None,
        is_reimbursable: bool | None = None,
        is_transfer: bool | None = None,
    ) -> dict[str, object] | None:
        """Update category, account tag, reimbursable flag, and/or self-transfer flag."""
        if category is not None and not is_valid_category(category):
            raise ValueError(f"Unsupported category: {category}")
        with self._connect() as conn:
            row = conn.execute(
                "SELECT id, merchant FROM transactions WHERE id = ?", (int(txn_id),)
            ).fetchone()
            if not row:
                return None
            merchant = str(row["merchant"])
            updates: list[str] = []
            params: list[object] = []

            if category is not None:
                updates.append("category = ?")
                params.append(category)
                updates.append("category_locked = 1")
            if account_label is not None:
                updates.append("account_label = ?")
                params.append(sanitize_account_label(account_label))
            if is_reimbursable is not None:
                updates.append("is_reimbursable = ?")
                params.append(1 if is_reimbursable else 0)
            if is_transfer is not None:
                updates.append("is_transfer = ?")
                params.append(1 if is_transfer else 0)
                updates.append("transfer_locked = 1")

            if updates:
                params.append(int(txn_id))
                conn.execute(
                    f"UPDATE transactions SET {', '.join(updates)} WHERE id = ?",
                    tuple(params),
                )

            if category is not None and create_rule and merchant:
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
                conn.execute(
                    """
                    UPDATE transactions
                    SET category = ?
                    WHERE LOWER(merchant) = ? AND category_locked = 0
                    """,
                    (category, pattern),
                )

            if account_label is not None:
                self._refresh_auto_transfers(conn)

            updated = conn.execute(
                "SELECT id, import_id, txn_date, description, merchant, amount_minor, "
                "direction, currency, category, category_locked, reference, "
                "account_label, is_reimbursable, is_transfer, transfer_locked, created_at "
                "FROM transactions WHERE id = ?",
                (int(txn_id),),
            ).fetchone()
            return self._row_to_txn(updated)

    def update_transaction_category(
        self, txn_id: int, category: str, create_rule: bool = False
    ) -> dict[str, object] | None:
        """Manually override a transaction's category (optionally saving a merchant rule)."""
        return self.update_transaction(txn_id, category=category, create_rule=create_rule)

    def delete_transaction(self, txn_id: int) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM transactions WHERE id = ?", (int(txn_id),))
            deleted = cur.rowcount > 0
            if deleted:
                self._refresh_auto_transfers(conn)
            return deleted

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
                "SELECT id, category, currency, limit_minor, updated_at FROM budgets ORDER BY category ASC"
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
        code = self.get_currency()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO budgets (category, currency, limit_minor, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(category, currency) DO UPDATE SET
                    limit_minor = excluded.limit_minor,
                    updated_at = excluded.updated_at
                """,
                (category, code, int(limit_minor), now),
            )
            row = conn.execute(
                "SELECT id, category, currency, limit_minor, updated_at FROM budgets WHERE category = ? AND currency = ?",
                (category, code),
            ).fetchone()
            out = dict(row)
            out["limit"] = decimal_str(int(out["limit_minor"]))
            return out

    def delete_budget(self, category: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM budgets WHERE category = ? AND currency = ?", (category, self.get_currency()))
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
        if not re.match(r"^(?:inr|usd|eur|gbp)\|", key):
            key = self.get_currency().lower() + "|" + key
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
