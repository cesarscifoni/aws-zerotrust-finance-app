from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from typing import Any

DIACRITICS_RE = re.compile(r"[\u0300-\u036f]+")
NON_ALNUM_RE = re.compile(r"[^a-z0-9\s]")
MULTI_SPACE_RE = re.compile(r"\s+")

MAX_VARIATION_RATIO = 0.25


def normalize_merchant_key(merchant: str) -> str:
    decomposed = unicodedata.normalize("NFD", (merchant or "").strip())
    stripped = DIACRITICS_RE.sub("", decomposed).lower()
    cleaned = NON_ALNUM_RE.sub(" ", stripped)
    return MULTI_SPACE_RE.sub(" ", cleaned).strip()


def find_merchant_rule_match(
    merchant: str,
    rules_by_key: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    key = normalize_merchant_key(merchant)
    if len(key) < 2:
        return None
    if key in rules_by_key:
        return rules_by_key[key]

    candidates = [
        rule for rule in rules_by_key.values()
        if len(rule["normalized_key"]) >= 4
        and (rule["normalized_key"] in key or key in rule["normalized_key"])
    ]
    if not candidates:
        return None
    return max(candidates, key=lambda r: r.get("usage_count", 1))


def detect_recurring_candidates(
    transactions: list[dict[str, Any]],
    confirmed_recurrings: list[dict[str, Any]],
    dismissed_keys: set[str],
    today: date | None = None,
) -> list[dict[str, Any]]:
    ref_today = today or date.today()
    current_ym = ref_today.year * 12 + (ref_today.month - 1)
    confirmed_keys = {r["normalized_merchant_key"] for r in confirmed_recurrings}

    eligible: list[dict[str, Any]] = []
    for tx in transactions:
        if tx.get("status") != "CONFIRMED":
            continue
        if normalize_merchant_key(tx.get("category") or "") in (
            "receita",
            "receitas",
            "recebimento",
            "recebimentos",
            "renda",
            "salario",
            "entrada",
        ):
            continue
        if tx.get("total_installments", 1) > 1:
            continue
        tx_d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
        if tx_d <= ref_today:
            eligible.append(tx)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for tx in eligible:
        key = normalize_merchant_key(tx["merchant"])
        if len(key) < 2 or key in confirmed_keys or key in dismissed_keys:
            continue
        grouped.setdefault(key, []).append(tx)

    results: list[dict[str, Any]] = []
    for key, txs in grouped.items():
        by_month: dict[int, list[dict[str, Any]]] = {}
        for tx in txs:
            tx_d = datetime.strptime(tx["tx_date"][:10], "%Y-%m-%d").date()
            ym = tx_d.year * 12 + (tx_d.month - 1)
            by_month.setdefault(ym, []).append(tx)

        if len(by_month) < 2:
            continue

        avg_freq = len(txs) / len(by_month)
        if avg_freq > 1.5:
            continue

        monthly_totals = [
            (ym, sum(item["amount_cents"] for item in items))
            for ym, items in sorted(by_month.items())
        ]
        amounts = [val for _, val in monthly_totals]
        avg_cents = sum(amounts) // len(amounts)
        if avg_cents <= 0:
            continue

        max_dev = max(abs(a - avg_cents) / avg_cents for a in amounts)
        if max_dev > MAX_VARIATION_RATIO:
            continue

        latest_tx = max(txs, key=lambda t: t["tx_date"])
        last_amount = amounts[-1]
        prev_amounts = amounts[:-1]
        prev_avg = sum(prev_amounts) // len(prev_amounts) if prev_amounts else avg_cents
        delta_pct = None
        if prev_avg > 0 and last_amount != prev_avg:
            pct = round(((last_amount - prev_avg) / prev_avg) * 100)
            if abs(pct) >= 3:
                delta_pct = pct

        days = [datetime.strptime(t["tx_date"][:10], "%Y-%m-%d").date().day for t in txs]
        typical_day = max(1, min(28, round(sum(days) / len(days))))

        results.append(
            {
                "normalized_key": key,
                "merchant_name": latest_tx["merchant"],
                "category": latest_tx.get("category") or "Assinaturas",
                "payment_method": latest_tx.get("payment_method") or "Crédito",
                "average_amount_cents": avg_cents,
                "last_amount_cents": last_amount,
                "typical_day_of_month": typical_day,
                "months_observed": len(by_month),
                "price_delta_percent": delta_pct,
                "paid_this_month": current_ym in by_month,
            }
        )

    return sorted(results, key=lambda item: item["average_amount_cents"], reverse=True)


def evaluate_confirmed_recurrings(
    confirmed_recurrings: list[dict[str, Any]],
    transactions: list[dict[str, Any]],
    today: date | None = None,
) -> list[dict[str, Any]]:
    ref_today = today or date.today()
    ym_prefix = f"{ref_today.year:04d}-{ref_today.month:02d}"

    this_month_txs = [
        tx for tx in transactions
        if tx.get("status") == "CONFIRMED" and tx["tx_date"].startswith(ym_prefix)
    ]

    evaluated: list[dict[str, Any]] = []
    for rec in confirmed_recurrings:
        matching = [
            tx for tx in this_month_txs
            if normalize_merchant_key(tx["merchant"]) == rec["normalized_merchant_key"]
        ]
        actual_cents = sum(tx["amount_cents"] for tx in matching) if matching else None
        delta_pct = None
        if actual_cents is not None and rec["expected_amount_cents"] > 0:
            pct = round(((actual_cents - rec["expected_amount_cents"]) / rec["expected_amount_cents"]) * 100)
            if abs(pct) >= 3:
                delta_pct = pct

        evaluated.append(
            {
                "id": rec["id"],
                "normalized_merchant_key": rec["normalized_merchant_key"],
                "merchant_name": rec["merchant_name"],
                "category": rec["category"],
                "payment_method": rec["payment_method"],
                "expected_amount_cents": rec["expected_amount_cents"],
                "typical_day_of_month": rec["typical_day_of_month"],
                "paid_this_month": actual_cents is not None,
                "actual_this_month_cents": actual_cents,
                "price_delta_percent": delta_pct,
            }
        )
    return sorted(evaluated, key=lambda item: item["typical_day_of_month"])
