from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from datetime import date
from pathlib import Path

import openpyxl

from core.billing import (
    build_monthly_stacked_bars,
    compute_invoice_overview,
    compute_invoice_ym_for_purchase,
    expand_missing_future_installments,
    generate_transactions_for_entry,
    list_available_months,
    resolve_anchor_date,
    split_amount_cents,
)
from core.database import FinanceDatabase
from core.importer import import_spreadsheet_bytes, parse_installments
from core.intelligence import (
    detect_recurring_candidates,
    find_merchant_rule_match,
    normalize_merchant_key,
)


class CoreFinanceTests(unittest.TestCase):
    def test_split_amount_cents_remainder_on_first_parcel(self) -> None:
        shares = split_amount_cents(10000, 3, amount_is_per_installment=False)
        self.assertEqual(shares, [3334, 3333, 3333])
        self.assertEqual(sum(shares), 10000)

    def test_exact_excel_closing_day_rule(self) -> None:
        # Regra exata da planilha: DAY < Config!B3 (4) -> mesmo mês; DAY >= 4 -> mês seguinte
        self.assertEqual(compute_invoice_ym_for_purchase(date(2026, 12, 3), closing_day=4), (2026, 12))
        self.assertEqual(compute_invoice_ym_for_purchase(date(2026, 12, 4), closing_day=4), (2027, 1))
        self.assertEqual(compute_invoice_ym_for_purchase(date(2026, 12, 15), closing_day=4), (2027, 1))

    def test_swapped_installment_columns_and_auto_future_projection(self) -> None:
        # Colunas invertidas (G=1, H=2) -> normaliza para 1/2
        self.assertEqual(parse_installments("2", "1"), (1, 2))
        self.assertEqual(parse_installments("1", "2"), (1, 2))

        # Compra em 3x onde apenas 1/3 foi digitada manualmente no Excel -> projeta 2/3 e 3/3
        txs = [
            {
                "id": "xlsx:349",
                "amount_cents": 9995,
                "merchant": "Loja Online - Presente",
                "bank_name": "Nubank",
                "tx_date": "2026-12-19",
                "invoice_ym": "2027-01",
                "category": "Presentes",
                "payment_method": "Crédito",
                "status": "CONFIRMED",
                "installment_group_id": "grp-presente",
                "installment_number": 1,
                "total_installments": 3,
            },
            # Compra antiga 1/2 já vencida no passado não deve gerar projeção atrasada
            {
                "id": "xlsx:234",
                "amount_cents": 17250,
                "merchant": "Otica Exemplo",
                "bank_name": "Nubank",
                "tx_date": "2026-09-18",
                "invoice_ym": "2026-10",
                "category": "Outros",
                "payment_method": "Crédito",
                "status": "CONFIRMED",
                "installment_group_id": "grp-otica",
                "installment_number": 1,
                "total_installments": 2,
            },
            # Série antiga cuja parcela 5/5 já existe com descrição diferente não deve duplicar
            {
                "id": "xlsx:219",
                "amount_cents": 15000,
                "merchant": "Ingressos Parque Tematico",
                "bank_name": "Nubank",
                "tx_date": "2026-09-05",
                "invoice_ym": "2026-10",
                "category": "Lazer",
                "payment_method": "Crédito",
                "status": "CONFIRMED",
                "installment_group_id": "grp-parque-old",
                "installment_number": 2,
                "total_installments": 5,
            },
            {
                "id": "xlsx:326",
                "amount_cents": 15000,
                "merchant": "Parque Tematico",
                "bank_name": "Nubank",
                "tx_date": "2026-12-04",
                "invoice_ym": "2027-01",
                "category": "Viagem",
                "payment_method": "Crédito",
                "status": "CONFIRMED",
                "installment_group_id": "grp-parque-new",
                "installment_number": 5,
                "total_installments": 5,
            },
        ]
        proj = expand_missing_future_installments(txs, closing_day=4, today=date(2026, 12, 19))
        self.assertEqual(len(proj), 2)
        self.assertEqual([p["installment_number"] for p in proj], [2, 3])
        self.assertEqual([p["invoice_ym"] for p in proj], ["2027-02", "2027-03"])

        inv = compute_invoice_overview(txs, closing_day=4, due_day=11, months_ahead=3, today=date(2026, 12, 19))
        self.assertEqual(inv["open_ym"], "2027-01")
        self.assertEqual(inv["open_invoice_cents"], 9995 + 15000)  # Presente 1/3 + Parque Tematico 5/5 (sem duplicar!)
        self.assertEqual(inv["upcoming_invoices"][0]["total_cents"], 9995)  # fev/2027
        self.assertEqual(inv["upcoming_invoices"][1]["total_cents"], 9995)  # mar/2027
        self.assertEqual(inv["upcoming_invoices"][2]["total_cents"], 0)     # abr/2027

        # Projeção de 6 meses (Próximas 6m) deve bater 1-para-1 com Fatura Aberta + Próximas Faturas!
        proj_bars = build_monthly_stacked_bars(txs, is_projection=True, anchor_date=date(2026, 12, 19), closing_day=4)
        self.assertEqual(proj_bars[0]["ym"], "2027-01")
        self.assertEqual(proj_bars[0]["total_cents"], inv["open_invoice_cents"])
        self.assertEqual(proj_bars[1]["ym"], "2027-02")
        self.assertEqual(proj_bars[1]["total_cents"], inv["upcoming_invoices"][0]["total_cents"])
        self.assertEqual(proj_bars[2]["ym"], "2027-03")
        self.assertEqual(proj_bars[2]["total_cents"], inv["upcoming_invoices"][1]["total_cents"])

    def test_installments_and_invoice_projection(self) -> None:
        txs = generate_transactions_for_entry(
            amount_cents=60000,
            merchant="Amazon",
            bank_name="Nubank",
            category="Eletrônicos",
            payment_method="Crédito",
            purchase_date=date(2026, 11, 20),
            total_installments=3,
        )
        self.assertEqual(len(txs), 3)
        self.assertEqual(txs[0]["tx_date"], "2026-11-20")
        self.assertEqual(txs[1]["tx_date"], "2026-12-20")
        self.assertEqual(txs[2]["tx_date"], "2027-01-20")

        overview = compute_invoice_overview(
            txs,
            closing_day=4,
            due_day=11,
            months_ahead=3,
            today=date(2026, 11, 20),
        )
        self.assertEqual(overview["open_ym"], "2026-12")
        self.assertEqual(overview["open_invoice_cents"], 20000)
        self.assertEqual(overview["upcoming_invoices"][0]["total_cents"], 20000)
        self.assertEqual(overview["upcoming_invoices"][1]["total_cents"], 20000)
        self.assertEqual(overview["upcoming_invoices"][2]["total_cents"], 0)
        self.assertEqual(overview["invoices_by_ym"]["2026-12"]["total_cents"], 20000)

    def test_anchor_date_and_available_months(self) -> None:
        txs = [
            {"tx_date": "2026-08-10", "status": "CONFIRMED"},
            {"tx_date": "2026-09-29", "status": "CONFIRMED"},
            {"tx_date": "2026-11-15", "status": "CONFIRMED"},
        ]
        # Com today=2026-10-10, ancora no último mês realizado (2026-09-29)
        self.assertEqual(resolve_anchor_date(txs, today=date(2026, 10, 10)), date(2026, 9, 29))
        months = list_available_months(txs)
        self.assertEqual([m["ym"] for m in months], ["2026-08", "2026-09", "2026-11"])

    def test_merchant_memory_normalization_and_matching(self) -> None:
        key = normalize_merchant_key("Supermercado São João")
        self.assertEqual(key, "supermercado sao joao")
        rules = {
            key: {
                "normalized_key": key,
                "display_name": "Supermercado São João",
                "category": "Mercado",
                "preferred_payment_method": "Pix",
                "usage_count": 3,
            }
        }
        match = find_merchant_rule_match("SUPERMERCADO SAO JOAO", rules)
        self.assertIsNotNone(match)
        self.assertEqual(match["category"], "Mercado")

    def test_recurring_detector_identifies_fixed_and_ignores_installments_and_income(self) -> None:
        txs = [
            {"amount_cents": 11990, "merchant": "Internet Fibra", "tx_date": "2026-09-10", "category": "Moradia", "payment_method": "Pix", "status": "CONFIRMED", "total_installments": 1},
            {"amount_cents": 11990, "merchant": "Internet Fibra", "tx_date": "2026-10-10", "category": "Moradia", "payment_method": "Pix", "status": "CONFIRMED", "total_installments": 1},
            {"amount_cents": 12990, "merchant": "Internet Fibra", "tx_date": "2026-11-10", "category": "Moradia", "payment_method": "Pix", "status": "CONFIRMED", "total_installments": 1},
            {"amount_cents": 500000, "merchant": "Salário Mensal", "tx_date": "2026-09-05", "category": "Receita", "payment_method": "Pix", "status": "CONFIRMED", "total_installments": 1},
            {"amount_cents": 500000, "merchant": "Salário Mensal", "tx_date": "2026-10-05", "category": "Receita", "payment_method": "Pix", "status": "CONFIRMED", "total_installments": 1},
            {"amount_cents": 15000, "merchant": "Notebook", "tx_date": "2026-10-05", "category": "Eletrônicos", "payment_method": "Crédito", "status": "CONFIRMED", "total_installments": 6},
            {"amount_cents": 15000, "merchant": "Notebook", "tx_date": "2026-11-05", "category": "Eletrônicos", "payment_method": "Crédito", "status": "CONFIRMED", "total_installments": 6},
        ]
        detected = detect_recurring_candidates(txs, [], set(), today=date(2026, 11, 20))
        self.assertEqual(len(detected), 1)
        self.assertEqual(detected[0]["merchant_name"], "Internet Fibra")
        self.assertEqual(detected[0]["price_delta_percent"], 8)

    def test_import_tsv_and_xlsx_with_dedup_in_sqlite(self) -> None:
        tsv = (
            "Data Compra\tDescrição\tCategoria\tMeio\tValor\tCartão\tParcelas\tNº Parcela\tMês Competência\tMês Fatura\n"
            "15/10/2026\tAmazon BR\tEletrônicos\tCrédito\tR$ 150,00\tNubank\t3\t1\t10/2026\t11/2026\n"
            "15/10/2026\tAmazon BR\tEletrônicos\tCrédito\tR$ 150,00\tNubank\t3\t2\t11/2026\t12/2026\n"
        ).encode("utf-8")
        res = import_spreadsheet_bytes(tsv)
        self.assertIsNone(res["error_message"])
        self.assertEqual(len(res["transactions"]), 2)
        self.assertEqual(res["transactions"][0]["installment_group_id"], res["transactions"][1]["installment_group_id"])
        self.assertEqual(res["transactions"][0]["category"], "Eletrônicos")
        self.assertEqual(res["transactions"][0]["payment_method"], "Crédito")

        # Testa também .xlsx binário com sharedStrings e serial de data Excel
        shared_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            "<si><t>Data Compra</t></si><si><t>Descrição</t></si><si><t>Categoria</t></si>"
            "<si><t>Meio</t></si><si><t>Valor</t></si><si><t>Cartão</t></si>"
            "<si><t>Parcelas</t></si><si><t>Nº Parcela</t></si>"
            "<si><t>Mês Competência</t></si><si><t>Mês Fatura</t></si>"
            "<si><t>Padaria Central</t></si><si><t>Comida/Delivery</t></si>"
            "<si><t>Crédito</t></si><si><t>Itaú</t></si><si><t>nov/2026</t></si>"
            "</sst>"
        )
        sheet_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1">'
            '<c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1" t="s"><v>2</v></c>'
            '<c r="D1" t="s"><v>3</v></c><c r="E1" t="s"><v>4</v></c><c r="F1" t="s"><v>5</v></c>'
            '<c r="G1" t="s"><v>6</v></c><c r="H1" t="s"><v>7</v></c><c r="I1" t="s"><v>8</v></c><c r="J1" t="s"><v>9</v></c>'
            "</row>"
            '<row r="2">'
            '<c r="A2"><v>46340</v></c><c r="B2" t="s"><v>10</v></c><c r="C2" t="s"><v>11</v></c>'
            '<c r="D2" t="s"><v>12</v></c><c r="E2"><v>48.9</v></c><c r="F2" t="s"><v>13</v></c>'
            '<c r="G2"><v>1</v></c><c r="H2"><v>1</v></c><c r="I2" t="s"><v>14</v></c><c r="J2" t="s"><v>14</v></c>'
            "</row></sheetData></worksheet>"
        )
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("xl/sharedStrings.xml", shared_xml)
            zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

        xlsx_res = import_spreadsheet_bytes(buf.getvalue())
        self.assertIsNone(xlsx_res["error_message"])
        self.assertEqual(xlsx_res["detected_format"], "Excel (.xlsx)")
        self.assertEqual(len(xlsx_res["transactions"]), 1)
        self.assertEqual(xlsx_res["transactions"][0]["amount_cents"], 4890)
        self.assertEqual(xlsx_res["transactions"][0]["bank_name"], "Itaú")
        self.assertEqual(xlsx_res["transactions"][0]["category"], "Comida/Delivery")

        # Testa persistência + deduplicação no SQLite temporário
        with tempfile.TemporaryDirectory() as tmp:
            db = FinanceDatabase(Path(tmp) / "test.db")
            s1 = db.import_transactions(res["transactions"] + xlsx_res["transactions"])
            self.assertEqual(s1["added_count"], 3)
            self.assertEqual(s1["duplicate_count"], 0)

            s2 = db.import_transactions(res["transactions"] + xlsx_res["transactions"])
            self.assertEqual(s2["added_count"], 0)
            self.assertEqual(s2["duplicate_count"], 3)

    def test_multisheet_xlsx_prefers_lancamentos_sheet(self) -> None:
        wb = openpyxl.Workbook()
        ws_readme = wb.active
        ws_readme.title = "Leia-me"
        ws_readme["A1"] = "Instruções da planilha"

        ws_cfg = wb.create_sheet("Config")
        ws_cfg["A3"] = "Dia Fechamento"
        ws_cfg["B3"] = 4

        ws_tx = wb.create_sheet("Lançamentos")
        ws_tx.append([
            "Data Compra", "Descrição", "Categoria", "Meio", "Valor",
            "Cartão", "Parcelas", "Nº Parcela", "Mês Competência", "Mês Fatura",
        ])
        ws_tx.append([date(2026, 12, 10), "Padaria Nuvem", "Comida/Delivery", "Pix", 35.5, "", 1, 1, "dez/2026", ""])
        ws_tx.append([date(2026, 12, 1), "Salário", "Receita", "Pix", 5000.0, "", 1, 1, "dez/2026", ""])

        buf = io.BytesIO()
        wb.save(buf)

        res = import_spreadsheet_bytes(buf.getvalue())
        self.assertIsNone(res["error_message"])
        self.assertEqual(len(res["transactions"]), 2)
        self.assertEqual(res["transactions"][0]["merchant"], "Padaria Nuvem")
        self.assertEqual(res["transactions"][0]["payment_method"], "Pix")
        self.assertEqual(res["transactions"][0]["amount_cents"], 3550)
        self.assertEqual(res["transactions"][1]["category"], "Receita")
        self.assertEqual(res["transactions"][1]["amount_cents"], 500000)

    def test_invoice_payment_excluded_only_when_month_has_detailed_credit(self) -> None:
        txs = [
            # Nov/26: sem compras detalhadas no crédito -> mantém pagamento da fatura (904,93)
            {"tx_date": "2026-11-11", "amount_cents": 90493, "category": "Fatura Crédito", "payment_method": "Débito", "status": "CONFIRMED"},
            {"tx_date": "2026-11-15", "amount_cents": 10000, "category": "Mercado", "payment_method": "Pix", "status": "CONFIRMED"},
            # Dez/26: com compras detalhadas no crédito (741,54) -> exclui pagamento da fatura anterior (643,44)
            {"tx_date": "2026-12-11", "amount_cents": 64344, "category": "Fatura Crédito", "payment_method": "Débito", "status": "CONFIRMED"},
            {"tx_date": "2026-12-12", "amount_cents": 74154, "category": "Carro", "payment_method": "Crédito", "status": "CONFIRMED"},
            {"tx_date": "2026-12-14", "amount_cents": 20000, "category": "Mercado", "payment_method": "Pix", "status": "CONFIRMED"},
        ]
        bars = build_monthly_stacked_bars(txs, is_projection=False, anchor_date=date(2026, 12, 22), closing_day=4)
        by_ym = {b["ym"]: b["total_cents"] for b in bars}
        self.assertEqual(by_ym["2026-11"], 90493 + 10000)
        self.assertEqual(by_ym["2026-12"], 74154 + 20000)


if __name__ == "__main__":
    unittest.main()
