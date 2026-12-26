from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.worksheet.table import Table

from core.excel_storage import (
    DEFAULT_SHEET_NAME,
    ExcelStorage,
    create_empty_template_workbook,
)


def _formula_i(r: int) -> str:
    return f'=IF($A{r}="","",DATE(YEAR($A{r}),MONTH($A{r}),1))'


def _formula_j(r: int) -> str:
    return (
        f'=IF($A{r}="","",IF($D{r}<>"Crédito","",IF(DAY($A{r})<Config!$B$3,'
        f'DATE(YEAR($A{r}),MONTH($A{r}),1),DATE(YEAR($A{r}),MONTH($A{r})+1,1))))'
    )


def _formula_l(r: int) -> str:
    return f'=IF($A{r}="","",ROW())'


class ExcelStorageTests(unittest.TestCase):
    def test_crud_preserves_formulas_in_I_J_L_reads_metadata_and_creates_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            xlsx_path = tmp_dir / "Planilha Financeira - Nova.xlsx"
            backup_dir = tmp_dir / "backups"

            create_empty_template_workbook(xlsx_path, DEFAULT_SHEET_NAME)

            # Simula fielmente a estrutura da planilha real: Lançamentos (com fórmulas em I, J, L),
            # Config (B3=4, B4=11), Listas (Categorias/Meios/Cartões) e Recorrentes
            wb = openpyxl.load_workbook(xlsx_path)
            ws_lanc = wb[DEFAULT_SHEET_NAME]
            ws_lanc.cell(row=1, column=12, value="_match")

            # Linha 2 com dado inicial
            ws_lanc.cell(row=2, column=1, value=datetime(2026, 9, 10))
            ws_lanc.cell(row=2, column=2, value="Padaria Central")
            ws_lanc.cell(row=2, column=3, value="Comida/Delivery")
            ws_lanc.cell(row=2, column=4, value="Crédito")
            ws_lanc.cell(row=2, column=5, value=45.50)
            ws_lanc.cell(row=2, column=6, value="Nubank")
            ws_lanc.cell(row=2, column=7, value=1)
            ws_lanc.cell(row=2, column=8, value=1)

            # Pré-popula fórmulas I, J, L nas linhas 2..10 (como a planilha real faz)
            for r in range(2, 11):
                ws_lanc.cell(row=r, column=9, value=_formula_i(r))
                ws_lanc.cell(row=r, column=10, value=_formula_j(r))
                ws_lanc.cell(row=r, column=12, value=_formula_l(r))

            ws_lanc.add_table(Table(displayName="TabelaLancamentos", ref="A1:J2"))

            # Aba Config
            ws_cfg = wb.create_sheet("Config")
            ws_cfg["A3"] = "Dia de fechamento da fatura"
            ws_cfg["B3"] = 4
            ws_cfg["A4"] = "Dia de vencimento da fatura"
            ws_cfg["B4"] = 11

            # Aba Listas
            ws_listas = wb.create_sheet("Listas")
            ws_listas["A1"] = "Categorias"
            ws_listas["B1"] = "Meios"
            ws_listas["C1"] = "Cartões"
            for idx, cat in enumerate(["Comida/Delivery", "Eletrônicos", "Lazer", "Receita", "Outros"], start=2):
                ws_listas.cell(row=idx, column=1, value=cat)
            for idx, meio in enumerate(["Débito", "Pix", "Dinheiro", "Crédito"], start=2):
                ws_listas.cell(row=idx, column=2, value=meio)
            for idx, card in enumerate(["Nubank", "Itaú"], start=2):
                ws_listas.cell(row=idx, column=3, value=card)

            # Aba Recorrentes (incluindo valor negativo para desconto em folha)
            ws_rec = wb.create_sheet("Recorrentes")
            ws_rec.append(["Dia", "Descrição", "Categoria", "Meio", "Valor", "Cartão", "Observação"])
            ws_rec.append([19, "Streaming Plus", "Assinaturas", "Crédito", 29.90, "Nubank", "Assinatura"])
            ws_rec.append([30, "Plano Saude", "Custo Fixo", "Débito", -85.00, "", "Desconto folha"])

            # Aba Resumo com fórmula
            ws_resumo = wb.create_sheet("Resumo")
            ws_resumo["A1"] = "Total"
            ws_resumo["B1"] = "=SUM(Lançamentos!E:E)"
            wb.save(xlsx_path)
            wb.close()

            storage = ExcelStorage(xlsx_path, DEFAULT_SHEET_NAME, backup_dir=backup_dir)

            # 1. Snapshot completo (Config + Listas + Recorrentes + Lançamentos)
            snap = storage.read_full_snapshot()
            self.assertEqual(snap["config"], {"closing_day": 4, "due_day": 11})
            self.assertIn("Comida/Delivery", snap["categories_list"])
            self.assertIn("Receita", snap["categories_list"])
            self.assertEqual(snap["cards_list"], ["Nubank", "Itaú"])
            self.assertEqual(len(snap["sheet_recurrings"]), 2)
            conv = next(r for r in snap["sheet_recurrings"] if r["merchant_name"] == "Plano Saude")
            self.assertEqual(conv["expected_amount_cents"], 8500)
            self.assertEqual(conv["source"], "sheet")

            self.assertEqual(len(snap["transactions"]), 1)
            self.assertEqual(snap["transactions"][0]["merchant"], "Padaria Central")
            self.assertEqual(snap["transactions"][0]["amount_cents"], 4550)
            self.assertEqual(snap["transactions"][0]["invoice_ym"], "2026-10")

            # 2. Cria compra parcelada em 3x direto na aba Lançamentos
            created = storage.create_transaction(
                amount_cents=30000,
                merchant="Amazon BR",
                bank_name="Itaú",
                category="Eletrônicos",
                payment_method="Crédito",
                tx_date="2026-11-20",
                closing_day=4,
                due_day=11,
                total_installments=3,
            )
            self.assertEqual(len(created), 3)

            # Backup automático deve ter sido criado
            backups = list(backup_dir.glob("backup_*.xlsx"))
            self.assertGreaterEqual(len(backups), 1)

            # Verifica que TODAS as fórmulas em I, J, L permaneceram intactas após escrita!
            wb_check = openpyxl.load_workbook(xlsx_path, data_only=False)
            self.assertIn("Resumo", wb_check.sheetnames)
            self.assertEqual(wb_check["Resumo"]["B1"].value, "=SUM(Lançamentos!E:E)")
            ws_check = wb_check[DEFAULT_SHEET_NAME]
            self.assertEqual(ws_check.tables["TabelaLancamentos"].ref, "A1:J5")
            for r in range(2, 11):
                self.assertEqual(ws_check.cell(row=r, column=9).value, _formula_i(r))
                self.assertEqual(ws_check.cell(row=r, column=10).value, _formula_j(r))
                self.assertEqual(ws_check.cell(row=r, column=12).value, _formula_l(r))
            wb_check.close()

            # 3. Edita categoria da série parcelada
            after_add = storage.list_transactions()
            self.assertEqual(len(after_add), 4)
            amazon_tx = next(t for t in after_add if t["merchant"] == "Amazon BR")
            updated_ok = storage.update_transaction(
                amazon_tx["id"],
                category="Lazer",
                payment_method="Crédito",
                closing_day=4,
                due_day=11,
            )
            self.assertTrue(updated_ok)
            after_edit = storage.list_transactions()
            amazon_items = [t for t in after_edit if t["merchant"] == "Amazon BR"]
            self.assertEqual(len(amazon_items), 3)
            self.assertTrue(all(t["category"] == "Lazer" for t in amazon_items))

            # 4. Exclui toda a série parcelada (compacta somente A..H, preservando fórmulas I, J, L!)
            group_id = amazon_items[0]["installment_group_id"]
            deleted_count = storage.delete_installment_group(group_id)
            self.assertEqual(deleted_count, 3)

            final_list = storage.list_transactions()
            self.assertEqual(len(final_list), 1)
            self.assertEqual(final_list[0]["merchant"], "Padaria Central")

            wb_after_del = openpyxl.load_workbook(xlsx_path, data_only=False)
            ws_after_del = wb_after_del[DEFAULT_SHEET_NAME]
            for r in range(2, 11):
                self.assertEqual(ws_after_del.cell(row=r, column=9).value, _formula_i(r))
                self.assertEqual(ws_after_del.cell(row=r, column=10).value, _formula_j(r))
                self.assertEqual(ws_after_del.cell(row=r, column=12).value, _formula_l(r))
            # Linhas 3..5 limpas em A..H
            self.assertIsNone(ws_after_del.cell(row=3, column=1).value)
            self.assertIsNone(ws_after_del.cell(row=3, column=2).value)
            wb_after_del.close()

            # 5. Atualiza dias na aba Config e verifica recálculo imediato de invoice_ym (compra dia 10 com fechamento dia 15 -> mesmo mês!)
            storage.update_config_days(closing_day=15, due_day=22)
            snap2 = storage.read_full_snapshot()
            self.assertEqual(snap2["config"], {"closing_day": 15, "due_day": 22})
            self.assertEqual(snap2["transactions"][0]["invoice_ym"], "2026-09")


if __name__ == "__main__":
    unittest.main()
