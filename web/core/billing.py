from __future__ import annotations

import calendar
import uuid
from datetime import date, datetime, timedelta
from typing import Any

from core.intelligence import normalize_merchant_key

INCOME_CATEGORY_LABEL = "Receita"

# 18 categorias oficiais espelhadas na aba "Listas" da Planilha Financeira - Nova.xlsx
DEFAULT_CATEGORIES = [
    {"id": "Assinaturas", "label": "Assinaturas", "color": "#2DD4BF", "kind": "EXPENSE"},
    {"id": "Carro", "label": "Carro", "color": "#818CF8", "kind": "EXPENSE"},
    {"id": "Comida/Delivery", "label": "Comida/Delivery", "color": "#38BDF8", "kind": "EXPENSE"},
    {"id": "Custo Fixo", "label": "Custo Fixo", "color": "#A78BFA", "kind": "EXPENSE"},
    {"id": "Educação", "label": "Educação", "color": "#60A5FA", "kind": "EXPENSE"},
    {"id": "Eletrônicos", "label": "Eletrônicos", "color": "#22D3EE", "kind": "EXPENSE"},
    {"id": "Lazer", "label": "Lazer", "color": "#FBBF24", "kind": "EXPENSE"},
    {"id": "Mercado", "label": "Mercado", "color": "#10B981", "kind": "EXPENSE"},
    {"id": "Moradia", "label": "Moradia", "color": "#C084FC", "kind": "EXPENSE"},
    {"id": "Outros", "label": "Outros", "color": "#94A3B8", "kind": "EXPENSE"},
    {"id": "Pedágio/Estacionamento", "label": "Pedágio/Estacionamento", "color": "#93C5FD", "kind": "EXPENSE"},
    {"id": "Presentes", "label": "Presentes", "color": "#F472B6", "kind": "EXPENSE"},
    {"id": "Receita", "label": "Receita", "color": "#34D399", "kind": "INCOME"},
    {"id": "Saúde/Farmácia", "label": "Saúde/Farmácia", "color": "#FB7185", "kind": "EXPENSE"},
    {"id": "Tarifas", "label": "Tarifas", "color": "#F97316", "kind": "EXPENSE"},
    {"id": "Transporte/Combustível", "label": "Transporte/Combustível", "color": "#6366F1", "kind": "EXPENSE"},
    {"id": "Vestuário", "label": "Vestuário", "color": "#E879F9", "kind": "EXPENSE"},
    {"id": "Viagem", "label": "Viagem", "color": "#FACC15", "kind": "EXPENSE"},
]

EXTRA_CATEGORY_COLORS = [
    "#38BDF8", "#34D399", "#818CF8", "#FBBF24", "#FB7185",
    "#2DD4BF", "#A78BFA", "#60A5FA", "#F472B6", "#F97316",
]

# Alias mantido para compatibilidade
CATEGORIES = DEFAULT_CATEGORIES

PAYMENT_METHODS = [
    {"id": "Crédito", "label": "Crédito", "short": "Crédito"},
    {"id": "Débito", "label": "Débito", "short": "Débito"},
    {"id": "Pix", "label": "Pix", "short": "Pix"},
    {"id": "Dinheiro", "label": "Dinheiro", "short": "Dinheiro"},
]

DEFAULT_CARDS = ["Nubank", "Itaú"]

MONTH_SHORT_PT = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
MONTH_FULL_PT = [
    "Janeiro", "Fevereiro", "Março", "Abril", "Maio", "Junho",
    "Julho", "Agosto", "Setembro", "Outubro", "Novembro", "Dezembro",
]
WEEKDAY_SHORT_PT = ["Seg", "Ter", "Qua", "Qui", "Sex", "Sáb", "Dom"]

MAX_INSTALLMENTS = 48

_COLOR_BY_NORM_CAT = {normalize_merchant_key(c["label"]): c["color"] for c in DEFAULT_CATEGORIES}
_LABEL_BY_NORM_CAT = {normalize_merchant_key(c["label"]): c["label"] for c in DEFAULT_CATEGORIES}


def is_income_category(category: str | None) -> bool:
    key = normalize_merchant_key(category or "")
    return key in ("receita", "receitas", "recebimento", "recebimentos", "renda", "salario", "entrada")


def is_income_tx(tx: dict[str, Any]) -> bool:
    return is_income_category(tx.get("category"))


def is_invoice_payment_tx(tx: dict[str, Any]) -> bool:
    """Identifica pagamentos de fatura do cartão lançados na conta (ex.: categoria 'Fatura Crédito' em Débito/Pix)."""
    if is_income_tx(tx):
        return False
    if canonical_payment_method(tx.get("payment_method")) == "Crédito":
        return False
    cat_key = normalize_merchant_key(tx.get("category") or "")
    return "fatura" in cat_key


def build_category_catalog(extra_labels: list[str] | None = None) -> list[dict[str, str]]:
    """Constrói catálogo de categorias priorizando exatamente os nomes da aba Listas."""
    if not extra_labels:
        return list(DEFAULT_CATEGORIES)

    catalog: list[dict[str, str]] = []
    seen: set[str] = set()
    for idx, raw_label in enumerate(extra_labels):
        label = raw_label.strip()
        if not label:
            continue
        norm = normalize_merchant_key(label)
        if norm in seen:
            continue
        seen.add(norm)
        income = is_income_category(label)
        color = "#34D399" if income else _COLOR_BY_NORM_CAT.get(norm, EXTRA_CATEGORY_COLORS[idx % len(EXTRA_CATEGORY_COLORS)])
        catalog.append(
            {
                "id": label,
                "label": label,
                "color": color,
                "kind": "INCOME" if income else "EXPENSE",
            }
        )

    # Garante que "Receita" exista no catálogo mesmo se removida da lista
    if not any(c["kind"] == "INCOME" for c in catalog):
        catalog.append({"id": "Receita", "label": "Receita", "color": "#34D399", "kind": "INCOME"})
    return catalog


def canonical_payment_method(raw: str | None, fallback_card: str = "", total_installments: int = 1) -> str:
    key = normalize_merchant_key(raw or "")
    if "credit" in key or key == "cc":
        return "Crédito"
    if "debit" in key or key == "cd":
        return "Débito"
    if "pix" in key:
        return "Pix"
    if "dinheir" in key or "especie" in key:
        return "Dinheiro"
    if total_installments > 1 or fallback_card:
        return "Crédito"
    return "Débito"


def canonical_category(raw: str | None, known_labels: list[str] | None = None) -> str:
    text = (raw or "").strip()
    if not text:
        return "Outros"
    norm = normalize_merchant_key(text)

    # 1. Match direto com listas da planilha ou catálogo padrão
    if known_labels:
        for lbl in known_labels:
            if normalize_merchant_key(lbl) == norm:
                return lbl
    if norm in _LABEL_BY_NORM_CAT:
        return _LABEL_BY_NORM_CAT[norm]

    # 2. Mapeamento por sinônimos comuns (legado / importação de outros arquivos)
    if is_income_category(text) or any(
        k in norm for k in ("receb", "receit", "salar", "reembols", "dividend", "rendiment", "freelanc", "bonus")
    ):
        return "Receita"
    if any(k in norm for k in ("aliment", "comida", "delivery", "restaur", "ifood", "padar", "lanche", "cafe")):
        return "Comida/Delivery"
    if any(k in norm for k in ("mercad", "superm", "feira", "acougu", "horti")):
        return "Mercado"
    if any(k in norm for k in ("pedag", "estacion")):
        return "Pedágio/Estacionamento"
    if any(k in norm for k in ("transp", "combust", "gasol", "uber", "etanol")):
        return "Transporte/Combustível"
    if "carro" in norm or "mecan" in norm or "ipva" in norm:
        return "Carro"
    if any(k in norm for k in ("custo fixo", "convenio", "fixo")):
        return "Custo Fixo"
    if any(k in norm for k in ("morad", "casa", "alug", "condom", "energ", "luz", "agua", "internet")):
        return "Moradia"
    if any(k in norm for k in ("saud", "farm", "medic", "dentist", "exame", "academ")):
        return "Saúde/Farmácia"
    if any(k in norm for k in ("assinat", "stream", "spotify", "netflix", "crunchy")):
        return "Assinaturas"
    if any(k in norm for k in ("educa", "curso", "faculd", "livro")):
        return "Educação"
    if any(k in norm for k in ("eletron", "informatic", "celul", "noteb")):
        return "Eletrônicos"
    if any(k in norm for k in ("vestu", "roupa", "calcad", "tenis", "camis")):
        return "Vestuário"
    if any(k in norm for k in ("viag", "hotel", "passag", "aere")):
        return "Viagem"
    if "present" in norm:
        return "Presentes"
    if any(k in norm for k in ("tarif", "taxa", "anuid", "juros")):
        return "Tarifas"
    if any(k in norm for k in ("lazer", "cinem", "show", "bar", "parque", "ingresso")):
        return "Lazer"
    return text if known_labels is None else "Outros"


def add_months(d: date, months: int) -> date:
    """Avança/recua meses preservando o dia (clamped ao último dia do mês destino)."""
    zero_based_month = d.month - 1 + months
    year = d.year + zero_based_month // 12
    month = (zero_based_month % 12) + 1
    max_day = calendar.monthrange(year, month)[1]
    return date(year, month, min(d.day, max_day))


def split_amount_cents(
    input_amount_cents: int,
    total_installments: int,
    amount_is_per_installment: bool = False,
) -> list[int]:
    count = max(1, min(total_installments, MAX_INSTALLMENTS))
    if count == 1:
        return [input_amount_cents]
    if amount_is_per_installment:
        return [input_amount_cents] * count
    base_share = input_amount_cents // count
    remainder = input_amount_cents % count
    return [base_share + remainder if i == 0 else base_share for i in range(count)]


def compute_invoice_ym_for_purchase(purchase_date: date, closing_day: int) -> tuple[int, int]:
    """
    Regra exata da fórmula da Planilha Financeira - Nova.xlsx (coluna J):
    IF(DAY(A) < Config!B3, DATE(YEAR(A), MONTH(A), 1), DATE(YEAR(A), MONTH(A)+1, 1))
    - Compras ANTES do dia de fechamento (< closing_day): entram na fatura do MESMO mês.
    - Compras NO DIA ou APÓS o fechamento (>= closing_day): entram na fatura do MÊS SEGUINTE.
    """
    safe_closing = max(1, min(28, closing_day))
    if purchase_date.day < safe_closing:
        return purchase_date.year, purchase_date.month
    nxt = add_months(date(purchase_date.year, purchase_date.month, 1), 1)
    return nxt.year, nxt.month


def generate_transactions_for_entry(
    *,
    amount_cents: int,
    merchant: str,
    bank_name: str,
    category: str,
    payment_method: str,
    purchase_date: date,
    total_installments: int = 1,
    amount_is_per_installment: bool = False,
) -> list[dict[str, Any]]:
    norm_pay = canonical_payment_method(payment_method, bank_name, total_installments)
    income = is_income_category(category)
    sanitized_count = (
        max(1, min(total_installments, MAX_INSTALLMENTS))
        if (norm_pay == "Crédito" and not income)
        else 1
    )

    if sanitized_count == 1:
        return [
            {
                "id": str(uuid.uuid4()),
                "amount_cents": amount_cents,
                "merchant": merchant,
                "bank_name": bank_name,
                "tx_date": purchase_date.isoformat(),
                "purchase_date": purchase_date.isoformat(),
                "category": category,
                "payment_method": norm_pay,
                "status": "CONFIRMED",
                "installment_group_id": None,
                "installment_number": 1,
                "total_installments": 1,
            }
        ]

    group_seed = f"{normalize_merchant_key(merchant)}|{normalize_merchant_key(bank_name)}|{sanitized_count}"
    group_id = str(uuid.uuid5(uuid.NAMESPACE_OID, group_seed))
    shares = split_amount_cents(amount_cents, sanitized_count, amount_is_per_installment)
    results: list[dict[str, Any]] = []
    for idx, parcel_cents in enumerate(shares):
        parcel_date = add_months(purchase_date, idx)
        results.append(
            {
                "id": str(uuid.uuid4()),
                "amount_cents": parcel_cents,
                "merchant": merchant,
                "bank_name": bank_name,
                "tx_date": parcel_date.isoformat(),
                "purchase_date": parcel_date.isoformat(),
                "category": category,
                "payment_method": "Crédito",
                "status": "CONFIRMED",
                "installment_group_id": group_id,
                "installment_number": idx + 1,
                "total_installments": sanitized_count,
            }
        )
    return results


def expand_missing_future_installments(
    transactions: list[dict[str, Any]],
    closing_day: int,
    today: date | None = None,
) -> list[dict[str, Any]]:
    """
    Projeta automaticamente parcelas futuras faltantes de compras parceladas no crédito
    quando apenas a(s) primeira(s) parcela(s) foi(ram) lançada(s) manualmente na planilha.
    - Nunca duplica parcelas que já existam fisicamente (mesmo se a descrição mudar levemente).
    - Só projeta séries ativas (cuja última parcela lançada está no ciclo anterior ou atual)
      e cujo mês de fatura projetado seja >= fatura aberta atual.
    """
    ref_today = today or date.today()
    safe_closing = max(1, min(28, closing_day))
    open_ym = compute_invoice_ym_for_purchase(ref_today, safe_closing)
    prev_open_d = add_months(date(open_ym[0], open_ym[1], 1), -1)
    min_active_latest_ym = (prev_open_d.year, prev_open_d.month)

    # Assinaturas reais para evitar duplicação mesmo quando a descrição da parcela muda
    # (ex.: "Ingressos Parque Tematico" 2/5 -> "Parque Tematico" 5/5)
    real_parcel_sigs: set[tuple[str, int, int, int]] = set()
    groups: dict[str, list[dict[str, Any]]] = {}
    for tx in transactions:
        if tx.get("status") != "CONFIRMED" or is_income_tx(tx):
            continue
        total_inst = int(tx.get("total_installments") or 1)
        if total_inst <= 1:
            continue
        if canonical_payment_method(tx.get("payment_method")) != "Crédito":
            continue

        tx_inv = tx.get("invoice_ym")
        if not (tx_inv and len(tx_inv) == 7 and tx_inv[4] == "-"):
            tx_d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
            iy, im = compute_invoice_ym_for_purchase(tx_d, safe_closing)
            tx_inv = f"{iy:04d}-{im:02d}"
        real_parcel_sigs.add((tx_inv, int(tx["amount_cents"]), int(tx.get("installment_number") or 1), total_inst))

        gkey = tx.get("installment_group_id") or (
            f"{normalize_merchant_key(tx.get('merchant', ''))}|"
            f"{normalize_merchant_key(tx.get('bank_name', ''))}|{total_inst}"
        )
        groups.setdefault(gkey, []).append(tx)

    projected: list[dict[str, Any]] = []
    for gkey, items in groups.items():
        existing_nums = {int(t.get("installment_number") or 1) for t in items}
        latest = max(items, key=lambda t: (int(t.get("installment_number") or 1), t.get("tx_date", "")))
        latest_num = int(latest.get("installment_number") or 1)
        total_inst = int(latest.get("total_installments") or 1)
        if latest_num >= total_inst:
            continue

        latest_date = datetime.strptime(latest["tx_date"][:10], "%Y-%m-%d").date()
        inv_ym_str = latest.get("invoice_ym")
        if inv_ym_str and len(inv_ym_str) == 7 and inv_ym_str[4] == "-":
            latest_inv_base = date(int(inv_ym_str[:4]), int(inv_ym_str[5:7]), 1)
        else:
            iy, im = compute_invoice_ym_for_purchase(latest_date, safe_closing)
            latest_inv_base = date(iy, im, 1)

        # Ignora séries antigas abandonadas há mais de 1 ciclo (ex.: meses anteriores pagos em lote)
        if (latest_inv_base.year, latest_inv_base.month) < min_active_latest_ym:
            continue

        for k in range(latest_num + 1, total_inst + 1):
            if k in existing_nums:
                continue
            delta = k - latest_num
            proj_date = add_months(latest_date, delta)
            proj_inv_d = add_months(latest_inv_base, delta)
            proj_ym = (proj_inv_d.year, proj_inv_d.month)
            if proj_ym < open_ym:
                continue
            proj_inv_str = f"{proj_inv_d.year:04d}-{proj_inv_d.month:02d}"
            if (proj_inv_str, int(latest["amount_cents"]), k, total_inst) in real_parcel_sigs:
                continue
            projected.append(
                {
                    "id": f"proj:{gkey}:{k}/{total_inst}",
                    "amount_cents": latest["amount_cents"],
                    "merchant": latest["merchant"],
                    "bank_name": latest.get("bank_name", ""),
                    "tx_date": proj_date.isoformat(),
                    "purchase_date": proj_date.isoformat(),
                    "invoice_ym": proj_inv_str,
                    "category": latest["category"],
                    "payment_method": "Crédito",
                    "status": "CONFIRMED",
                    "installment_group_id": latest.get("installment_group_id"),
                    "installment_number": k,
                    "total_installments": total_inst,
                    "is_projected": True,
                }
            )
    return projected


def compute_invoice_overview(
    transactions: list[dict[str, Any]],
    closing_day: int,
    due_day: int,
    months_ahead: int = 4,
    today: date | None = None,
) -> dict[str, Any]:
    """
    Calcula a fatura do ciclo de referência e as próximas faturas usando a regra
    exata da planilha (DAY < closing_day -> mesmo mês; DAY >= closing_day -> mês seguinte),
    incluindo automaticamente parcelas futuras pendentes que ainda não tenham linha física.
    """
    ref_today = today or date.today()
    safe_closing = max(1, min(28, closing_day))
    safe_due = max(1, min(28, due_day))

    # Mês da fatura aberta para a data de referência
    open_year, open_month = compute_invoice_ym_for_purchase(ref_today, safe_closing)
    open_closing_date = date(open_year, open_month, safe_closing)
    open_due_date = date(open_year, open_month, safe_due)
    if safe_due < safe_closing:
        nxt_due = add_months(date(open_year, open_month, 1), 1)
        open_due_date = date(nxt_due.year, nxt_due.month, safe_due)

    prev_closing_date = add_months(open_closing_date, -1)
    total_cycle_days = max(1, (open_closing_date - prev_closing_date).days)
    elapsed_days = max(0, (ref_today - prev_closing_date).days)
    cycle_progress = min(1.0, max(0.0, elapsed_days / total_cycle_days))

    # Agrupa todos os gastos de Crédito (reais + parcelas futuras projetadas) pelo (year, month) da fatura
    projected_missing = expand_missing_future_installments(transactions, closing_day=safe_closing, today=ref_today)
    all_credit_source = list(transactions) + projected_missing
    by_invoice_ym: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for tx in all_credit_source:
        if tx.get("status") != "CONFIRMED" or is_income_tx(tx):
            continue
        if canonical_payment_method(tx.get("payment_method")) != "Crédito":
            continue

        # Usa invoice_ym já lido da coluna J da planilha quando disponível
        inv_ym_str = tx.get("invoice_ym")
        if inv_ym_str and len(inv_ym_str) == 7 and inv_ym_str[4] == "-":
            ym = (int(inv_ym_str[:4]), int(inv_ym_str[5:7]))
        else:
            tx_d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
            ym = compute_invoice_ym_for_purchase(tx_d, safe_closing)
        by_invoice_ym.setdefault(ym, []).append(tx)

    open_items = by_invoice_ym.get((open_year, open_month), [])

    # Mapa de todas as faturas por YYYY-MM (para o Dashboard exibir a fatura do mês selecionado!)
    invoices_by_ym = {
        f"{y:04d}-{m:02d}": {
            "total_cents": sum(t["amount_cents"] for t in items),
            "count": len(items),
            "due_date": f"{safe_due:02d}/{m:02d}",
            "closing_date": f"{safe_closing:02d}/{m:02d}",
        }
        for (y, m), items in by_invoice_ym.items()
    }

    upcoming: list[dict[str, Any]] = []
    for offset in range(1, months_ahead + 1):
        fut_d = add_months(date(open_year, open_month, 1), offset)
        fy, fm = fut_d.year, fut_d.month
        items = by_invoice_ym.get((fy, fm), [])
        upcoming.append(
            {
                "ym": f"{fy:04d}-{fm:02d}",
                "month_label": MONTH_SHORT_PT[fm - 1],
                "year": fy,
                "closing_date": f"{safe_closing:02d}/{fm:02d}",
                "due_date": f"{safe_due:02d}/{fm:02d}",
                "total_cents": sum(t["amount_cents"] for t in items),
                "count": len(items),
            }
        )

    return {
        "closing_day": safe_closing,
        "due_day": safe_due,
        "open_ym": f"{open_year:04d}-{open_month:02d}",
        "open_month_label": f"{MONTH_FULL_PT[open_month - 1]} {open_year}",
        "open_invoice_cents": sum(t["amount_cents"] for t in open_items),
        "open_invoice_count": len(open_items),
        "next_closing_date": open_closing_date.strftime("%d/%m"),
        "next_due_date": open_due_date.strftime("%d/%m"),
        "days_to_close": max(0, (open_closing_date - ref_today).days),
        "days_to_due": max(0, (open_due_date - ref_today).days),
        "cycle_progress": round(cycle_progress, 4),
        "upcoming_invoices": upcoming,
        "invoices_by_ym": invoices_by_ym,
    }


def resolve_anchor_date(transactions: list[dict[str, Any]], today: date | None = None) -> date:
    """
    Retorna a data do último mês com lançamentos realizados (<= hoje, ou o último da base se todos forem futuros),
    garantindo que o Dashboard e a Análise abram direto no último mês com dados reais!
    """
    ref_today = today or date.today()
    confirmed = [tx for tx in transactions if tx.get("status") == "CONFIRMED"]
    if not confirmed:
        return ref_today

    today_iso = ref_today.isoformat()
    past_or_today = [tx["tx_date"][:10] for tx in confirmed if tx["tx_date"][:10] <= today_iso]
    target_iso = max(past_or_today) if past_or_today else max(tx["tx_date"][:10] for tx in confirmed)
    return datetime.strptime(target_iso, "%Y-%m-%d").date()


def list_available_months(transactions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    yms = sorted({tx["tx_date"][:7] for tx in transactions if tx.get("status") == "CONFIRMED" and len(tx["tx_date"]) >= 7})
    results = []
    for ym in yms:
        y = int(ym[:4])
        m = int(ym[5:7])
        results.append(
            {
                "ym": ym,
                "year": y,
                "month": m,
                "short_label": f"{MONTH_SHORT_PT[m - 1]}/{str(y)[-2:]}",
                "full_label": f"{MONTH_FULL_PT[m - 1]} de {y}",
            }
        )
    return results


def build_monthly_stacked_bars(
    transactions: list[dict[str, Any]],
    is_projection: bool = False,
    anchor_date: date | None = None,
    closing_day: int = 4,
) -> list[dict[str, Any]]:
    ref_d = anchor_date or date.today()
    safe_closing = max(1, min(28, closing_day))
    if is_projection:
        open_y, open_m = compute_invoice_ym_for_purchase(ref_d, safe_closing)
        first_of_anchor = date(open_y, open_m, 1)
    else:
        first_of_anchor = date(ref_d.year, ref_d.month, 1)
    offsets = list(range(0, 6)) if is_projection else list(range(-5, 1))
    effective_txs = (
        list(transactions) + expand_missing_future_installments(transactions, closing_day=safe_closing, today=ref_d)
        if is_projection
        else transactions
    )

    def _effective_ym(tx: dict[str, Any]) -> str:
        if is_projection and not is_income_tx(tx) and canonical_payment_method(tx.get("payment_method")) == "Crédito":
            inv_ym = tx.get("invoice_ym")
            if inv_ym and len(inv_ym) == 7 and inv_ym[4] == "-":
                return inv_ym
            tx_d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
            iy, im = compute_invoice_ym_for_purchase(tx_d, safe_closing)
            return f"{iy:04d}-{im:02d}"
        return (tx.get("tx_date") or "")[:7]

    # Meses que já possuem compras detalhadas no Crédito não devem somar o pagamento da fatura anterior
    months_with_detailed_credit = {
        (tx.get("tx_date") or "")[:7]
        for tx in transactions
        if tx.get("status") == "CONFIRMED"
        and not is_income_tx(tx)
        and canonical_payment_method(tx.get("payment_method")) == "Crédito"
    }

    bars: list[dict[str, Any]] = []
    for offset in offsets:
        m_date = add_months(first_of_anchor, offset)
        ym_prefix = f"{m_date.year:04d}-{m_date.month:02d}"
        month_txs = [tx for tx in effective_txs if _effective_ym(tx) == ym_prefix]
        expense_txs = [
            tx
            for tx in month_txs
            if not is_income_tx(tx)
            and not (
                not is_projection
                and ym_prefix in months_with_detailed_credit
                and is_invoice_payment_tx(tx)
            )
        ]
        income_txs = [tx for tx in month_txs if is_income_tx(tx)]

        total_cents = sum(tx["amount_cents"] for tx in expense_txs)
        income_cents = sum(tx["amount_cents"] for tx in income_txs)

        by_cat: dict[str, int] = {}
        by_pay: dict[str, int] = {}
        for tx in expense_txs:
            cat = tx.get("category") or "Outros"
            pay = tx.get("payment_method") or "Débito"
            by_cat[cat] = by_cat.get(cat, 0) + tx["amount_cents"]
            by_pay[pay] = by_pay.get(pay, 0) + tx["amount_cents"]

        segments = [
            {"category": cat, "total_cents": val}
            for cat, val in sorted(by_cat.items(), key=lambda kv: kv[1], reverse=True)
        ]
        payments = [
            {"payment_method": pay, "total_cents": val}
            for pay, val in sorted(by_pay.items(), key=lambda kv: kv[1], reverse=True)
        ]

        bars.append(
            {
                "ym": ym_prefix,
                "year": m_date.year,
                "month": m_date.month,
                "short_label": f"{MONTH_SHORT_PT[m_date.month - 1]}/{str(m_date.year)[-2:]}",
                "full_label": f"{MONTH_FULL_PT[m_date.month - 1]} de {m_date.year}",
                "total_cents": total_cents,
                "income_cents": income_cents,
                "net_cents": income_cents - total_cents,
                "count": len(expense_txs),
                "segments": segments,
                "payments": payments,
            }
        )
    return bars


def build_last_7_days_bars(
    transactions: list[dict[str, Any]],
    anchor_date: date | None = None,
) -> list[dict[str, Any]]:
    ref_d = anchor_date or date.today()
    expense_txs = [tx for tx in transactions if not is_income_tx(tx)]
    bars: list[dict[str, Any]] = []
    for days_ago in range(6, -1, -1):
        d = ref_d - timedelta(days=days_ago)
        iso = d.isoformat()
        day_sum = sum(tx["amount_cents"] for tx in expense_txs if tx["tx_date"] == iso)
        day_label = f"{d.day:02d}/{d.month:02d}"
        full_label = f"{WEEKDAY_SHORT_PT[d.weekday()]}, {d.day:02d} de {MONTH_SHORT_PT[d.month - 1]}"
        bars.append(
            {
                "iso_date": iso,
                "day_label": day_label,
                "full_label": full_label,
                "total_cents": day_sum,
            }
        )
    return bars
