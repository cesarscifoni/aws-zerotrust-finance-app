from __future__ import annotations

import os
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator

from core.billing import (
    add_months,
    canonical_category,
    canonical_payment_method,
    generate_transactions_for_entry,
)
from core.intelligence import normalize_merchant_key


class FinanceDatabase:
    """Persistência local em SQLite (100% parametrizada, WAL mode)."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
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
                CREATE TABLE IF NOT EXISTS transactions (
                    id TEXT PRIMARY KEY,
                    amount_cents INTEGER NOT NULL,
                    merchant TEXT NOT NULL,
                    bank_name TEXT NOT NULL,
                    tx_date TEXT NOT NULL,
                    category TEXT NOT NULL,
                    payment_method TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'CONFIRMED',
                    installment_group_id TEXT,
                    installment_number INTEGER NOT NULL DEFAULT 1,
                    total_installments INTEGER NOT NULL DEFAULT 1,
                    created_at INTEGER NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tx_date ON transactions(tx_date);
                CREATE INDEX IF NOT EXISTS idx_tx_group ON transactions(installment_group_id);

                CREATE TABLE IF NOT EXISTS billing_config (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    closing_day INTEGER NOT NULL DEFAULT 5,
                    due_day INTEGER NOT NULL DEFAULT 12
                );

                INSERT OR IGNORE INTO billing_config (id, closing_day, due_day) VALUES (1, 4, 11);

                CREATE TABLE IF NOT EXISTS merchant_rules (
                    normalized_key TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    preferred_payment_method TEXT NOT NULL,
                    usage_count INTEGER NOT NULL DEFAULT 1,
                    updated_at INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS recurring_expenses (
                    id TEXT PRIMARY KEY,
                    normalized_merchant_key TEXT NOT NULL UNIQUE,
                    merchant_name TEXT NOT NULL,
                    category TEXT NOT NULL,
                    payment_method TEXT NOT NULL,
                    expected_amount_cents INTEGER NOT NULL,
                    typical_day_of_month INTEGER NOT NULL
                );

                CREATE TABLE IF NOT EXISTS dismissed_recurrings (
                    normalized_key TEXT PRIMARY KEY
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS category_budgets (
                    category TEXT PRIMARY KEY,
                    limit_cents INTEGER NOT NULL
                );
                """
            )

    # ==================== CONFIGURAÇÕES GERAIS / FONTE DE DADOS ====================

    def get_storage_settings(
        self,
        default_mode: str = "excel",
        default_excel_path: str = "",
        default_sheet_name: str = "Lançamentos",
    ) -> dict[str, str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
            data = {r["key"]: r["value"] for r in rows}
        return {
            "storage_mode": data.get("storage_mode", default_mode),
            "excel_path": data.get("excel_path", default_excel_path),
            "excel_sheet_name": data.get("excel_sheet_name", default_sheet_name),
        }

    def update_storage_settings(
        self,
        *,
        storage_mode: str,
        excel_path: str,
        excel_sheet_name: str,
    ) -> dict[str, str]:
        safe_mode = "excel" if storage_mode == "excel" else "sqlite"
        safe_path = excel_path.strip()
        safe_sheet = excel_sheet_name.strip() or "Lançamentos"
        with self._connect() as conn:
            for k, v in (
                ("storage_mode", safe_mode),
                ("excel_path", safe_path),
                ("excel_sheet_name", safe_sheet),
            ):
                conn.execute(
                    """
                    INSERT INTO app_settings (key, value) VALUES (?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value
                    """,
                    (k, v),
                )
        return {
            "storage_mode": safe_mode,
            "excel_path": safe_path,
            "excel_sheet_name": safe_sheet,
        }

    def learn_merchant_rule(self, display_name: str, category: str, payment_method: str) -> None:
        now_ts = int(time.time() * 1000)
        with self._connect() as conn:
            self._upsert_merchant_rule_conn(conn, display_name, category, payment_method, now_ts)

    def sync_memory_from_external_transactions(self, transactions: list[dict[str, Any]]) -> None:
        """Popula regras iniciais de memória caso ainda não existam para os estabelecimentos da planilha."""
        if not transactions:
            return
        now_ts = int(time.time() * 1000)
        with self._connect() as conn:
            existing = {
                r["normalized_key"]
                for r in conn.execute("SELECT normalized_key FROM merchant_rules").fetchall()
            }
            for tx in transactions:
                key = normalize_merchant_key(tx["merchant"])
                if len(key) < 2 or key in existing:
                    continue
                existing.add(key)
                self._upsert_merchant_rule_conn(
                    conn, tx["merchant"], tx["category"], tx["payment_method"], now_ts
                )

    # ==================== CONFIGURAÇÃO DA FATURA ====================

    def get_billing_config(self) -> dict[str, int]:
        with self._connect() as conn:
            row = conn.execute("SELECT closing_day, due_day FROM billing_config WHERE id = 1").fetchone()
            if not row:
                return {"closing_day": 5, "due_day": 12}
            return {"closing_day": int(row["closing_day"]), "due_day": int(row["due_day"])}

    def update_billing_config(self, closing_day: int, due_day: int) -> dict[str, int]:
        safe_closing = max(1, min(28, int(closing_day)))
        safe_due = max(1, min(28, int(due_day)))
        with self._connect() as conn:
            conn.execute(
                "UPDATE billing_config SET closing_day = ?, due_day = ? WHERE id = 1",
                (safe_closing, safe_due),
            )
        return {"closing_day": safe_closing, "due_day": safe_due}

    # ==================== TRANSAÇÕES ====================

    def list_transactions(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, amount_cents, merchant, bank_name, tx_date, category,
                       payment_method, status, installment_group_id,
                       installment_number, total_installments, created_at
                FROM transactions
                ORDER BY tx_date DESC, created_at DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def create_transaction(
        self,
        *,
        amount_cents: int,
        merchant: str,
        bank_name: str,
        category: str,
        payment_method: str,
        tx_date: str,
        total_installments: int = 1,
        amount_is_per_installment: bool = False,
        mark_as_recurring: bool = False,
    ) -> list[dict[str, Any]]:
        safe_cat = canonical_category(category)
        safe_pay = canonical_payment_method(payment_method, bank_name, total_installments)
        parsed_date = datetime.strptime(tx_date[:10], "%Y-%m-%d").date()

        generated = generate_transactions_for_entry(
            amount_cents=amount_cents,
            merchant=merchant.strip()[:60],
            bank_name=(bank_name.strip() or "Carteira")[:35],
            category=safe_cat,
            payment_method=safe_pay,
            purchase_date=parsed_date,
            total_installments=total_installments,
            amount_is_per_installment=amount_is_per_installment,
        )

        now_ts = int(time.time() * 1000)
        with self._connect() as conn:
            for item in generated:
                conn.execute(
                    """
                    INSERT INTO transactions (
                        id, amount_cents, merchant, bank_name, tx_date, category,
                        payment_method, status, installment_group_id,
                        installment_number, total_installments, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        item["id"],
                        item["amount_cents"],
                        item["merchant"],
                        item["bank_name"],
                        item["tx_date"],
                        item["category"],
                        item["payment_method"],
                        item["status"],
                        item["installment_group_id"],
                        item["installment_number"],
                        item["total_installments"],
                        now_ts,
                    ),
                )
            self._upsert_merchant_rule_conn(conn, merchant.strip()[:60], safe_cat, safe_pay, now_ts)

            if mark_as_recurring and len(generated) == 1:
                self._upsert_recurring_conn(
                    conn,
                    merchant_name=merchant.strip()[:60],
                    category=safe_cat,
                    payment_method=safe_pay,
                    expected_amount_cents=amount_cents,
                    typical_day=max(1, min(28, parsed_date.day)),
                )

        return generated

    def update_transaction(
        self,
        tx_id: str,
        *,
        category: str,
        payment_method: str,
        merchant: str | None = None,
        bank_name: str | None = None,
        amount_cents: int | None = None,
        tx_date: str | None = None,
        mark_as_recurring: bool = False,
    ) -> bool:
        safe_cat = canonical_category(category)
        safe_pay = canonical_payment_method(payment_method, bank_name or "")
        now_ts = int(time.time() * 1000)

        with self._connect() as conn:
            row = conn.execute("SELECT * FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            if not row:
                return False

            final_merchant = (merchant.strip()[:60] if merchant else row["merchant"])
            final_bank = (bank_name.strip()[:35] if bank_name else row["bank_name"])
            final_amount = amount_cents if (amount_cents is not None and amount_cents > 0) else row["amount_cents"]
            final_date = tx_date[:10] if tx_date else row["tx_date"]

            group_id = row["installment_group_id"]
            if group_id and row["total_installments"] > 1:
                conn.execute(
                    """
                    UPDATE transactions
                    SET category = ?, payment_method = ?, merchant = ?, bank_name = ?
                    WHERE installment_group_id = ?
                    """,
                    (safe_cat, safe_pay, final_merchant, final_bank, group_id),
                )
                conn.execute(
                    "UPDATE transactions SET amount_cents = ?, tx_date = ? WHERE id = ?",
                    (final_amount, final_date, tx_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE transactions
                    SET category = ?, payment_method = ?, merchant = ?,
                        bank_name = ?, amount_cents = ?, tx_date = ?
                    WHERE id = ?
                    """,
                    (safe_cat, safe_pay, final_merchant, final_bank, final_amount, final_date, tx_id),
                )

            self._upsert_merchant_rule_conn(conn, final_merchant, safe_cat, safe_pay, now_ts)

            if mark_as_recurring and row["total_installments"] <= 1:
                parsed_d = datetime.strptime(final_date, "%Y-%m-%d").date()
                self._upsert_recurring_conn(
                    conn,
                    merchant_name=final_merchant,
                    category=safe_cat,
                    payment_method=safe_pay,
                    expected_amount_cents=final_amount,
                    typical_day=max(1, min(28, parsed_d.day)),
                )
        return True

    def delete_transaction(self, tx_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute("SELECT merchant FROM transactions WHERE id = ?", (tx_id,)).fetchone()
            cur = conn.execute("DELETE FROM transactions WHERE id = ?", (tx_id,))
            deleted = cur.rowcount > 0
            if deleted and row:
                self._prune_orphaned_rules_conn(conn, [row["merchant"]])
            return deleted

    def delete_installment_group(self, group_id: str) -> int:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT merchant FROM transactions WHERE installment_group_id = ?",
                (group_id,),
            ).fetchall()
            cur = conn.execute("DELETE FROM transactions WHERE installment_group_id = ?", (group_id,))
            if cur.rowcount > 0 and rows:
                self._prune_orphaned_rules_conn(conn, [r["merchant"] for r in rows])
            return cur.rowcount

    def import_transactions(self, incoming: list[dict[str, Any]]) -> dict[str, int]:
        if not incoming:
            return {"added_count": 0, "duplicate_count": 0, "learned_rules_count": len(self.list_merchant_rules())}

        now_ts = int(time.time() * 1000)
        with self._connect() as conn:
            existing_rows = conn.execute(
                "SELECT tx_date, merchant, amount_cents, installment_number, total_installments FROM transactions"
            ).fetchall()
            signatures = {
                self._tx_signature(
                    r["tx_date"], r["merchant"], r["amount_cents"], r["installment_number"], r["total_installments"]
                )
                for r in existing_rows
            }

            added = 0
            duplicates = 0
            for tx in incoming:
                sig = self._tx_signature(
                    tx["tx_date"],
                    tx["merchant"],
                    tx["amount_cents"],
                    tx.get("installment_number", 1),
                    tx.get("total_installments", 1),
                )
                if sig in signatures:
                    duplicates += 1
                    continue
                signatures.add(sig)
                conn.execute(
                    """
                    INSERT INTO transactions (
                        id, amount_cents, merchant, bank_name, tx_date, category,
                        payment_method, status, installment_group_id,
                        installment_number, total_installments, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tx["id"],
                        tx["amount_cents"],
                        tx["merchant"],
                        tx["bank_name"],
                        tx["tx_date"],
                        tx["category"],
                        tx["payment_method"],
                        tx.get("status", "CONFIRMED"),
                        tx.get("installment_group_id"),
                        tx.get("installment_number", 1),
                        tx.get("total_installments", 1),
                        now_ts,
                    ),
                )
                self._upsert_merchant_rule_conn(
                    conn, tx["merchant"], tx["category"], tx["payment_method"], now_ts
                )
                added += 1

            rules_count = conn.execute("SELECT COUNT(*) FROM merchant_rules").fetchone()[0]

        return {
            "added_count": added,
            "duplicate_count": duplicates,
            "learned_rules_count": int(rules_count),
        }

    @staticmethod
    def _tx_signature(tx_date: str, merchant: str, amount_cents: int, inst_num: int, total_inst: int) -> str:
        return f"{tx_date[:10]}|{normalize_merchant_key(merchant)}|{amount_cents}|{inst_num}/{total_inst}"

    # ==================== MEMÓRIA DE ESTABELECIMENTOS ====================

    def list_merchant_rules(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT normalized_key, display_name, category,
                       preferred_payment_method, usage_count, updated_at
                FROM merchant_rules
                ORDER BY usage_count DESC, updated_at DESC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_merchant_rule(self, normalized_key: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM merchant_rules WHERE normalized_key = ?", (normalized_key,))
            return cur.rowcount > 0

    def prune_orphaned_merchant_rules(
        self,
        candidate_merchants: list[str],
        remaining_transactions: list[dict[str, Any]] | None = None,
    ) -> int:
        candidate_keys = {normalize_merchant_key(m) for m in candidate_merchants if m}
        candidate_keys.discard("")
        if not candidate_keys:
            return 0
        with self._connect() as conn:
            if remaining_transactions is None:
                return self._prune_orphaned_rules_conn(conn, candidate_merchants)
            remaining_keys = {
                normalize_merchant_key(str(tx.get("merchant") or ""))
                for tx in remaining_transactions
            }
            removed = 0
            for key in candidate_keys:
                if key not in remaining_keys:
                    cur = conn.execute("DELETE FROM merchant_rules WHERE normalized_key = ?", (key,))
                    removed += cur.rowcount
            return removed

    def _prune_orphaned_rules_conn(self, conn: sqlite3.Connection, candidate_merchants: list[str]) -> int:
        candidate_keys = {normalize_merchant_key(m) for m in candidate_merchants if m}
        candidate_keys.discard("")
        if not candidate_keys:
            return 0
        existing_rows = conn.execute("SELECT DISTINCT merchant FROM transactions").fetchall()
        remaining_keys = {normalize_merchant_key(r["merchant"]) for r in existing_rows}
        removed = 0
        for key in candidate_keys:
            if key not in remaining_keys:
                cur = conn.execute("DELETE FROM merchant_rules WHERE normalized_key = ?", (key,))
                removed += cur.rowcount
        return removed

    def _upsert_merchant_rule_conn(
        self,
        conn: sqlite3.Connection,
        display_name: str,
        category: str,
        payment_method: str,
        now_ts: int,
    ) -> None:
        key = normalize_merchant_key(display_name)
        if len(key) < 2:
            return
        conn.execute(
            """
            INSERT INTO merchant_rules (
                normalized_key, display_name, category,
                preferred_payment_method, usage_count, updated_at
            ) VALUES (?, ?, ?, ?, 1, ?)
            ON CONFLICT(normalized_key) DO UPDATE SET
                display_name = excluded.display_name,
                category = excluded.category,
                preferred_payment_method = excluded.preferred_payment_method,
                usage_count = merchant_rules.usage_count + 1,
                updated_at = excluded.updated_at
            """,
            (key, display_name, category, payment_method, now_ts),
        )

    # ==================== GASTOS FIXOS MENSAIS ====================

    def list_recurring_expenses(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, normalized_merchant_key, merchant_name, category,
                       payment_method, expected_amount_cents, typical_day_of_month
                FROM recurring_expenses
                ORDER BY typical_day_of_month ASC
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def list_dismissed_recurrings(self) -> set[str]:
        with self._connect() as conn:
            rows = conn.execute("SELECT normalized_key FROM dismissed_recurrings").fetchall()
            return {r["normalized_key"] for r in rows}

    def confirm_recurring(
        self,
        *,
        merchant_name: str,
        category: str,
        payment_method: str,
        expected_amount_cents: int,
        typical_day: int,
    ) -> None:
        with self._connect() as conn:
            self._upsert_recurring_conn(
                conn,
                merchant_name=merchant_name,
                category=category,
                payment_method=payment_method,
                expected_amount_cents=expected_amount_cents,
                typical_day=max(1, min(28, typical_day)),
            )

    def dismiss_recurring_key(self, normalized_key: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO dismissed_recurrings (normalized_key) VALUES (?)",
                (normalized_key,),
            )

    def delete_recurring_expense(self, recurring_id: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM recurring_expenses WHERE id = ?", (recurring_id,))
            return cur.rowcount > 0

    def _upsert_recurring_conn(
        self,
        conn: sqlite3.Connection,
        *,
        merchant_name: str,
        category: str,
        payment_method: str,
        expected_amount_cents: int,
        typical_day: int,
    ) -> None:
        key = normalize_merchant_key(merchant_name)
        if len(key) < 2:
            return
        conn.execute(
            """
            INSERT INTO recurring_expenses (
                id, normalized_merchant_key, merchant_name, category,
                payment_method, expected_amount_cents, typical_day_of_month
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(normalized_merchant_key) DO UPDATE SET
                merchant_name = excluded.merchant_name,
                category = excluded.category,
                payment_method = excluded.payment_method,
                expected_amount_cents = excluded.expected_amount_cents,
                typical_day_of_month = excluded.typical_day_of_month
            """,
            (str(uuid.uuid4()), key, merchant_name, category, payment_method, expected_amount_cents, typical_day),
        )
        conn.execute("DELETE FROM dismissed_recurrings WHERE normalized_key = ?", (key,))

    # ==================== METAS / ORÇAMENTO POR CATEGORIA ====================

    def list_category_budgets(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT category, limit_cents FROM category_budgets WHERE limit_cents > 0 ORDER BY category ASC"
            ).fetchall()
            return {r["category"]: int(r["limit_cents"]) for r in rows}

    def set_category_budget(self, category: str, limit_cents: int) -> dict[str, int]:
        safe_cat = canonical_category(category)
        cents = max(0, int(limit_cents))
        with self._connect() as conn:
            if cents <= 0:
                conn.execute("DELETE FROM category_budgets WHERE category = ?", (safe_cat,))
            else:
                conn.execute(
                    """
                    INSERT INTO category_budgets (category, limit_cents) VALUES (?, ?)
                    ON CONFLICT(category) DO UPDATE SET limit_cents = excluded.limit_cents
                    """,
                    (safe_cat, cents),
                )
        return self.list_category_budgets()

    def replace_category_budgets(self, budgets: dict[str, int]) -> dict[str, int]:
        with self._connect() as conn:
            for raw_cat, raw_cents in budgets.items():
                safe_cat = canonical_category(raw_cat)
                cents = max(0, int(raw_cents))
                if cents <= 0:
                    conn.execute("DELETE FROM category_budgets WHERE category = ?", (safe_cat,))
                else:
                    conn.execute(
                        """
                        INSERT INTO category_budgets (category, limit_cents) VALUES (?, ?)
                        ON CONFLICT(category) DO UPDATE SET limit_cents = excluded.limit_cents
                        """,
                        (safe_cat, cents),
                    )
        return self.list_category_budgets()

    # ==================== DEMO / RESET ====================

    def clear_all(self) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM transactions")
            conn.execute("DELETE FROM merchant_rules")
            conn.execute("DELETE FROM recurring_expenses")
            conn.execute("DELETE FROM dismissed_recurrings")

    def seed_demo_data(self, today: date | None = None) -> dict[str, int]:
        ref = today or date.today()
        demo_entries: list[dict[str, Any]] = []

        def add_single(d: date, cents: int, merch: str, bank: str, cat: str, pay: str) -> None:
            demo_entries.extend(
                generate_transactions_for_entry(
                    amount_cents=cents,
                    merchant=merch,
                    bank_name=bank,
                    category=cat,
                    payment_method=pay,
                    purchase_date=d,
                )
            )

        # Recebimentos (Entradas / Saldo Positivo) nos últimos meses
        add_single(date(ref.year, ref.month, 5), 650000, "Salário Mensal", "Itaú", "Receita", "Pix")
        add_single(add_months(date(ref.year, ref.month, 5), -1), 650000, "Salário Mensal", "Itaú", "Receita", "Pix")
        add_single(add_months(date(ref.year, ref.month, 5), -2), 650000, "Salário Mensal", "Itaú", "Receita", "Pix")
        add_single(ref - timedelta(days=2), 45000, "Reembolso Projeto", "Nubank", "Receita", "Pix")

        # Últimos dias (Gastos)
        add_single(ref, 4890, "Padaria Central", "Nubank", "Comida/Delivery", "Crédito")
        add_single(ref, 3450, "Uber Trip", "Itaú", "Transporte/Combustível", "Débito")
        add_single(ref - timedelta(days=1), 24680, "Supermercado São João", "Itaú", "Mercado", "Pix")
        add_single(ref - timedelta(days=2), 5590, "Spotify & Streaming", "Nubank", "Assinaturas", "Crédito")
        add_single(ref - timedelta(days=3), 11200, "Drogaria Raia", "Itaú", "Saúde/Farmácia", "Crédito")
        add_single(ref - timedelta(days=4), 8900, "Restaurante Sabor", "Nubank", "Comida/Delivery", "Pix")
        add_single(ref - timedelta(days=5), 17500, "Cinema & Jantar", "Nubank", "Lazer", "Crédito")
        add_single(ref - timedelta(days=6), 6400, "Posto Shell", "Itaú", "Transporte/Combustível", "Débito")

        # Recorrentes nos últimos 3 meses (detectados automaticamente como gastos fixos)
        add_single(add_months(ref, -1), 5590, "Spotify & Streaming", "Nubank", "Assinaturas", "Crédito")
        add_single(add_months(ref, -2), 5590, "Spotify & Streaming", "Nubank", "Assinaturas", "Crédito")

        add_single(add_months(ref, -2), 11990, "Internet Fibra", "Itaú", "Moradia", "Pix")
        add_single(add_months(ref, -1), 11990, "Internet Fibra", "Itaú", "Moradia", "Pix")
        add_single(ref - timedelta(days=4), 12990, "Internet Fibra", "Itaú", "Moradia", "Pix")

        add_single(add_months(ref, -2), 13990, "Academia Smart", "Nubank", "Saúde/Farmácia", "Crédito")
        add_single(add_months(ref, -1), 13990, "Academia Smart", "Nubank", "Saúde/Farmácia", "Crédito")

        # Histórico de meses anteriores
        add_single(add_months(ref, -1) - timedelta(days=2), 42000, "Carrefour Mercado", "Itaú", "Mercado", "Crédito")
        add_single(add_months(ref, -1) - timedelta(days=5), 28000, "Condomínio & Energia", "Itaú", "Moradia", "Pix")
        add_single(add_months(ref, -2) - timedelta(days=3), 38500, "Assaí Atacadista", "Nubank", "Mercado", "Crédito")
        add_single(add_months(ref, -2) - timedelta(days=7), 19900, "Amazon Eletrônicos", "Nubank", "Eletrônicos", "Crédito")
        add_single(add_months(ref, -3) - timedelta(days=4), 51000, "Supermercado Extra", "Itaú", "Mercado", "Pix")
        add_single(add_months(ref, -3) - timedelta(days=9), 24000, "Viagem Fim de Semana", "Nubank", "Viagem", "Crédito")
        add_single(add_months(ref, -4) - timedelta(days=3), 34000, "Mercado Livre", "Nubank", "Eletrônicos", "Crédito")
        add_single(add_months(ref, -5) - timedelta(days=2), 29500, "Pão de Açúcar", "Itaú", "Mercado", "Crédito")

        # Compras parceladas (projetam próximas faturas!)
        demo_entries.extend(
            generate_transactions_for_entry(
                amount_cents=90000,
                merchant="Amazon Eletrônicos",
                bank_name="Nubank",
                category="Eletrônicos",
                payment_method="Crédito",
                purchase_date=ref - timedelta(days=1),
                total_installments=6,
                amount_is_per_installment=False,
            )
        )
        demo_entries.extend(
            generate_transactions_for_entry(
                amount_cents=36000,
                merchant="Passagem Aérea",
                bank_name="Itaú",
                category="Viagem",
                payment_method="Crédito",
                purchase_date=ref - timedelta(days=3),
                total_installments=3,
                amount_is_per_installment=False,
            )
        )

        return self.import_transactions(demo_entries)
