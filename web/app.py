from __future__ import annotations

import csv
import hmac
import io
import os
import secrets
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import openpyxl
from flask import Flask, Response, jsonify, redirect, render_template, request, session, url_for
from openpyxl.utils import get_column_letter
from werkzeug.middleware.proxy_fix import ProxyFix

from core.auth import AuthConfig, LoginRateLimiter, verify_credentials
from core.billing import (
    DEFAULT_CARDS,
    PAYMENT_METHODS,
    build_category_catalog,
    build_last_7_days_bars,
    build_monthly_stacked_bars,
    canonical_category,
    canonical_payment_method,
    compute_invoice_overview,
    expand_missing_future_installments,
    list_available_months,
    resolve_anchor_date,
)
from core.database import FinanceDatabase
from core.excel_storage import (
    DEFAULT_EXCEL_PATH,
    DEFAULT_SHEET_NAME,
    ExcelStorage,
    ExcelStorageError,
    create_empty_template_workbook,
)
from core.importer import import_spreadsheet_bytes, parse_amount_cents
from core.intelligence import (
    detect_recurring_candidates,
    evaluate_confirmed_recurrings,
    find_merchant_rule_match,
)


def resolve_runtime_dirs() -> tuple[Path, Path]:
    env_data_dir = os.environ.get("FINANCE_DATA_DIR", "").strip()
    if env_data_dir:
        resource_dir = Path(__file__).resolve().parent
        data_dir = Path(env_data_dir)
        data_dir.mkdir(parents=True, exist_ok=True)
        return resource_dir, data_dir

    if getattr(sys, "frozen", False):
        resource_dir = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
        portable_data = Path(sys.executable).resolve().parent / "dados_financeiro"
        try:
            portable_data.mkdir(parents=True, exist_ok=True)
            test_file = portable_data / ".write_test"
            test_file.write_text("ok", encoding="utf-8")
            test_file.unlink(missing_ok=True)
            data_dir = portable_data
        except OSError:
            local_app_data = Path(os.environ.get("LOCALAPPDATA", str(Path.home())))
            data_dir = local_app_data / "ControleFinanceiro"
            data_dir.mkdir(parents=True, exist_ok=True)
        return resource_dir, data_dir

    resource_dir = Path(__file__).resolve().parent
    data_dir = resource_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    return resource_dir, data_dir


RESOURCE_DIR, DEFAULT_DATA_DIR = resolve_runtime_dirs()
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "financeiro.db"


def create_app(
    db_path: str | Path | None = None,
    *,
    default_storage_mode: str | None = None,
    default_excel_path: str = DEFAULT_EXCEL_PATH,
    default_sheet_name: str = DEFAULT_SHEET_NAME,
    backup_dir: str | Path | None = None,
    cloud_mode: bool | None = None,
    auth_user: str | None = None,
    auth_password_hash: str | None = None,
    secret_key: str | None = None,
) -> Flask:
    app = Flask(
        __name__,
        template_folder=str(RESOURCE_DIR / "templates"),
        static_folder=str(RESOURCE_DIR / "static"),
    )
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)  # type: ignore[assignment]

    is_cloud = (
        cloud_mode
        if cloud_mode is not None
        else os.environ.get("FINANCE_CLOUD_MODE", "").strip().lower() in ("1", "true", "yes")
    )
    eff_default_mode = default_storage_mode or (
        "sqlite" if (is_cloud or not default_excel_path) else "excel"
    )

    eff_auth_user = (auth_user if auth_user is not None else os.environ.get("APP_AUTH_USER", "")).strip()
    eff_auth_hash = (
        auth_password_hash if auth_password_hash is not None else os.environ.get("APP_AUTH_PASSWORD_HASH", "")
    ).strip()
    auth_cfg = AuthConfig(
        enabled=bool(eff_auth_user and eff_auth_hash),
        username=eff_auth_user,
        password_hash=eff_auth_hash,
    )
    rate_limiter = LoginRateLimiter()

    app.secret_key = (
        secret_key
        or os.environ.get("APP_SECRET_KEY", "").strip()
        or secrets.token_hex(32)
    )
    app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024  # 10 MB limite de upload
    app.config["JSON_SORT_KEYS"] = False
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["SESSION_COOKIE_SECURE"] = is_cloud
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(days=7)
    app.config["CLOUD_MODE"] = is_cloud
    app.config["AUTH_ENABLED"] = auth_cfg.enabled

    csrf_token = secrets.token_hex(32)
    asset_version = secrets.token_hex(6)
    app.config["CSRF_TOKEN"] = csrf_token

    effective_db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
    effective_backup_dir = Path(backup_dir) if backup_dir else (effective_db_path.parent / "backups")

    db = FinanceDatabase(effective_db_path)
    app.extensions["finance_db"] = db

    def get_settings() -> dict[str, str]:
        cfg = db.get_storage_settings(
            default_mode=eff_default_mode,
            default_excel_path=default_excel_path,
            default_sheet_name=default_sheet_name,
        )
        if is_cloud:
            cfg["storage_mode"] = "sqlite"
        return cfg

    def get_excel_storage(settings: dict[str, str] | None = None) -> ExcelStorage:
        cfg = settings or get_settings()
        return ExcelStorage(
            excel_path=cfg["excel_path"],
            sheet_name=cfg["excel_sheet_name"],
            backup_dir=effective_backup_dir,
        )

    def load_active_context() -> dict[str, Any]:
        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            storage = get_excel_storage(cfg)
            try:
                snap = storage.read_full_snapshot()
                txs = snap["transactions"]
                db.sync_memory_from_external_transactions(txs)
                # Mantém billing_config local sincronizado com Config!B3/B4 da planilha
                excel_cfg = snap["config"]
                db.update_billing_config(excel_cfg["closing_day"], excel_cfg["due_day"])

                categories = build_category_catalog(snap["categories_list"])
                payment_methods = [
                    {"id": p, "label": p, "short": p}
                    for p in snap["payment_methods_list"]
                ] or PAYMENT_METHODS
                cards = snap["cards_list"] or DEFAULT_CARDS

                return {
                    "transactions": txs,
                    "billing_config": excel_cfg,
                    "categories": categories,
                    "payment_methods": payment_methods,
                    "cards": cards,
                    "sheet_recurrings": snap["sheet_recurrings"],
                    "storage_status": {
                        "mode": "excel",
                        "connected": True,
                        "path": cfg["excel_path"],
                        "sheet_name": cfg["excel_sheet_name"],
                        "backup_dir": str(effective_backup_dir),
                        "error": None,
                    },
                }
            except ExcelStorageError as exc:
                return {
                    "transactions": [],
                    "billing_config": db.get_billing_config(),
                    "categories": build_category_catalog(),
                    "payment_methods": PAYMENT_METHODS,
                    "cards": DEFAULT_CARDS,
                    "sheet_recurrings": [],
                    "storage_status": {
                        "mode": "excel",
                        "connected": False,
                        "path": cfg["excel_path"],
                        "sheet_name": cfg["excel_sheet_name"],
                        "backup_dir": str(effective_backup_dir),
                        "error": str(exc),
                    },
                }

        return {
            "transactions": db.list_transactions(),
            "billing_config": db.get_billing_config(),
            "categories": build_category_catalog(),
            "payment_methods": PAYMENT_METHODS,
            "cards": DEFAULT_CARDS,
            "sheet_recurrings": [],
            "storage_status": {
                "mode": "sqlite",
                "connected": True,
                "path": str(db.db_path),
                "sheet_name": cfg["excel_sheet_name"],
                "backup_dir": str(effective_backup_dir),
                "error": None,
            },
        }

    @app.before_request
    def enforce_auth_and_csrf() -> Any:
        path = request.path or "/"
        is_public_asset = path == "/api/health" or path == "/login" or path.startswith("/static/css/") or path.startswith("/static/img/")

        if auth_cfg.enabled and not is_public_asset:
            if not session.get("authenticated"):
                if path.startswith("/api/"):
                    return jsonify({"error": "Sessão expirada. Faça login novamente."}), 401
                return redirect(url_for("login_page"))

        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            provided = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf_token", "")
            if not provided or not hmac.compare_digest(provided, csrf_token):
                return jsonify({"error": "Token CSRF inválido ou ausente."}), 403
        return None

    @app.after_request
    def apply_security_headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "connect-src 'self'; "
            "frame-ancestors 'none';"
        )
        if is_cloud:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.route("/login", methods=["GET", "POST"])
    def login_page() -> Any:
        if not auth_cfg.enabled:
            return redirect(url_for("index"))

        client_ip = (request.remote_addr or "unknown").strip()
        if request.method == "POST":
            if rate_limiter.is_blocked(client_ip):
                return (
                    render_template(
                        "login.html",
                        csrf_token=csrf_token,
                        asset_version=asset_version,
                        error="Muitas tentativas inválidas. Aguarde 5 minutos e tente novamente.",
                    ),
                    429,
                )
            user_val = request.form.get("username", "")
            pass_val = request.form.get("password", "")
            if verify_credentials(auth_cfg, user_val, pass_val):
                rate_limiter.clear(client_ip)
                session.clear()
                session["authenticated"] = True
                session["user"] = auth_cfg.username
                session.permanent = True
                return redirect(url_for("index"))

            rate_limiter.record_failure(client_ip)
            return (
                render_template(
                    "login.html",
                    csrf_token=csrf_token,
                    asset_version=asset_version,
                    error="Usuário ou senha inválidos.",
                ),
                401,
            )

        if session.get("authenticated"):
            return redirect(url_for("index"))
        return render_template("login.html", csrf_token=csrf_token, asset_version=asset_version, error=None)

    @app.post("/logout")
    def logout_action() -> Any:
        session.clear()
        return redirect(url_for("login_page") if auth_cfg.enabled else url_for("index"))

    @app.get("/")
    def index() -> str:
        return render_template(
            "index.html",
            csrf_token=csrf_token,
            asset_version=asset_version,
            cloud_mode=is_cloud,
            auth_enabled=auth_cfg.enabled,
        )

    @app.get("/api/health")
    def api_health() -> Response:
        payload: dict[str, Any] = {"ok": True, "app": "controle-financeiro"}
        if not is_cloud:
            payload["pid"] = os.getpid()
        return jsonify(payload)

    @app.post("/api/shutdown")
    def api_shutdown() -> tuple[Response, int]:
        if is_cloud:
            return jsonify({"error": "Encerramento remoto desativado no modo nuvem."}), 403
        if app.config.get("ENABLE_SHUTDOWN", False):
            def _stop_soon() -> None:
                time.sleep(0.25)
                os._exit(0)
            threading.Thread(target=_stop_soon, daemon=True).start()
        return jsonify({"ok": True, "message": "Servidor encerrado com sucesso."}), 200

    @app.get("/api/state")
    def api_state() -> Response:
        ctx = load_active_context()
        transactions = ctx["transactions"]
        billing_cfg = ctx["billing_config"]
        storage_settings = get_settings()
        rules_list = db.list_merchant_rules()
        db_recurrings = db.list_recurring_expenses()
        dismissed_keys = db.list_dismissed_recurrings()

        # Mescla recorrentes da aba "Recorrentes" da planilha com os confirmados no app
        merged_recurrings_by_key: dict[str, dict[str, Any]] = {}
        for item in ctx["sheet_recurrings"]:
            merged_recurrings_by_key[item["normalized_merchant_key"]] = item
        for item in db_recurrings:
            merged_recurrings_by_key[item["normalized_merchant_key"]] = {**item, "source": "app"}
        merged_recurrings = list(merged_recurrings_by_key.values())

        confirmed_txs = [tx for tx in transactions if tx.get("status") == "CONFIRMED"]
        today = date.today()
        anchor_date = resolve_anchor_date(confirmed_txs, today=today)
        available_months = list_available_months(confirmed_txs)
        latest_ym = (
            f"{anchor_date.year:04d}-{anchor_date.month:02d}"
            if confirmed_txs
            else f"{today.year:04d}-{today.month:02d}"
        )

        projected_installments = expand_missing_future_installments(
            confirmed_txs,
            closing_day=billing_cfg["closing_day"],
            today=anchor_date,
        )
        invoice = compute_invoice_overview(
            confirmed_txs,
            closing_day=billing_cfg["closing_day"],
            due_day=billing_cfg["due_day"],
            months_ahead=4,
            today=anchor_date,
        )
        bars_7d = build_last_7_days_bars(confirmed_txs, anchor_date=anchor_date)
        bars_history = build_monthly_stacked_bars(
            confirmed_txs, is_projection=False, anchor_date=anchor_date, closing_day=billing_cfg["closing_day"]
        )
        bars_projection = build_monthly_stacked_bars(
            confirmed_txs, is_projection=True, anchor_date=anchor_date, closing_day=billing_cfg["closing_day"]
        )

        detected_recurrings = detect_recurring_candidates(
            confirmed_txs,
            confirmed_recurrings=merged_recurrings,
            dismissed_keys=dismissed_keys,
            today=anchor_date,
        )
        evaluated_recurrings = evaluate_confirmed_recurrings(
            confirmed_recurrings=merged_recurrings,
            transactions=confirmed_txs,
            today=anchor_date,
        )
        # Preserva flag source ("sheet" vs "app") e obs
        src_map = {r["normalized_merchant_key"]: r for r in merged_recurrings}
        for ev in evaluated_recurrings:
            orig = src_map.get(ev["normalized_merchant_key"], {})
            ev["source"] = orig.get("source", "app")
            ev["obs"] = orig.get("obs", "")

        return jsonify(
            {
                "today": today.isoformat(),
                "anchor_date": anchor_date.isoformat(),
                "latest_month": latest_ym,
                "available_months": available_months,
                "db_path": str(db.db_path),
                "cloud_mode": is_cloud,
                "s3_backup_bucket": os.environ.get("S3_BACKUP_BUCKET", "").strip(),
                "storage_settings": storage_settings,
                "storage_status": ctx["storage_status"],
                "categories": ctx["categories"],
                "payment_methods": ctx["payment_methods"],
                "cards": ctx["cards"],
                "billing_config": billing_cfg,
                "invoice": invoice,
                "bars_7d": bars_7d,
                "bars_history_6m": bars_history,
                "bars_projection_6m": bars_projection,
                "transactions": transactions,
                "projected_installments": projected_installments,
                "merchant_rules": rules_list,
                "confirmed_recurrings": evaluated_recurrings,
                "detected_recurrings": detected_recurrings,
                "category_budgets": db.list_category_budgets(),
            }
        )

    @app.put("/api/storage-settings")
    def api_update_storage_settings() -> tuple[Response, int]:
        if is_cloud:
            return jsonify(
                {"error": "No modo nuvem AWS, os dados ficam no banco SQLite criptografado com importação/exportação .xlsx."}
            ), 400
        payload = request.get_json(silent=True) or {}
        mode = str(payload.get("storage_mode", "excel")).strip().lower()
        excel_path = str(payload.get("excel_path", DEFAULT_EXCEL_PATH)).strip().strip('"')
        sheet_name = str(payload.get("excel_sheet_name", DEFAULT_SHEET_NAME)).strip() or DEFAULT_SHEET_NAME

        updated = db.update_storage_settings(
            storage_mode=mode,
            excel_path=excel_path,
            excel_sheet_name=sheet_name,
        )
        status = (
            get_excel_storage(updated).check_status()
            if updated["storage_mode"] == "excel"
            else {"connected": True, "path": str(db.db_path), "sheet_name": sheet_name, "error": None}
        )
        return jsonify({"settings": updated, "status": status}), 200

    @app.post("/api/storage/create-template")
    def api_create_excel_template() -> tuple[Response, int]:
        cfg = get_settings()
        target = Path(cfg["excel_path"])
        if target.exists():
            return jsonify({"error": "O arquivo já existe neste caminho."}), 409
        try:
            create_empty_template_workbook(target, cfg["excel_sheet_name"])
            return jsonify({"ok": True, "path": str(target)}), 201
        except Exception as exc:
            return jsonify({"error": f"Não foi possível criar a planilha: {exc}"}), 400

    @app.post("/api/transactions")
    def api_create_transaction() -> tuple[Response, int]:
        payload = request.get_json(silent=True) or {}
        merchant = str(payload.get("merchant", "")).strip()
        if not merchant:
            return jsonify({"error": "Informe a descrição / estabelecimento."}), 400

        raw_amount = payload.get("amount_cents")
        if isinstance(raw_amount, int) and raw_amount > 0:
            amount_cents = raw_amount
        else:
            amount_cents = parse_amount_cents(str(payload.get("amount", "")))
        if not amount_cents or amount_cents <= 0:
            return jsonify({"error": "Informe um valor maior que zero."}), 400

        tx_date = str(payload.get("tx_date", "")).strip() or date.today().isoformat()
        try:
            parsed_d = datetime.strptime(tx_date[:10], "%Y-%m-%d").date()
        except ValueError:
            return jsonify({"error": "Data inválida. Use o formato YYYY-MM-DD."}), 400

        category = canonical_category(str(payload.get("category", "Outros")))
        payment_method = canonical_payment_method(str(payload.get("payment_method", "Crédito")))
        bank_name = str(payload.get("bank_name", "")).strip()
        total_inst = int(payload.get("total_installments", 1) or 1)
        is_per_inst = bool(payload.get("amount_is_per_installment", False))
        mark_rec = bool(payload.get("mark_as_recurring", False))

        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            billing_cfg = db.get_billing_config()
            try:
                created = get_excel_storage(cfg).create_transaction(
                    amount_cents=amount_cents,
                    merchant=merchant,
                    bank_name=bank_name,
                    category=category,
                    payment_method=payment_method,
                    tx_date=tx_date[:10],
                    closing_day=billing_cfg["closing_day"],
                    due_day=billing_cfg["due_day"],
                    total_installments=total_inst,
                    amount_is_per_installment=is_per_inst,
                )
            except ExcelStorageError as exc:
                return jsonify({"error": str(exc)}), 409

            db.learn_merchant_rule(merchant, category, payment_method)
            if mark_rec and len(created) == 1:
                db.confirm_recurring(
                    merchant_name=merchant,
                    category=category,
                    payment_method=payment_method,
                    expected_amount_cents=amount_cents,
                    typical_day=max(1, min(28, parsed_d.day)),
                )
            return jsonify({"created_count": len(created), "transactions": created}), 201

        created = db.create_transaction(
            amount_cents=amount_cents,
            merchant=merchant,
            bank_name=bank_name or "Conta",
            category=category,
            payment_method=payment_method,
            tx_date=tx_date[:10],
            total_installments=total_inst,
            amount_is_per_installment=is_per_inst,
            mark_as_recurring=mark_rec,
        )
        return jsonify({"created_count": len(created), "transactions": created}), 201

    @app.put("/api/transactions/<tx_id>")
    def api_update_transaction(tx_id: str) -> tuple[Response, int]:
        payload = request.get_json(silent=True) or {}
        amount_cents = None
        if "amount_cents" in payload and isinstance(payload["amount_cents"], int):
            amount_cents = payload["amount_cents"]
        elif "amount" in payload and str(payload["amount"]).strip():
            amount_cents = parse_amount_cents(str(payload["amount"]))

        category = canonical_category(str(payload.get("category", "Outros")))
        payment_method = canonical_payment_method(str(payload.get("payment_method", "Crédito")))
        merchant = payload.get("merchant")
        bank_name = payload.get("bank_name")
        tx_date = payload.get("tx_date")
        mark_rec = bool(payload.get("mark_as_recurring", False))

        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            billing_cfg = db.get_billing_config()
            try:
                ok = get_excel_storage(cfg).update_transaction(
                    tx_id,
                    category=category,
                    payment_method=payment_method,
                    merchant=merchant,
                    bank_name=bank_name,
                    amount_cents=amount_cents,
                    tx_date=tx_date,
                    closing_day=billing_cfg["closing_day"],
                    due_day=billing_cfg["due_day"],
                )
            except ExcelStorageError as exc:
                return jsonify({"error": str(exc)}), 409
            if not ok:
                return jsonify({"error": "Lançamento não encontrado na planilha."}), 404
            if merchant:
                db.learn_merchant_rule(str(merchant), category, payment_method)
                if mark_rec and amount_cents:
                    day_m = datetime.strptime((tx_date or date.today().isoformat())[:10], "%Y-%m-%d").date().day
                    db.confirm_recurring(
                        merchant_name=str(merchant),
                        category=category,
                        payment_method=payment_method,
                        expected_amount_cents=amount_cents,
                        typical_day=max(1, min(28, day_m)),
                    )
            return jsonify({"ok": True}), 200

        ok = db.update_transaction(
            tx_id,
            category=category,
            payment_method=payment_method,
            merchant=merchant,
            bank_name=bank_name,
            amount_cents=amount_cents,
            tx_date=tx_date,
            mark_as_recurring=mark_rec,
        )
        if not ok:
            return jsonify({"error": "Lançamento não encontrado."}), 404
        return jsonify({"ok": True}), 200

    @app.delete("/api/transactions/<tx_id>")
    def api_delete_transaction(tx_id: str) -> tuple[Response, int]:
        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            storage = get_excel_storage(cfg)
            try:
                before_txs = storage.list_transactions()
                target_tx = next((t for t in before_txs if t["id"] == tx_id), None)
                if not target_tx:
                    return jsonify({"error": "Lançamento não encontrado na planilha."}), 404
                ok = storage.delete_transaction(tx_id)
            except ExcelStorageError as exc:
                return jsonify({"error": str(exc)}), 409
            if not ok:
                return jsonify({"error": "Lançamento não encontrado na planilha."}), 404
            remaining = [t for t in before_txs if t["id"] != tx_id]
            db.prune_orphaned_merchant_rules([target_tx["merchant"]], remaining_transactions=remaining)
            return jsonify({"ok": True}), 200

        ok = db.delete_transaction(tx_id)
        if not ok:
            return jsonify({"error": "Lançamento não encontrado."}), 404
        return jsonify({"ok": True}), 200

    @app.delete("/api/installment-groups/<group_id>")
    def api_delete_group(group_id: str) -> tuple[Response, int]:
        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            storage = get_excel_storage(cfg)
            try:
                before_txs = storage.list_transactions()
                group_merchants = [
                    t["merchant"] for t in before_txs if t.get("installment_group_id") == group_id
                ]
                deleted = storage.delete_installment_group(group_id)
            except ExcelStorageError as exc:
                return jsonify({"error": str(exc)}), 409
            if deleted > 0 and group_merchants:
                remaining = [t for t in before_txs if t.get("installment_group_id") != group_id]
                db.prune_orphaned_merchant_rules(group_merchants, remaining_transactions=remaining)
            return jsonify({"deleted_count": deleted}), 200

        deleted = db.delete_installment_group(group_id)
        return jsonify({"deleted_count": deleted}), 200

    @app.post("/api/memory/suggest")
    def api_suggest_memory() -> Response:
        payload = request.get_json(silent=True) or {}
        merchant = str(payload.get("merchant", ""))
        rules = {r["normalized_key"]: r for r in db.list_merchant_rules()}
        match = find_merchant_rule_match(merchant, rules)
        return jsonify({"match": match})

    @app.delete("/api/memory/<path:normalized_key>")
    def api_delete_memory(normalized_key: str) -> Response:
        db.delete_merchant_rule(normalized_key)
        return jsonify({"ok": True})

    @app.put("/api/billing-config")
    def api_update_billing_config() -> tuple[Response, int]:
        payload = request.get_json(silent=True) or {}
        try:
            closing_day = int(payload.get("closing_day", 4))
            due_day = int(payload.get("due_day", 11))
        except (TypeError, ValueError):
            return jsonify({"error": "Dias inválidos."}), 400

        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            try:
                get_excel_storage(cfg).update_config_days(closing_day, due_day)
            except ExcelStorageError as exc:
                return jsonify({"error": str(exc)}), 409

        updated = db.update_billing_config(closing_day, due_day)
        return jsonify(updated), 200

    @app.post("/api/recurrings/confirm")
    def api_confirm_recurring() -> tuple[Response, int]:
        payload = request.get_json(silent=True) or {}
        merchant_name = str(payload.get("merchant_name", "")).strip()
        if not merchant_name:
            return jsonify({"error": "Nome do gasto fixo obrigatório."}), 400
        db.confirm_recurring(
            merchant_name=merchant_name,
            category=canonical_category(str(payload.get("category", "Assinaturas"))),
            payment_method=canonical_payment_method(str(payload.get("payment_method", "Crédito"))),
            expected_amount_cents=int(payload.get("expected_amount_cents", 0)),
            typical_day=int(payload.get("typical_day_of_month", 10)),
        )
        return jsonify({"ok": True}), 201

    @app.post("/api/recurrings/dismiss")
    def api_dismiss_recurring() -> Response:
        payload = request.get_json(silent=True) or {}
        key = str(payload.get("normalized_key", "")).strip()
        if key:
            db.dismiss_recurring_key(key)
        return jsonify({"ok": True})

    @app.delete("/api/recurrings/<rec_id>")
    def api_delete_recurring(rec_id: str) -> Response:
        db.delete_recurring_expense(rec_id)
        return jsonify({"ok": True})

    @app.post("/api/import")
    def api_import_spreadsheet() -> tuple[Response, int]:
        uploaded = request.files.get("file")
        if uploaded is None or not uploaded.filename:
            return jsonify({"error": "Nenhum arquivo enviado."}), 400

        raw_bytes = uploaded.read()
        parsed = import_spreadsheet_bytes(raw_bytes)
        if parsed["error_message"]:
            return jsonify({"error": parsed["error_message"]}), 400

        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            billing_cfg = db.get_billing_config()
            try:
                res_imp = get_excel_storage(cfg).import_transactions_dedup(
                    parsed["transactions"],
                    closing_day=billing_cfg["closing_day"],
                    due_day=billing_cfg["due_day"],
                )
            except ExcelStorageError as exc:
                return jsonify({"error": str(exc)}), 409
            db.sync_memory_from_external_transactions(parsed["transactions"])
            rules_count = len(db.list_merchant_rules())
            return jsonify(
                {
                    "detected_format": parsed["detected_format"],
                    "total_data_rows": parsed["total_data_rows"],
                    "skipped_rows": parsed["skipped_rows"],
                    "added_count": res_imp["added_count"],
                    "duplicate_count": res_imp["duplicate_count"],
                    "learned_rules_count": rules_count,
                }
            ), 200

        summary = db.import_transactions(parsed["transactions"])
        return jsonify(
            {
                "detected_format": parsed["detected_format"],
                "total_data_rows": parsed["total_data_rows"],
                "skipped_rows": parsed["skipped_rows"],
                "added_count": summary["added_count"],
                "duplicate_count": summary["duplicate_count"],
                "learned_rules_count": summary["learned_rules_count"],
            }
        ), 200

    @app.get("/api/export/xlsx")
    def api_export_xlsx() -> Response:
        ctx = load_active_context()
        transactions = ctx["transactions"]
        billing_cfg = ctx["billing_config"]

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Lançamentos"
        headers = [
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
        ws.append(headers)

        ordered = sorted(transactions, key=lambda t: (t.get("tx_date", ""), t.get("merchant", "")))
        for r_idx, tx in enumerate(ordered, start=2):
            d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
            total_inst = int(tx.get("total_installments") or 1)
            inst_num = int(tx.get("installment_number") or 1)
            ws.cell(row=r_idx, column=1, value=d).number_format = "dd/mm/yyyy"
            ws.cell(row=r_idx, column=2, value=tx["merchant"])
            ws.cell(row=r_idx, column=3, value=tx["category"])
            ws.cell(row=r_idx, column=4, value=tx["payment_method"])
            ws.cell(row=r_idx, column=5, value=round(tx["amount_cents"] / 100.0, 2)).number_format = "R$ #,##0.00"
            ws.cell(row=r_idx, column=6, value=tx.get("bank_name") or None)
            ws.cell(row=r_idx, column=7, value=total_inst if total_inst > 1 else None)
            ws.cell(row=r_idx, column=8, value=inst_num if total_inst > 1 else None)
            c_comp = ws.cell(row=r_idx, column=9, value=f'=IF($A{r_idx}="","",DATE(YEAR($A{r_idx}),MONTH($A{r_idx}),1))')
            c_comp.number_format = "mmm/yyyy"
            c_fat = ws.cell(
                row=r_idx,
                column=10,
                value=(
                    f'=IF($A{r_idx}="","",IF($D{r_idx}<>"Crédito","",IF(DAY($A{r_idx})<Config!$B$3,'
                    f'DATE(YEAR($A{r_idx}),MONTH($A{r_idx}),1),DATE(YEAR($A{r_idx}),MONTH($A{r_idx})+1,1))))'
                ),
            )
            c_fat.number_format = "mmm/yyyy"

        for idx in range(1, len(headers) + 1):
            ws.column_dimensions[get_column_letter(idx)].width = 18 if idx == 2 else 15

        ws_cfg = wb.create_sheet("Config")
        ws_cfg["A1"] = "Parâmetros"
        ws_cfg["A3"] = "Dia de fechamento da fatura"
        ws_cfg["B3"] = billing_cfg["closing_day"]
        ws_cfg["A4"] = "Dia de vencimento (pagamento)"
        ws_cfg["B4"] = billing_cfg["due_day"]

        ws_listas = wb.create_sheet("Listas")
        ws_listas["A1"] = "Categorias"
        ws_listas["C1"] = "Meios"
        ws_listas["E1"] = "Cartões"
        for i, cat in enumerate(ctx["categories"], start=2):
            ws_listas.cell(row=i, column=1, value=cat["label"])
        for i, pay in enumerate(ctx["payment_methods"], start=2):
            ws_listas.cell(row=i, column=3, value=pay["label"])
        for i, card in enumerate(ctx["cards"], start=2):
            ws_listas.cell(row=i, column=5, value=card)

        buf = io.BytesIO()
        wb.save(buf)
        wb.close()
        return Response(
            buf.getvalue(),
            mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={
                "Content-Disposition": f'attachment; filename="Planilha-Financeira-{date.today().isoformat()}.xlsx"'
            },
        )

    @app.get("/api/export/csv")
    def api_export_csv() -> Response:
        ctx = load_active_context()
        transactions = ctx["transactions"]

        output = io.StringIO()
        writer = csv.writer(output, delimiter=";")
        writer.writerow(
            [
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
        )
        for tx in transactions:
            d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
            val_str = f"{tx['amount_cents'] / 100:.2f}".replace(".", ",")
            ym = f"{d.month:02d}/{d.year}"
            inv_ym = tx.get("invoice_ym")
            inv_str = f"{inv_ym[5:7]}/{inv_ym[:4]}" if inv_ym else ""
            writer.writerow(
                [
                    d.strftime("%d/%m/%Y"),
                    tx["merchant"],
                    tx["category"],
                    tx["payment_method"],
                    val_str,
                    tx["bank_name"],
                    tx["total_installments"] if tx["total_installments"] > 1 else "",
                    tx["installment_number"] if tx["total_installments"] > 1 else "",
                    ym,
                    inv_str,
                ]
            )

        csv_bytes = ("\ufeff" + output.getvalue()).encode("utf-8")
        return Response(
            csv_bytes,
            mimetype="text/csv; charset=utf-8",
            headers={
                "Content-Disposition": f'attachment; filename="controle-financeiro-{date.today().isoformat()}.csv"'
            },
        )

    @app.put("/api/category-budgets")
    def api_update_category_budgets() -> tuple[Response, int]:
        payload = request.get_json(silent=True) or {}
        raw_items = payload.get("budgets")
        if isinstance(raw_items, dict):
            parsed: dict[str, int] = {}
            for cat_name, val in raw_items.items():
                cat_str = str(cat_name or "").strip()
                if not cat_str:
                    continue
                if val in (None, "", 0, "0"):
                    parsed[cat_str] = 0
                elif isinstance(val, (int, float)):
                    parsed[cat_str] = max(0, int(round(val)))
                else:
                    parsed[cat_str] = parse_amount_cents(str(val)) or 0
            updated = db.replace_category_budgets(parsed)
            return jsonify({"ok": True, "category_budgets": updated}), 200

        cat_single = str(payload.get("category") or "").strip()
        if not cat_single:
            return jsonify({"error": "Informe a categoria ou o mapa de metas."}), 400
        raw_val = payload.get("limit_cents", payload.get("limit", 0))
        if raw_val in (None, "", 0, "0"):
            cents = 0
        elif isinstance(raw_val, (int, float)):
            cents = max(0, int(round(raw_val)))
        else:
            cents = parse_amount_cents(str(raw_val)) or 0
        updated = db.set_category_budget(cat_single, cents)
        return jsonify({"ok": True, "category_budgets": updated}), 200

    @app.post("/api/demo/seed")
    def api_demo_seed() -> tuple[Response, int]:
        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            return jsonify(
                {"error": "Para proteger sua planilha pessoal, 'Popular Demo' só é permitido no modo SQLite."}
            ), 400
        summary = db.seed_demo_data()
        return jsonify(summary), 200

    @app.post("/api/demo/clear")
    def api_demo_clear() -> tuple[Response, int]:
        cfg = get_settings()
        if cfg["storage_mode"] == "excel":
            return jsonify(
                {"error": "Por segurança, 'Limpar Banco' é bloqueado no modo Planilha Excel."}
            ), 400
        db.clear_all()
        return jsonify({"ok": True}), 200

    return app


app = create_app()

if __name__ == "__main__":
    host = "127.0.0.1"
    port = int(os.environ.get("PORT", "5000"))
    print(f"\n  Controle Financeiro Local ativo em: http://{host}:{port}")
    print(f"  Dados auxiliares: {DEFAULT_DB_PATH}")
    print("  Escutando apenas em 127.0.0.1 (acesso restrito a este PC).\n")
    app.run(host=host, port=port, debug=False)
