from __future__ import annotations

import hashlib
import os
import re
import shutil
import uuid
import warnings
from datetime import date, datetime
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter

from core.billing import (
    DEFAULT_CARDS,
    DEFAULT_CATEGORIES,
    add_months,
    canonical_category,
    canonical_payment_method,
    compute_invoice_ym_for_purchase,
    generate_transactions_for_entry,
    is_income_category,
)
from core.importer import (
    parse_amount_cents,
    parse_date_flexible,
    parse_installments,
    parse_year_month_flexible,
)
from core.intelligence import normalize_merchant_key

DEFAULT_EXCEL_PATH = os.environ.get("FINANCE_EXCEL_PATH", "").strip()
DEFAULT_SHEET_NAME = "Lançamentos"

# Para leitura instantânea mesmo quando ws.max_row = 1.048.576
EMPTY_ROW_STREAK_STOP = 35

STANDARD_HEADERS = [
    "Data Compra",
    "Descrição",
    "Categoria",
    "Meio",
    "Valor",
    "Cartão",
    "Parcelas",
    "Nº Parcela",
    "Mês Competência",
    "Mês Fatura",
]


class ExcelStorageError(RuntimeError):
    """Erro base de acesso à planilha Excel."""


class ExcelNotFoundError(ExcelStorageError):
    """Arquivo .xlsx não encontrado no caminho configurado."""


class ExcelSheetNotFoundError(ExcelStorageError):
    """Aba esperada (ex: Lançamentos) não encontrada na planilha."""


class ExcelLockedError(ExcelStorageError):
    """Planilha aberta no Excel ou bloqueada pelo OneDrive."""


class ExcelStorage:
    """
    Camada de persistência espelhada na Planilha Financeira - Nova.xlsx:
    - Lê em passada única: Lançamentos (parando após 35 linhas vazias), Config (B3/B4),
      Listas (Categorias/Meios/Cartões) e Recorrentes.
    - Grava SOMENTE nas colunas A..H (Data Compra .. Nº Parcela), preservando 100%
      das fórmulas nas colunas I (Mês Competência), J (Mês Fatura) e L (_match).
    - Ao excluir, compacta apenas os valores A..H sem deslocar/quebrar fórmulas.
    - Cria backup automático antes de qualquer gravação (últimos 15 backups).
    """

    def __init__(
        self,
        excel_path: str | Path,
        sheet_name: str = DEFAULT_SHEET_NAME,
        backup_dir: str | Path | None = None,
        max_backups: int = 15,
    ) -> None:
        self.excel_path = Path(excel_path)
        self.sheet_name = sheet_name.strip() or DEFAULT_SHEET_NAME
        self.backup_dir = Path(backup_dir) if backup_dir else None
        self.max_backups = max_backups

    def check_status(self) -> dict[str, Any]:
        if not self.excel_path.exists():
            return {
                "connected": False,
                "exists": False,
                "path": str(self.excel_path),
                "sheet_name": self.sheet_name,
                "row_count": 0,
                "error": f"Arquivo não encontrado: {self.excel_path}",
            }
        try:
            snap = self.read_full_snapshot()
            return {
                "connected": True,
                "exists": True,
                "path": str(self.excel_path),
                "sheet_name": self.sheet_name,
                "row_count": len(snap["transactions"]),
                "error": None,
            }
        except ExcelStorageError as exc:
            return {
                "connected": False,
                "exists": True,
                "path": str(self.excel_path),
                "sheet_name": self.sheet_name,
                "row_count": 0,
                "error": str(exc),
            }

    def read_full_snapshot(self) -> dict[str, Any]:
        """Lê Lançamentos + Config + Listas + Recorrentes em uma única abertura read_only."""
        if not self.excel_path.exists():
            raise ExcelNotFoundError(f"Planilha não encontrada em: {self.excel_path}")

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                wb = openpyxl.load_workbook(self.excel_path, data_only=True, read_only=True)
        except PermissionError as exc:
            raise ExcelLockedError(
                "A planilha está aberta no Excel ou bloqueada pelo OneDrive. Feche-a e tente novamente."
            ) from exc
        except Exception as exc:
            raise ExcelStorageError(f"Erro ao abrir planilha: {exc}") from exc

        try:
            config = self._read_config_sheet(wb)
            listas = self._read_listas_sheet(wb)
            sheet_recurrings = self._read_recorrentes_sheet(wb, listas["categories"])

            ws = self._find_sheet(wb)
            rows_iter = ws.iter_rows(max_col=10, values_only=True)
            header_row = next(rows_iter, None)
            transactions: list[dict[str, Any]] = []

            if header_row:
                cols = self._resolve_columns_from_header(list(header_row))
                empty_streak = 0
                for row_idx, row_vals in enumerate(rows_iter, start=2):
                    vals = list(row_vals)
                    if self._is_row_empty(vals, cols):
                        empty_streak += 1
                        if empty_streak >= EMPTY_ROW_STREAK_STOP:
                            break
                        continue
                    empty_streak = 0
                    tx = self._parse_row_to_transaction(
                        row_idx=row_idx,
                        row_vals=vals,
                        cols=cols,
                        known_categories=listas["categories"],
                        closing_day=config["closing_day"],
                    )
                    if tx is not None:
                        transactions.append(tx)

            transactions.sort(key=lambda t: (t["tx_date"], t.get("excel_row", 0)), reverse=True)
            return {
                "transactions": transactions,
                "config": config,
                "categories_list": listas["categories"],
                "payment_methods_list": listas["payment_methods"],
                "cards_list": listas["cards"],
                "sheet_recurrings": sheet_recurrings,
            }
        finally:
            wb.close()

    def list_transactions(self) -> list[dict[str, Any]]:
        return self.read_full_snapshot()["transactions"]

    def update_config_days(self, closing_day: int, due_day: int) -> None:
        """Sincroniza Config!B3 (fechamento) e Config!B4 (vencimento) se a aba Config existir."""
        safe_closing = max(1, min(28, int(closing_day)))
        safe_due = max(1, min(28, int(due_day)))
        self._ensure_writable_or_create_backup()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                wb = openpyxl.load_workbook(self.excel_path, data_only=False)
        except PermissionError as exc:
            raise ExcelLockedError(
                "A planilha está aberta no Excel. Feche o Excel para atualizar as datas na aba Config."
            ) from exc

        try:
            cfg_sheet = self._find_optional_sheet(wb, "Config")
            if cfg_sheet is not None:
                cfg_sheet["B3"].value = safe_closing
                cfg_sheet["B4"].value = safe_due

            # Se a coluna J (Mês Fatura) tiver valores estáticos (sem fórmula), recalcula-os com o novo fechamento.
            # Se tiver fórmulas, openpyxl já limpa o cache ao salvar e a leitura recalcula usando safe_closing.
            ws_lanc = self._find_optional_sheet(wb, self.sheet_name)
            if ws_lanc is not None:
                header_vals = [ws_lanc.cell(row=1, column=c).value for c in range(1, 13)]
                cols = self._resolve_columns_from_header(header_vals)
                last_row = self._find_last_data_row_fast(ws_lanc, cols)
                inv_col = cols["invoice_month"]
                pay_col = cols["payment"]
                cat_col = cols["category"]
                date_col = cols["purchase_date"]
                for r in range(2, last_row + 1):
                    cur_inv = ws_lanc.cell(row=r, column=inv_col).value
                    if self._is_formula_cell(cur_inv):
                        continue
                    raw_pay = str(ws_lanc.cell(row=r, column=pay_col).value or "")
                    raw_cat = str(ws_lanc.cell(row=r, column=cat_col).value or "")
                    if canonical_payment_method(raw_pay) == "Crédito" and not is_income_category(raw_cat):
                        d_val = self._cell_to_date(ws_lanc.cell(row=r, column=date_col).value)
                        if d_val is not None:
                            iy, im = compute_invoice_ym_for_purchase(d_val, safe_closing)
                            ws_lanc.cell(row=r, column=inv_col).value = date(iy, im, 1)

            self._save_workbook_safely(wb)
        finally:
            wb.close()

    def create_transaction(
        self,
        *,
        amount_cents: int,
        merchant: str,
        bank_name: str,
        category: str,
        payment_method: str,
        tx_date: str,
        closing_day: int,
        due_day: int,
        total_installments: int = 1,
        amount_is_per_installment: bool = False,
    ) -> list[dict[str, Any]]:
        purchase_date = datetime.strptime(tx_date[:10], "%Y-%m-%d").date()
        norm_pay = canonical_payment_method(payment_method, bank_name, total_installments)
        final_bank = bank_name.strip()[:35] if norm_pay == "Crédito" else (bank_name.strip()[:35] if bank_name else "")

        generated = generate_transactions_for_entry(
            amount_cents=amount_cents,
            merchant=merchant.strip()[:60],
            bank_name=final_bank,
            category=category,
            payment_method=norm_pay,
            purchase_date=purchase_date,
            total_installments=total_installments,
            amount_is_per_installment=amount_is_per_installment,
        )

        self.append_transactions(generated, closing_day=closing_day, due_day=due_day)
        return generated

    def append_transactions(
        self,
        items: list[dict[str, Any]],
        *,
        closing_day: int,
        due_day: int,
    ) -> int:
        if not items:
            return 0
        self._ensure_writable_or_create_backup()

        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                wb = openpyxl.load_workbook(self.excel_path, data_only=False)
        except PermissionError as exc:
            raise ExcelLockedError(
                "A planilha está aberta no Excel. Feche o Excel para salvar o novo lançamento."
            ) from exc

        try:
            ws = self._find_sheet(wb)
            header_vals = [ws.cell(row=1, column=c).value for c in range(1, 13)]
            cols = self._resolve_columns_from_header(header_vals)

            last_row = self._find_last_data_row_fast(ws, cols)
            template_row = last_row if last_row >= 2 else None
            next_row = last_row + 1

            for item in items:
                self._write_transaction_to_row(
                    ws,
                    row_idx=next_row,
                    cols=cols,
                    tx=item,
                    closing_day=closing_day,
                    due_day=due_day,
                    template_row=template_row,
                )
                next_row += 1

            self._sync_excel_tables_range(ws, new_last_row=next_row - 1)
            self._save_workbook_safely(wb)
            return len(items)
        finally:
            wb.close()

    def import_transactions_dedup(
        self,
        incoming: list[dict[str, Any]],
        *,
        closing_day: int,
        due_day: int,
    ) -> dict[str, int]:
        if not incoming:
            return {"added_count": 0, "duplicate_count": 0}

        existing = self.list_transactions()
        sigs = {self._short_sig(tx) for tx in existing}
        to_add: list[dict[str, Any]] = []
        duplicates = 0

        for tx in incoming:
            sig = self._short_sig(tx)
            if sig in sigs:
                duplicates += 1
                continue
            sigs.add(sig)
            to_add.append(tx)

        if to_add:
            self.append_transactions(to_add, closing_day=closing_day, due_day=due_day)
        return {"added_count": len(to_add), "duplicate_count": duplicates}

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
        closing_day: int = 4,
        due_day: int = 11,
    ) -> bool:
        current_list = self.list_transactions()
        target = next((t for t in current_list if t["id"] == tx_id), None)
        if not target:
            return False

        self._ensure_writable_or_create_backup()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                wb = openpyxl.load_workbook(self.excel_path, data_only=False)
        except PermissionError as exc:
            raise ExcelLockedError(
                "A planilha está aberta no Excel. Feche o Excel para salvar a edição."
            ) from exc

        try:
            ws = self._find_sheet(wb)
            header_vals = [ws.cell(row=1, column=c).value for c in range(1, 13)]
            cols = self._resolve_columns_from_header(header_vals)

            norm_pay = canonical_payment_method(payment_method, bank_name or "", target.get("total_installments", 1))
            final_merchant = merchant.strip()[:60] if merchant else target["merchant"]
            final_bank = bank_name.strip()[:35] if bank_name is not None else target["bank_name"]
            final_amount = amount_cents if (amount_cents is not None and amount_cents > 0) else target["amount_cents"]
            final_date = tx_date[:10] if tx_date else target["tx_date"]

            group_id = target.get("installment_group_id")
            rows_to_update = (
                [t for t in current_list if t.get("installment_group_id") == group_id]
                if (group_id and target.get("total_installments", 1) > 1)
                else [target]
            )

            for row_tx in rows_to_update:
                r_idx = row_tx["excel_row"]
                updated_tx = dict(row_tx)
                updated_tx["category"] = category
                updated_tx["payment_method"] = norm_pay
                updated_tx["merchant"] = final_merchant
                updated_tx["bank_name"] = final_bank
                if row_tx["id"] == target["id"]:
                    updated_tx["amount_cents"] = final_amount
                    updated_tx["tx_date"] = final_date
                    updated_tx["purchase_date"] = final_date

                self._write_transaction_to_row(
                    ws,
                    row_idx=r_idx,
                    cols=cols,
                    tx=updated_tx,
                    closing_day=closing_day,
                    due_day=due_day,
                    template_row=r_idx,
                )

            self._save_workbook_safely(wb)
            return True
        finally:
            wb.close()

    def delete_transaction(self, tx_id: str) -> bool:
        current_list = self.list_transactions()
        target = next((t for t in current_list if t["id"] == tx_id), None)
        if not target:
            return False
        return self._compact_delete_rows([target["excel_row"]]) > 0

    def delete_installment_group(self, group_id: str) -> int:
        current_list = self.list_transactions()
        rows = [t["excel_row"] for t in current_list if t.get("installment_group_id") == group_id]
        if not rows:
            return 0
        return self._compact_delete_rows(rows)

    def _compact_delete_rows(self, row_indexes: list[int]) -> int:
        """
        Remove linhas compactando SOMENTE os valores das colunas de dados (A..H),
        preservando 100% das fórmulas das colunas I (Mês Competência), J (Mês Fatura) e L (_match)
        sem quebrar referências nem iterar 1 milhão de linhas!
        """
        to_delete = {r for r in row_indexes if r >= 2}
        if not to_delete:
            return 0

        self._ensure_writable_or_create_backup()
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", UserWarning)
                wb = openpyxl.load_workbook(self.excel_path, data_only=False)
        except PermissionError as exc:
            raise ExcelLockedError(
                "A planilha está aberta no Excel. Feche o Excel para excluir o lançamento."
            ) from exc

        try:
            ws = self._find_sheet(wb)
            header_vals = [ws.cell(row=1, column=c).value for c in range(1, 13)]
            cols = self._resolve_columns_from_header(header_vals)
            last_row = self._find_last_data_row_fast(ws, cols)

            data_col_indices = [
                cols["purchase_date"],
                cols["description"],
                cols["category"],
                cols["payment"],
                cols["amount"],
                cols["card"],
                cols["total_installments"],
                cols["installment_number"],
            ]

            # Verifica se as colunas I/J são fórmulas (se forem estáticas, compacta também)
            i_is_formula = self._is_formula_cell(ws.cell(row=2, column=cols["competence_month"]).value)
            j_is_formula = self._is_formula_cell(ws.cell(row=2, column=cols["invoice_month"]).value)
            if not i_is_formula:
                data_col_indices.append(cols["competence_month"])
            if not j_is_formula:
                data_col_indices.append(cols["invoice_month"])

            # Lê todas as linhas sobreviventes entre 2..last_row
            kept_rows: list[list[Any]] = []
            for r in range(2, last_row + 1):
                if r in to_delete:
                    continue
                kept_rows.append([ws.cell(row=r, column=c).value for c in data_col_indices])

            # Regrava linhas compactadas a partir da linha 2 e limpa sobras no final
            for idx, row_data in enumerate(kept_rows, start=2):
                for c_idx, val in zip(data_col_indices, row_data):
                    ws.cell(row=idx, column=c_idx).value = val

            new_last_row = 1 + len(kept_rows)
            for r in range(new_last_row + 1, last_row + 1):
                for c_idx in data_col_indices:
                    ws.cell(row=r, column=c_idx).value = None

            self._sync_excel_tables_range(ws, new_last_row=max(2, new_last_row))
            self._save_workbook_safely(wb)
            return len(to_delete)
        finally:
            wb.close()

    # ==================== LEITURA DE ABAS AUXILIARES ====================

    def _read_config_sheet(self, wb: openpyxl.Workbook) -> dict[str, int]:
        default_cfg = {"closing_day": 4, "due_day": 11}
        ws = self._find_optional_sheet(wb, "Config")
        if ws is None:
            return default_cfg
        rows = list(ws.iter_rows(min_row=1, max_row=10, max_col=3, values_only=True))
        closing = default_cfg["closing_day"]
        due = default_cfg["due_day"]
        for row in rows:
            if not row or len(row) < 2 or row[0] is None or row[1] is None:
                continue
            lbl = normalize_merchant_key(str(row[0]))
            if "fechamento" in lbl and isinstance(row[1], (int, float)):
                closing = max(1, min(28, int(row[1])))
            elif ("vencimento" in lbl or "pagamento" in lbl) and isinstance(row[1], (int, float)):
                due = max(1, min(28, int(row[1])))
        return {"closing_day": closing, "due_day": due}

    def _read_listas_sheet(self, wb: openpyxl.Workbook) -> dict[str, list[str]]:
        default_cats = [c["label"] for c in DEFAULT_CATEGORIES]
        default_pays = ["Crédito", "Débito", "Pix", "Dinheiro"]
        default_cards = list(DEFAULT_CARDS)

        ws = self._find_optional_sheet(wb, "Listas")
        if ws is None:
            return {"categories": default_cats, "payment_methods": default_pays, "cards": default_cards}

        rows = list(ws.iter_rows(min_row=1, max_row=60, max_col=8, values_only=True))
        if not rows:
            return {"categories": default_cats, "payment_methods": default_pays, "cards": default_cards}

        header = [normalize_merchant_key(str(x or "")) for x in rows[0]]
        cat_col = next((i for i, h in enumerate(header) if "categor" in h), 0)
        pay_col = next((i for i, h in enumerate(header) if "meio" in h), 2)
        card_col = next((i for i, h in enumerate(header) if "cart" in h), 4)

        cats, pays, cards = [], [], []
        for row in rows[1:]:
            if cat_col < len(row) and row[cat_col] and str(row[cat_col]).strip():
                cats.append(str(row[cat_col]).strip())
            if pay_col < len(row) and row[pay_col] and str(row[pay_col]).strip():
                pays.append(str(row[pay_col]).strip())
            if card_col < len(row) and row[card_col] and str(row[card_col]).strip():
                cards.append(str(row[card_col]).strip())

        return {
            "categories": cats or default_cats,
            "payment_methods": pays or default_pays,
            "cards": cards or default_cards,
        }

    def _read_recorrentes_sheet(
        self,
        wb: openpyxl.Workbook,
        known_categories: list[str],
    ) -> list[dict[str, Any]]:
        ws = self._find_optional_sheet(wb, "Recorrentes")
        if ws is None:
            return []
        rows = list(ws.iter_rows(min_row=1, max_row=100, max_col=8, values_only=True))
        if len(rows) < 2:
            return []

        headers = [normalize_merchant_key(str(h or "")) for h in rows[0]]

        def col_idx(default_idx: int | None, *matchers) -> int | None:
            for matcher in matchers:
                for i, h in enumerate(headers):
                    if h and matcher(h):
                        return i
            return default_idx

        desc_i = col_idx(0, lambda h: "descri" in h or "estabelec" in h or "nome" in h)
        cat_i = col_idx(1, lambda h: "categor" in h)
        pay_i = col_idx(2, lambda h: "meio" in h or "pagam" in h)
        val_i = col_idx(3, lambda h: "valor" in h)
        obs_i = col_idx(4, lambda h: "obs" in h or "nota" in h)
        day_i = col_idx(None, lambda h: h == "dia" or "venc" in h)

        def cell_at(row: tuple[Any, ...], idx: int | None) -> Any:
            return row[idx] if idx is not None and 0 <= idx < len(row) else None

        items: list[dict[str, Any]] = []
        for row in rows[1:]:
            raw_desc = cell_at(row, desc_i)
            if not row or not raw_desc:
                continue
            desc = str(raw_desc).strip()[:60]
            if not desc:
                continue
            cat = canonical_category(str(cell_at(row, cat_i) or ""), known_categories)
            pay = canonical_payment_method(str(cell_at(row, pay_i) or ""))
            amt_cents = self._cell_to_amount_cents(cell_at(row, val_i)) or 0
            obs = str(cell_at(row, obs_i) or "").strip()
            raw_day = cell_at(row, day_i)
            try:
                typical_day = max(1, min(28, int(raw_day))) if raw_day is not None else 1
            except (TypeError, ValueError):
                typical_day = 1
            items.append(
                {
                    "id": f"sheet-rec:{normalize_merchant_key(desc)}",
                    "normalized_merchant_key": normalize_merchant_key(desc),
                    "merchant_name": desc,
                    "category": cat,
                    "payment_method": pay,
                    "expected_amount_cents": amt_cents,
                    "typical_day_of_month": typical_day,
                    "obs": obs,
                    "source": "sheet",
                }
            )
        return items

    # ==================== HELPERS DE PLANILHA ====================

    def _find_sheet(self, wb: openpyxl.Workbook):
        ws = self._find_optional_sheet(wb, self.sheet_name)
        if ws is None:
            raise ExcelSheetNotFoundError(
                f"Aba '{self.sheet_name}' não encontrada. Abas disponíveis: {', '.join(wb.sheetnames)}"
            )
        return ws

    @staticmethod
    def _find_optional_sheet(wb: openpyxl.Workbook, target_name: str):
        if target_name in wb.sheetnames:
            return wb[target_name]
        wanted = normalize_merchant_key(target_name)
        for name in wb.sheetnames:
            if normalize_merchant_key(name) == wanted:
                return wb[name]
        return None

    def _resolve_columns_from_header(self, header_vals: list[Any]) -> dict[str, int]:
        headers = [normalize_merchant_key(str(v or "")) for v in header_vals]

        def find_col(default_1based: int, *matchers) -> int:
            for matcher in matchers:
                for idx, h in enumerate(headers, start=1):
                    if h and matcher(h):
                        return idx
            return default_1based

        return {
            "purchase_date": find_col(1, lambda h: "data" in h and "compra" in h, lambda h: h == "data"),
            "description": find_col(2, lambda h: "descri" in h, lambda h: "estabelecimento" in h),
            "category": find_col(3, lambda h: "categor" in h or "tipo" in h),
            "payment": find_col(4, lambda h: h == "meio" or "meio" in h or "pagamento" in h),
            "amount": find_col(5, lambda h: h == "valor" or "valor" in h),
            "card": find_col(6, lambda h: "cart" in h or "banco" in h),
            "total_installments": find_col(
                7,
                lambda h: h in ("parcelas", "total parcelas") or ("parcela" in h and "n" not in h and "num" not in h),
            ),
            "installment_number": find_col(
                8,
                lambda h: ("n" in h or "num" in h) and "parcela" in h,
                lambda h: h == "parcela",
            ),
            "competence_month": find_col(9, lambda h: "compet" in h),
            "invoice_month": find_col(10, lambda h: "fatura" in h),
        }

    @staticmethod
    def _is_row_empty(row_vals: list[Any], cols: dict[str, int]) -> bool:
        for key in ("purchase_date", "description", "amount"):
            idx = cols[key] - 1
            if 0 <= idx < len(row_vals) and row_vals[idx] is not None and str(row_vals[idx]).strip():
                return False
        return True

    def _parse_row_to_transaction(
        self,
        *,
        row_idx: int,
        row_vals: list[Any],
        cols: dict[str, int],
        known_categories: list[str],
        closing_day: int,
    ) -> dict[str, Any] | None:
        def raw_val(col_key: str) -> Any:
            idx = cols[col_key] - 1
            return row_vals[idx] if 0 <= idx < len(row_vals) else None

        desc_obj = raw_val("description")
        desc = re.sub(r"[\x00-\x1f\x7f]+", " ", str(desc_obj or "")).strip()[:60]
        amount_cents = self._cell_to_amount_cents(raw_val("amount"))
        if not desc or amount_cents is None or amount_cents <= 0:
            return None

        purchase_date = self._cell_to_date(raw_val("purchase_date"))
        comp_ym = self._cell_to_year_month(raw_val("competence_month"))
        inv_ym = self._cell_to_year_month(raw_val("invoice_month"))
        inst_num, total_inst = parse_installments(
            str(raw_val("installment_number") or ""),
            str(raw_val("total_installments") or ""),
        )

        # Data efetiva para competência mensal (usa Data Compra preservando o mês de competência)
        effective_date = purchase_date or date.today()
        if comp_ym is not None and (effective_date.year, effective_date.month) != comp_ym:
            effective_date = date(comp_ym[0], comp_ym[1], min(effective_date.day, 28))

        raw_cat = str(raw_val("category") or "").strip()
        raw_pay = str(raw_val("payment") or "").strip()
        raw_card = re.sub(r"[\x00-\x1f\x7f]+", " ", str(raw_val("card") or "")).strip()[:35]

        category = canonical_category(raw_cat, known_categories)
        payment_method = canonical_payment_method(raw_pay, raw_card, total_inst)
        if raw_card and raw_card != "-":
            bank_name = raw_card
        elif payment_method == "Pix":
            bank_name = "Pix"
        elif payment_method == "Dinheiro":
            bank_name = "Carteira"
        else:
            bank_name = "Conta"

        # Mês de fatura (para Crédito): prioriza a fórmula calculada na coluna J; fallback na regra DAY <= closing_day
        invoice_ym_str = None
        if payment_method == "Crédito" and not is_income_category(category):
            if inv_ym is not None:
                invoice_ym_str = f"{inv_ym[0]:04d}-{inv_ym[1]:02d}"
            else:
                iy, im = compute_invoice_ym_for_purchase(effective_date, closing_day)
                invoice_ym_str = f"{iy:04d}-{im:02d}"

        # Agrupa parcelas da mesma compra por (Descrição + Cartão + Parcelas)
        group_id = None
        if total_inst > 1:
            seed = f"{normalize_merchant_key(desc)}|{normalize_merchant_key(bank_name)}|{total_inst}"
            group_id = str(uuid.uuid5(uuid.NAMESPACE_OID, seed))

        tx = {
            "excel_row": row_idx,
            "amount_cents": amount_cents,
            "merchant": desc,
            "bank_name": bank_name,
            "tx_date": effective_date.isoformat(),
            "purchase_date": (purchase_date or effective_date).isoformat(),
            "invoice_ym": invoice_ym_str,
            "category": category,
            "payment_method": payment_method,
            "status": "CONFIRMED",
            "installment_group_id": group_id,
            "installment_number": inst_num,
            "total_installments": total_inst,
        }
        tx["id"] = f"xlsx:{row_idx}:{self._short_sig(tx)}"
        return tx

    def _write_transaction_to_row(
        self,
        ws,
        *,
        row_idx: int,
        cols: dict[str, int],
        tx: dict[str, Any],
        closing_day: int,
        due_day: int,
        template_row: int | None,
    ) -> None:
        tx_date = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
        purchase_iso = tx.get("purchase_date") or tx["tx_date"]
        purchase_date = datetime.strptime(purchase_iso[:10], "%Y-%m-%d").date()

        norm_pay = canonical_payment_method(tx["payment_method"], tx.get("bank_name", ""), tx.get("total_installments", 1))
        total_inst = int(tx.get("total_installments", 1))
        inst_num = int(tx.get("installment_number", 1))

        # Escreve SOMENTE colunas A..H — preservando intactas as fórmulas em I, J e L!
        card_val = tx["bank_name"] if norm_pay == "Crédito" and tx.get("bank_name") not in ("Conta", "Planilha", "Pix", "Carteira") else None
        values_by_col: dict[int, Any] = {
            cols["purchase_date"]: purchase_date,
            cols["description"]: tx["merchant"],
            cols["category"]: tx["category"],
            cols["payment"]: norm_pay,
            cols["amount"]: round(tx["amount_cents"] / 100.0, 2),
            cols["card"]: card_val,
            cols["total_installments"]: total_inst if total_inst > 1 else None,
            cols["installment_number"]: inst_num if total_inst > 1 else None,
        }

        for col_idx, val in values_by_col.items():
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.value = val
            if template_row is not None and template_row != row_idx:
                tpl_cell = ws.cell(row=template_row, column=col_idx)
                if tpl_cell.number_format:
                    cell.number_format = tpl_cell.number_format
            else:
                if col_idx == cols["purchase_date"]:
                    cell.number_format = "dd/mm/yyyy"
                elif col_idx == cols["amount"]:
                    cell.number_format = 'R$ #,##0.00'

        # Colunas I, J e L: se já existir fórmula na linha, NÃO sobrescreve!
        # Se a célula estiver vazia e a linha anterior tiver fórmula, propaga a fórmula ajustando a linha.
        for formula_col in (cols["competence_month"], cols["invoice_month"], 12):
            cur_val = ws.cell(row=row_idx, column=formula_col).value
            if self._is_formula_cell(cur_val):
                continue
            if template_row is not None and template_row >= 2 and template_row != row_idx:
                tpl_val = ws.cell(row=template_row, column=formula_col).value
                if self._is_formula_cell(tpl_val):
                    ws.cell(row=row_idx, column=formula_col).value = self._shift_formula_row(
                        str(tpl_val), template_row, row_idx
                    )
                    tpl_fmt = ws.cell(row=template_row, column=formula_col).number_format
                    if tpl_fmt:
                        ws.cell(row=row_idx, column=formula_col).number_format = tpl_fmt
                    continue
            # Fallback para planilhas sem fórmulas em I/J
            if formula_col == cols["competence_month"]:
                ws.cell(row=row_idx, column=formula_col).value = date(tx_date.year, tx_date.month, 1)
                ws.cell(row=row_idx, column=formula_col).number_format = "mm/yyyy"
            elif formula_col == cols["invoice_month"]:
                if norm_pay == "Crédito" and not is_income_category(tx["category"]):
                    iy, im = compute_invoice_ym_for_purchase(tx_date, closing_day)
                    ws.cell(row=row_idx, column=formula_col).value = date(iy, im, 1)
                    ws.cell(row=row_idx, column=formula_col).number_format = "mm/yyyy"
                else:
                    ws.cell(row=row_idx, column=formula_col).value = None

    @staticmethod
    def _is_formula_cell(val: Any) -> bool:
        return isinstance(val, str) and val.startswith("=")

    @staticmethod
    def _shift_formula_row(formula: str, old_row: int, new_row: int) -> str:
        # Substitui referências relativas/mistas daquela linha (ex: $A244 -> $A245) mantendo $B$3 intacto
        return re.sub(
            rf"(\$?[A-Z]{{1,3}}){old_row}\b",
            rf"\g<1>{new_row}",
            formula,
        )

    def _find_last_data_row_fast(self, ws, cols: dict[str, int]) -> int:
        """Varre de cima para baixo e para após 35 linhas vazias (evita varrer 1.048.576 linhas!)."""
        date_col = cols["purchase_date"]
        desc_col = cols["description"]
        val_col = cols["amount"]
        last = 1
        empty_streak = 0
        max_scan = min(ws.max_row or 1, 50_000)

        for r in range(2, max_scan + 1):
            a = ws.cell(row=r, column=date_col).value
            b = ws.cell(row=r, column=desc_col).value
            e = ws.cell(row=r, column=val_col).value
            has_data = any(x is not None and str(x).strip() != "" for x in (a, b, e))
            if has_data:
                last = r
                empty_streak = 0
            else:
                empty_streak += 1
                if empty_streak >= EMPTY_ROW_STREAK_STOP:
                    break
        return last

    def _sync_excel_tables_range(self, ws, new_last_row: int) -> None:
        if not ws.tables:
            return
        safe_last = max(2, new_last_row)
        for tbl in ws.tables.values():
            m = re.match(r"^([A-Z]+)(\d+):([A-Z]+)(\d+)$", tbl.ref.upper())
            if m:
                start_col, start_row, end_col, _ = m.groups()
                if int(start_row) == 1:
                    tbl.ref = f"{start_col}{start_row}:{end_col}{safe_last}"

    def _ensure_writable_or_create_backup(self) -> None:
        if not self.excel_path.exists():
            raise ExcelNotFoundError(f"Planilha não encontrada em: {self.excel_path}")

        try:
            with open(self.excel_path, "r+b"):
                pass
        except PermissionError as exc:
            raise ExcelLockedError(
                "A planilha está aberta no Excel ou bloqueada pelo OneDrive. Feche o Excel e tente novamente."
            ) from exc

        if self.backup_dir is not None:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            backup_file = self.backup_dir / f"backup_{stamp}.xlsx"
            shutil.copy2(self.excel_path, backup_file)
            self._prune_old_backups()

    def _prune_old_backups(self) -> None:
        if self.backup_dir is None or not self.backup_dir.exists():
            return
        backups = sorted(self.backup_dir.glob("backup_*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in backups[self.max_backups:]:
            try:
                old.unlink()
            except OSError:
                pass

    def _save_workbook_safely(self, wb: openpyxl.Workbook) -> None:
        try:
            wb.save(self.excel_path)
        except PermissionError as exc:
            raise ExcelLockedError(
                "Não foi possível salvar porque o Excel travou o arquivo. Feche a planilha no Excel e tente novamente."
            ) from exc

    @staticmethod
    def _cell_to_amount_cents(val: Any) -> int | None:
        if val is None:
            return None
        if isinstance(val, (int, float)):
            return abs(round(float(val) * 100))
        return parse_amount_cents(str(val))

    @staticmethod
    def _cell_to_date(val: Any) -> date | None:
        if val is None:
            return None
        if isinstance(val, datetime):
            return val.date()
        if isinstance(val, date):
            return val
        return parse_date_flexible(str(val).strip())

    @staticmethod
    def _cell_to_year_month(val: Any) -> tuple[int, int] | None:
        if val is None:
            return None
        if isinstance(val, datetime):
            return val.year, val.month
        if isinstance(val, date):
            return val.year, val.month
        return parse_year_month_flexible(str(val).strip())

    @staticmethod
    def _short_sig(tx: dict[str, Any]) -> str:
        raw = f"{tx['tx_date'][:10]}|{normalize_merchant_key(tx['merchant'])}|{tx['amount_cents']}|{tx.get('installment_number', 1)}/{tx.get('total_installments', 1)}"
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:10]


def create_empty_template_workbook(target_path: Path, sheet_name: str = DEFAULT_SHEET_NAME) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = sheet_name
    for idx, title in enumerate(STANDARD_HEADERS, start=1):
        ws.cell(row=1, column=idx, value=title)
    for idx in range(1, len(STANDARD_HEADERS) + 1):
        ws.column_dimensions[get_column_letter(idx)].width = 16
    wb.save(target_path)
    wb.close()
