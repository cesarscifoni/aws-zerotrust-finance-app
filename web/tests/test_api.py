from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

import openpyxl

from app import create_app
from core.auth import hash_password
from core.excel_storage import create_empty_template_workbook


class FlaskApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self.app = create_app(
            self.tmp_dir / "api_test.db",
            default_storage_mode="sqlite",
        )
        self.client = self.app.test_client()
        self.csrf = self.app.config["CSRF_TOKEN"]

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_index_and_security_headers(self) -> None:
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(self.csrf.encode(), resp.data)
        self.assertEqual(resp.headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(resp.headers.get("X-Frame-Options"), "DENY")
        self.assertIn("default-src 'self'", resp.headers.get("Content-Security-Policy", ""))

    def test_csrf_blocks_mutations_without_token(self) -> None:
        resp = self.client.post("/api/transactions", json={"merchant": "Teste", "amount": "10,00"})
        self.assertEqual(resp.status_code, 403)
        resp_sd = self.client.post("/api/shutdown")
        self.assertEqual(resp_sd.status_code, 403)

    def test_health_and_protected_shutdown(self) -> None:
        r_health = self.client.get("/api/health")
        self.assertEqual(r_health.status_code, 200)
        self.assertEqual(r_health.get_json()["app"], "controle-financeiro")
        r_sd = self.client.post("/api/shutdown", headers={"X-CSRF-Token": self.csrf})
        self.assertEqual(r_sd.status_code, 200)
        self.assertTrue(r_sd.get_json()["ok"])

    def test_full_flow_sqlite_create_installments_memory_import_and_export(self) -> None:
        headers = {"X-CSRF-Token": self.csrf}

        resp = self.client.post(
            "/api/transactions",
            headers=headers,
            json={
                "merchant": "Padaria Central",
                "amount": "300,00",
                "tx_date": "2026-09-10",
                "bank_name": "Nubank",
                "category": "Comida/Delivery",
                "payment_method": "Crédito",
                "total_installments": 3,
            },
        )
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.get_json()["created_count"], 3)

        mem = self.client.post("/api/memory/suggest", headers=headers, json={"merchant": "padaria central"})
        self.assertEqual(mem.status_code, 200)
        self.assertEqual(mem.get_json()["match"]["category"], "Comida/Delivery")

        tsv_data = (
            "Data Compra\tDescrição\tCategoria\tMeio\tValor\tCartão\tParcelas\tNº Parcela\tMês Competência\tMês Fatura\n"
            "20/09/2026\tSupermercado Extra\tMercado\tPix\t210,50\t\t1\t1\t09/2026\t09/2026\n"
        ).encode("utf-8")
        imp = self.client.post(
            "/api/import",
            headers=headers,
            data={"file": (io.BytesIO(tsv_data), "gastos.tsv")},
            content_type="multipart/form-data",
        )
        self.assertEqual(imp.status_code, 200)
        self.assertEqual(imp.get_json()["added_count"], 1)

        st = self.client.get("/api/state")
        self.assertEqual(st.status_code, 200)
        self.assertEqual(st.headers.get("Cache-Control"), "no-store")
        data = st.get_json()
        self.assertEqual(len(data["transactions"]), 4)
        self.assertIn("latest_month", data)
        self.assertIn("available_months", data)
        self.assertIn("cards", data)

        exp = self.client.get("/api/export/csv")
        self.assertEqual(exp.status_code, 200)
        self.assertIn("Padaria Central", exp.data.decode("utf-8"))

    def test_full_flow_excel_backend_aba_lancamentos(self) -> None:
        xlsx_path = self.tmp_dir / "Planilha Financeira - Nova.xlsx"
        create_empty_template_workbook(xlsx_path, "Lançamentos")

        excel_app = create_app(
            self.tmp_dir / "excel_cfg.db",
            default_storage_mode="excel",
            default_excel_path=str(xlsx_path),
            default_sheet_name="Lançamentos",
            backup_dir=self.tmp_dir / "backups",
        )
        client = excel_app.test_client()
        headers = {"X-CSRF-Token": excel_app.config["CSRF_TOKEN"]}

        # Cria lançamento parcelado 2x direto na planilha
        r_create = client.post(
            "/api/transactions",
            headers=headers,
            json={
                "merchant": "Mercado Livre",
                "amount": "200,00",
                "tx_date": "2026-09-15",
                "bank_name": "Nubank",
                "category": "Eletrônicos",
                "payment_method": "Crédito",
                "total_installments": 2,
            },
        )
        self.assertEqual(r_create.status_code, 201)

        # Cria uma Receita (saldo positivo) direto na aba Lançamentos
        r_income = client.post(
            "/api/transactions",
            headers=headers,
            json={
                "merchant": "Salário Empresa",
                "amount": "5000,00",
                "tx_date": "2026-09-05",
                "bank_name": "Itaú",
                "category": "Receita",
                "payment_method": "Pix",
            },
        )
        self.assertEqual(r_income.status_code, 201)

        # Estado deve ler diretamente da planilha, separando Receita de Gastos e Fatura
        st = client.get("/api/state").get_json()
        self.assertTrue(st["storage_status"]["connected"])
        self.assertEqual(st["storage_status"]["mode"], "excel")
        self.assertEqual(len(st["transactions"]), 3)
        income_txs = [t for t in st["transactions"] if t["category"] == "Receita"]
        self.assertEqual(len(income_txs), 1)
        self.assertEqual(income_txs[0]["amount_cents"], 500000)

        # Segurança: limpar banco é bloqueado no modo Excel
        r_clear = client.post("/api/demo/clear", headers=headers)
        self.assertEqual(r_clear.status_code, 400)

        # Exclui série parcelada inteira da planilha (mantendo a Receita)
        expense_tx = next(t for t in st["transactions"] if t["category"] != "Receita")
        group_id = expense_tx["installment_group_id"]
        r_del = client.delete(f"/api/installment-groups/{group_id}", headers=headers)
        self.assertEqual(r_del.status_code, 200)
        self.assertEqual(r_del.get_json()["deleted_count"], 2)

        st_after = client.get("/api/state").get_json()
        self.assertEqual(len(st_after["transactions"]), 1)
        self.assertEqual(st_after["transactions"][0]["category"], "Receita")

    def test_cloud_mode_login_rate_limit_export_xlsx_and_restrictions(self) -> None:
        pw_hash = hash_password("SenhaForte#2026!")
        cloud_app = create_app(
            self.tmp_dir / "cloud.db",
            cloud_mode=True,
            auth_user="demo_user",
            auth_password_hash=pw_hash,
            secret_key="test-cloud-secret-key-0123456789",
        )
        client = cloud_app.test_client()
        csrf = cloud_app.config["CSRF_TOKEN"]
        https_base = "https://financeiro.tailnet.ts.net"

        # Saúde permanece pública no loopback para Docker HEALTHCHECK; app e API exigem login
        r_health = client.get("/api/health", base_url=https_base)
        self.assertEqual(r_health.status_code, 200)
        self.assertTrue(r_health.get_json()["ok"])
        self.assertNotIn("pid", r_health.get_json())

        r_root = client.get("/", base_url=https_base)
        self.assertEqual(r_root.status_code, 302)
        self.assertIn("/login", r_root.headers["Location"])

        r_api_unauth = client.get("/api/state", base_url=https_base)
        self.assertEqual(r_api_unauth.status_code, 401)

        r_login_page = client.get("/login", base_url=https_base)
        self.assertEqual(r_login_page.status_code, 200)
        self.assertIn("max-age=31536000", r_login_page.headers.get("Strict-Transport-Security", ""))

        # Testa bloqueio por tentativas inválidas (rate limit -> 429)
        bad_ip = {"REMOTE_ADDR": "100.64.0.50"}
        for _ in range(6):
            r_bad = client.post(
                "/login",
                base_url=https_base,
                environ_base=bad_ip,
                data={"csrf_token": csrf, "username": "demo_user", "password": "errada"},
            )
            self.assertEqual(r_bad.status_code, 401)
        r_blocked = client.post(
            "/login",
            base_url=https_base,
            environ_base=bad_ip,
            data={"csrf_token": csrf, "username": "demo_user", "password": "SenhaForte#2026!"},
        )
        self.assertEqual(r_blocked.status_code, 429)

        # Login válido de outro IP da tailnet
        ok_ip = {"REMOTE_ADDR": "100.64.0.10"}
        r_ok = client.post(
            "/login",
            base_url=https_base,
            environ_base=ok_ip,
            data={"csrf_token": csrf, "username": "demo_user", "password": "SenhaForte#2026!"},
        )
        self.assertEqual(r_ok.status_code, 302)

        r_home = client.get("/", base_url=https_base, environ_base=ok_ip)
        self.assertEqual(r_home.status_code, 200)
        html = r_home.data.decode("utf-8")
        self.assertIn("Exportar Excel (.xlsx)", html)
        self.assertIn("Sair da Sessão", html)
        self.assertNotIn('id="btnShutdownApp"', html)

        # Cria lançamento e valida exportação .xlsx real com abas Lançamentos, Config e Listas
        headers = {"X-CSRF-Token": csrf}
        r_tx = client.post(
            "/api/transactions",
            base_url=https_base,
            environ_base=ok_ip,
            headers=headers,
            json={
                "merchant": "Supermercado Nuvem",
                "amount": "145,90",
                "tx_date": "2026-12-10",
                "bank_name": "Nubank",
                "category": "Mercado",
                "payment_method": "Crédito",
                "total_installments": 1,
            },
        )
        self.assertEqual(r_tx.status_code, 201)

        r_xlsx = client.get("/api/export/xlsx", base_url=https_base, environ_base=ok_ip)
        self.assertEqual(r_xlsx.status_code, 200)
        wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.data), data_only=False)
        self.assertEqual(wb.sheetnames, ["Lançamentos", "Config", "Listas"])
        ws = wb["Lançamentos"]
        self.assertEqual(ws["B2"].value, "Supermercado Nuvem")
        self.assertAlmostEqual(float(ws["E2"].value), 145.90, places=2)
        self.assertTrue(str(ws["I2"].value).startswith("="))
        self.assertTrue(str(ws["J2"].value).startswith("="))

        # Restrições de segurança no modo nuvem: sem shutdown remoto e sem trocar para caminho Windows
        r_sd = client.post("/api/shutdown", base_url=https_base, environ_base=ok_ip, headers=headers)
        self.assertEqual(r_sd.status_code, 403)
        r_st = client.put(
            "/api/storage-settings",
            base_url=https_base,
            environ_base=ok_ip,
            headers=headers,
            json={"storage_mode": "excel", "excel_path": "C:/fake.xlsx"},
        )
        self.assertEqual(r_st.status_code, 400)

        # Logout limpa a sessão
        r_out = client.post(
            "/logout",
            base_url=https_base,
            environ_base=ok_ip,
            data={"csrf_token": csrf},
        )
        self.assertEqual(r_out.status_code, 302)
        r_after = client.get("/api/state", base_url=https_base, environ_base=ok_ip)
        self.assertEqual(r_after.status_code, 401)

    def test_category_budgets_crud_and_state(self) -> None:
        headers = {"X-CSRF-Token": self.csrf}
        r1 = self.client.put(
            "/api/category-budgets",
            headers=headers,
            json={"budgets": {"Mercado": "1200,00", "Comida/Delivery": "800,50"}},
        )
        self.assertEqual(r1.status_code, 200)
        self.assertEqual(r1.get_json()["category_budgets"]["Mercado"], 120000)
        self.assertEqual(r1.get_json()["category_budgets"]["Comida/Delivery"], 80050)

        st = self.client.get("/api/state").get_json()
        self.assertEqual(st["category_budgets"]["Mercado"], 120000)

        # Remover meta passando 0
        r2 = self.client.put(
            "/api/category-budgets",
            headers=headers,
            json={"category": "Mercado", "limit": "0"},
        )
        self.assertEqual(r2.status_code, 200)
        self.assertNotIn("Mercado", r2.get_json()["category_budgets"])
        self.assertIn("Comida/Delivery", r2.get_json()["category_budgets"])

    def test_deleting_sole_transaction_prunes_orphaned_merchant_rule(self) -> None:
        headers = {"X-CSRF-Token": self.csrf}
        r1 = self.client.post(
            "/api/transactions",
            headers=headers,
            json={
                "merchant": "Loja Temporaria Unica",
                "amount": "45,50",
                "tx_date": "2026-12-20",
                "category": "Outros",
                "payment_method": "Pix",
            },
        )
        self.assertEqual(r1.status_code, 201)
        tx_id = r1.get_json()["transactions"][0]["id"]

        st_before = self.client.get("/api/state").get_json()
        self.assertTrue(any(r["normalized_key"] == "loja temporaria unica" for r in st_before["merchant_rules"]))

        r_del = self.client.delete(f"/api/transactions/{tx_id}", headers=headers)
        self.assertEqual(r_del.status_code, 200)

        st_after = self.client.get("/api/state").get_json()
        self.assertFalse(any(r["normalized_key"] == "loja temporaria unica" for r in st_after["merchant_rules"]))


if __name__ == "__main__":
    unittest.main()
