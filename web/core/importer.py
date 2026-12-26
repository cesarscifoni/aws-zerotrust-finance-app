from __future__ import annotations

import csv
import io
import re
import uuid
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, datetime, timedelta
from typing import Any

from core.billing import (
    add_months,
    canonical_category,
    canonical_payment_method,
)
from core.intelligence import normalize_merchant_key

MAX_XML_ENTRY_BYTES = 10 * 1024 * 1024  # 10 MB por XML interno (proteção contra Zip Bomb)
MAX_CSV_BYTES = 10 * 1024 * 1024        # 10 MB para CSV/TSV
MAX_ROWS = 10_000
MAX_MERCHANT_LEN = 60

CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
CELL_COL_RE = re.compile(r"^([A-Z]+)\d+$")

MONTH_MAP = {
    "jan": 1, "fev": 2, "feb": 2, "mar": 3, "abr": 4, "apr": 4,
    "mai": 5, "may": 5, "jun": 6, "jul": 7, "ago": 8, "aug": 8,
    "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12,
}


def import_spreadsheet_bytes(raw_bytes: bytes) -> dict[str, Any]:
    try:
        if not raw_bytes:
            return _error_result("Arquivo vazio.")

        is_zip_xlsx = len(raw_bytes) >= 2 and raw_bytes[:2] == b"PK"
        if is_zip_xlsx:
            fmt = "Excel (.xlsx)"
            raw_rows = _parse_xlsx_rows(raw_bytes)
        else:
            fmt = "CSV / Texto"
            raw_rows = _parse_delimited_rows(raw_bytes)

        return _convert_rows_to_transactions(raw_rows, fmt)
    except Exception as exc:
        return _error_result(f"Não foi possível ler a planilha: {exc}")


def _error_result(message: str) -> dict[str, Any]:
    return {
        "transactions": [],
        "skipped_rows": 0,
        "total_data_rows": 0,
        "detected_format": "Desconhecido",
        "error_message": message,
    }


def _convert_rows_to_transactions(rows: list[list[str]], fmt: str) -> dict[str, Any]:
    if not rows:
        return {
            "transactions": [],
            "skipped_rows": 0,
            "total_data_rows": 0,
            "detected_format": fmt,
            "error_message": "A planilha está vazia.",
        }

    header_idx = 0
    for idx, row in enumerate(rows[:10]):
        norm_cells = [normalize_merchant_key(c) for c in row]
        if any("valor" in c for c in norm_cells) and any("descri" in c or "data" in c for c in norm_cells):
            header_idx = idx
            break

    headers = [normalize_merchant_key(c) for c in rows[header_idx]]
    cols = _resolve_column_indexes(headers)

    if cols["amount"] < 0 or cols["description"] < 0:
        return {
            "transactions": [],
            "skipped_rows": 0,
            "total_data_rows": 0,
            "detected_format": fmt,
            "error_message": "Colunas obrigatórias ('Descrição' e 'Valor') não encontradas no cabeçalho.",
        }

    def cell(row: list[str], idx: int) -> str:
        if idx < 0 or idx >= len(row):
            return ""
        return row[idx].strip()

    transactions: list[dict[str, Any]] = []
    skipped = 0
    total_non_blank = 0

    for row in rows[header_idx + 1: header_idx + 1 + MAX_ROWS]:
        if all(not c.strip() for c in row):
            continue
        total_non_blank += 1

        desc = CONTROL_CHARS_RE.sub(" ", cell(row, cols["description"])).strip()[:MAX_MERCHANT_LEN]
        amount_cents = parse_amount_cents(cell(row, cols["amount"]))
        if not desc or amount_cents is None or amount_cents <= 0:
            skipped += 1
            continue

        raw_purchase_date = cell(row, cols["purchase_date"])
        raw_category = cell(row, cols["category"])
        raw_payment = cell(row, cols["payment"])
        raw_card = CONTROL_CHARS_RE.sub(" ", cell(row, cols["card"])).strip()[:35]
        raw_total_inst = cell(row, cols["total_installments"])
        raw_inst_num = cell(row, cols["installment_number"])
        raw_comp_month = cell(row, cols["competence_month"])
        raw_inv_month = cell(row, cols["invoice_month"])

        purchase_date = parse_date_flexible(raw_purchase_date)
        comp_ym = parse_year_month_flexible(raw_comp_month) or parse_year_month_flexible(raw_inv_month)
        inst_num, total_inst = parse_installments(raw_inst_num, raw_total_inst)
        effective_date = _resolve_effective_date(purchase_date, comp_ym, inst_num)

        category = map_category(raw_category)
        payment_method = map_payment_method(raw_payment, raw_card, total_inst)
        if raw_card and raw_card != "-":
            bank_name = raw_card
        elif payment_method == "Pix":
            bank_name = "Pix"
        elif payment_method == "Dinheiro":
            bank_name = "Carteira"
        else:
            bank_name = "Conta"

        group_id = None
        if total_inst > 1:
            seed = f"{normalize_merchant_key(desc)}|{normalize_merchant_key(bank_name)}|{total_inst}"
            group_id = str(uuid.uuid5(uuid.NAMESPACE_OID, seed))

        transactions.append(
            {
                "id": str(uuid.uuid4()),
                "amount_cents": amount_cents,
                "merchant": desc,
                "bank_name": bank_name,
                "tx_date": effective_date.isoformat(),
                "category": category,
                "payment_method": payment_method,
                "status": "CONFIRMED",
                "installment_group_id": group_id,
                "installment_number": inst_num,
                "total_installments": total_inst,
            }
        )

    return {
        "transactions": transactions,
        "skipped_rows": skipped,
        "total_data_rows": total_non_blank,
        "detected_format": fmt,
        "error_message": None,
    }


def _resolve_column_indexes(headers: list[str]) -> dict[str, int]:
    def find_col(*matchers) -> int:
        for matcher in matchers:
            for idx, h in enumerate(headers):
                if matcher(h):
                    return idx
        return -1

    return {
        "purchase_date": find_col(
            lambda h: "data" in h and "compra" in h,
            lambda h: h == "data" or h.startswith("data "),
        ),
        "description": find_col(
            lambda h: "descri" in h,
            lambda h: "estabelecimento" in h or "local" in h or "item" in h,
        ),
        "category": find_col(lambda h: "categor" in h or "tipo" in h),
        "payment": find_col(
            lambda h: h == "meio" or "meio" in h or "pagamento" in h or "forma" in h
        ),
        "amount": find_col(
            lambda h: h == "valor" or "valor" in h or "quantia" in h or "preco" in h
        ),
        "card": find_col(lambda h: "cart" in h or "banco" in h or "conta" in h),
        "total_installments": find_col(
            lambda h: h in ("parcelas", "total parcelas")
            or ("parcela" in h and "n" not in h and "num" not in h)
        ),
        "installment_number": find_col(
            lambda h: ("n" in h or "num" in h) and "parcela" in h,
            lambda h: h == "parcela",
        ),
        "competence_month": find_col(lambda h: "compet" in h),
        "invoice_month": find_col(lambda h: "fatura" in h),
    }


def _resolve_effective_date(
    purchase_date: date | None,
    comp_ym: tuple[int, int] | None,
    installment_number: int,
) -> date:
    base = purchase_date or date.today()
    if comp_ym is not None:
        year, month = comp_ym
        return date(year, month, min(base.day, 28))
    if installment_number > 1 and purchase_date is not None:
        return add_months(purchase_date, installment_number - 1)
    return base


def parse_amount_cents(raw: str) -> int | None:
    cleaned = (
        raw.replace("R$", "")
        .replace("r$", "")
        .replace("\u00a0", "")
        .replace(" ", "")
        .strip()
    )
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            normalized = cleaned.replace(".", "").replace(",", ".")
        else:
            normalized = cleaned.replace(",", "")
    elif "," in cleaned:
        normalized = cleaned.replace(",", ".")
    else:
        normalized = cleaned
    try:
        val = float(normalized)
    except ValueError:
        return None
    return abs(round(val * 100))


def parse_installments(raw_num: str, raw_total: str) -> tuple[int, int]:
    if "/" in raw_num:
        parts = raw_num.split("/")
        n_str = "".join(ch for ch in parts[0] if ch.isdigit())
        t_str = "".join(ch for ch in parts[1] if ch.isdigit()) if len(parts) > 1 else ""
        if n_str and t_str:
            n_val, t_val = int(n_str), int(t_str)
            if n_val > t_val:
                n_val, t_val = t_val, n_val
            t = max(1, min(48, t_val))
            n = max(1, min(t, n_val))
            return n, t

    raw_t = _parse_int(raw_total)
    raw_n = _parse_int(raw_num)
    # Se as colunas Parcelas (G) e Nº Parcela (H) vierem invertidas (ex.: G=1, H=2 -> 1/2)
    if raw_t is not None and raw_n is not None and raw_n > raw_t:
        raw_t, raw_n = raw_n, raw_t
    total = max(1, min(48, raw_t or raw_n or 1))
    num = max(1, min(total, raw_n or 1))
    return num, total


def _parse_int(raw: str) -> int | None:
    t = raw.strip().lower().replace("x", "")
    if not t:
        return None
    try:
        return round(float(t.replace(",", ".")))
    except ValueError:
        digits = "".join(ch for ch in t if ch.isdigit())
        return int(digits) if digits else None


def parse_date_flexible(raw: str) -> date | None:
    if not raw:
        return None
    try:
        serial = float(raw.replace(",", "."))
        if 20_000.0 <= serial <= 80_000.0:
            return date(1899, 12, 30) + timedelta(days=int(serial))
    except ValueError:
        pass

    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d"):
        try:
            return datetime.strptime(raw.strip(), fmt).date()
        except ValueError:
            continue
    return None


def parse_year_month_flexible(raw: str) -> tuple[int, int] | None:
    if not raw:
        return None
    try:
        serial = float(raw.replace(",", "."))
        if 20_000.0 <= serial <= 80_000.0:
            d = date(1899, 12, 30) + timedelta(days=int(serial))
            return d.year, d.month
    except ValueError:
        pass

    cleaned = raw.strip().lower()
    m = re.match(r"^(\d{1,2})[/\-](\d{2,4})$", cleaned)
    if m:
        month = int(m.group(1))
        year = int(m.group(2))
        if year < 100:
            year += 2000
        if 1 <= month <= 12:
            return year, month

    m = re.match(r"^(\d{4})[/\-](\d{1,2})$", cleaned)
    if m:
        year = int(m.group(1))
        month = int(m.group(2))
        if 1 <= month <= 12:
            return year, month

    norm = normalize_merchant_key(cleaned)
    m = re.search(r"([a-z]{3,})[\s/\-]+(\d{2,4})", norm)
    if m:
        prefix = m.group(1)[:3]
        year = int(m.group(2))
        if year < 100:
            year += 2000
        if prefix in MONTH_MAP:
            return year, MONTH_MAP[prefix]

    d = parse_date_flexible(raw)
    if d is not None:
        return d.year, d.month
    return None


def map_category(raw: str) -> str:
    return canonical_category(raw)


def map_payment_method(raw_method: str, raw_card: str, total_installments: int) -> str:
    return canonical_payment_method(raw_method, raw_card, total_installments)


# ==================== LEITOR .XLSX NATIVO E SEGURO ====================


def _read_bounded(stream: io.BufferedIOBase, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(8192)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ValueError(f"Arquivo excede o limite de segurança de {max_bytes // (1024 * 1024)} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


def _safe_xml_root(xml_bytes: bytes) -> ET.Element:
    # Bloqueio explícito contra DOCTYPE/entidades externas (XXE / Billion Laughs)
    if b"<!DOCTYPE" in xml_bytes[:4096].upper() or b"<!ENTITY" in xml_bytes[:4096].upper():
        raise ValueError("Conteúdo XML inválido (DOCTYPE/ENTITY não permitido).")
    return ET.fromstring(xml_bytes)


def _strip_ns(tag: str) -> str:
    return tag.split("}", 1)[-1]


def _col_ref_to_idx(ref: str) -> int:
    m = CELL_COL_RE.match(ref.upper())
    if not m:
        return 0
    idx = 0
    for ch in m.group(1):
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _find_preferred_sheet_entry(zf: zipfile.ZipFile) -> str | None:
    """Resolve a aba 'Lançamentos' via workbook.xml + rels quando existir em planilhas multi-aba."""
    names_lower = {info.filename.lower(): info.filename for info in zf.infolist()}
    wb_key = names_lower.get("xl/workbook.xml")
    rels_key = names_lower.get("xl/_rels/workbook.xml.rels")
    if not wb_key or not rels_key:
        return None
    try:
        with zf.open(wb_key, "r") as f:
            wb_root = _safe_xml_root(_read_bounded(f, MAX_XML_ENTRY_BYTES))
        with zf.open(rels_key, "r") as f:
            rels_root = _safe_xml_root(_read_bounded(f, MAX_XML_ENTRY_BYTES))
    except Exception:
        return None

    rel_targets: dict[str, str] = {}
    for elem in rels_root.iter():
        if _strip_ns(elem.tag) == "Relationship":
            rid = elem.attrib.get("Id", "")
            target = elem.attrib.get("Target", "").lstrip("/")
            if rid and target:
                if not target.lower().startswith("xl/"):
                    target = f"xl/{target}"
                rel_targets[rid] = target

    for elem in wb_root.iter():
        if _strip_ns(elem.tag) != "sheet":
            continue
        sheet_name = normalize_merchant_key(elem.attrib.get("name", ""))
        if sheet_name == "lancamentos" or "lancamento" in sheet_name:
            rid = next(
                (v for k, v in elem.attrib.items() if k == "id" or k.endswith("}id")),
                "",
            )
            target = rel_targets.get(rid, "")
            if target and target.lower() in names_lower:
                return names_lower[target.lower()]
    return None


def _parse_xlsx_rows(raw_bytes: bytes) -> list[list[str]]:
    shared_xml: bytes | None = None
    preferred_sheet_xml: bytes | None = None
    sheet1_xml: bytes | None = None
    fallback_sheet_xml: bytes | None = None

    with zipfile.ZipFile(io.BytesIO(raw_bytes), "r") as zf:
        preferred_name = _find_preferred_sheet_entry(zf)
        for info in zf.infolist():
            name = info.filename.lower()
            if name == "xl/sharedstrings.xml":
                with zf.open(info, "r") as f:
                    shared_xml = _read_bounded(f, MAX_XML_ENTRY_BYTES)
            elif preferred_name and info.filename == preferred_name:
                with zf.open(info, "r") as f:
                    preferred_sheet_xml = _read_bounded(f, MAX_XML_ENTRY_BYTES)
            elif name == "xl/worksheets/sheet1.xml":
                with zf.open(info, "r") as f:
                    sheet1_xml = _read_bounded(f, MAX_XML_ENTRY_BYTES)
            elif name.startswith("xl/worksheets/sheet") and name.endswith(".xml") and fallback_sheet_xml is None:
                with zf.open(info, "r") as f:
                    fallback_sheet_xml = _read_bounded(f, MAX_XML_ENTRY_BYTES)

    sheet_bytes = preferred_sheet_xml or sheet1_xml or fallback_sheet_xml
    if not sheet_bytes:
        raise ValueError("Nenhuma aba encontrada no arquivo .xlsx.")

    shared_strings: list[str] = []
    if shared_xml:
        root_ss = _safe_xml_root(shared_xml)
        for elem in root_ss:
            if _strip_ns(elem.tag) == "si":
                parts = [sub.text or "" for sub in elem.iter() if _strip_ns(sub.tag) == "t"]
                shared_strings.append("".join(parts))

    root_sheet = _safe_xml_root(sheet_bytes)
    rows: list[list[str]] = []
    for elem in root_sheet.iter():
        if _strip_ns(elem.tag) != "row":
            continue
        if len(rows) >= MAX_ROWS + 10:
            break
        cells_map: dict[int, str] = {}
        next_col = 0
        for c_elem in elem:
            if _strip_ns(c_elem.tag) != "c":
                continue
            ref = c_elem.attrib.get("r", "")
            col_idx = _col_ref_to_idx(ref) if ref else next_col
            next_col = col_idx + 1
            cell_type = c_elem.attrib.get("t", "")

            value = ""
            if cell_type == "inlineStr":
                parts = [sub.text or "" for sub in c_elem.iter() if _strip_ns(sub.tag) == "t"]
                value = "".join(parts)
            else:
                v_elem = next((sub for sub in c_elem if _strip_ns(sub.tag) == "v"), None)
                if v_elem is not None and v_elem.text is not None:
                    raw_v = v_elem.text
                    if cell_type == "s":
                        try:
                            value = shared_strings[int(raw_v)]
                        except (ValueError, IndexError):
                            value = ""
                    elif cell_type == "b":
                        value = "true" if raw_v == "1" else "false"
                    else:
                        value = raw_v
            cells_map[col_idx] = value

        if cells_map:
            max_c = max(cells_map.keys())
            rows.append([cells_map.get(i, "") for i in range(max_c + 1)])

    return rows


def _parse_delimited_rows(raw_bytes: bytes) -> list[list[str]]:
    if len(raw_bytes) > MAX_CSV_BYTES:
        raise ValueError("Arquivo CSV excede o limite de segurança de 10 MB.")
    try:
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw_bytes.decode("latin-1", errors="replace")

    lines = [line for line in text.splitlines() if line.strip()][: MAX_ROWS + 10]
    if not lines:
        return []

    first = lines[0]
    if first.count("\t") >= 2:
        delim = "\t"
    elif first.count(";") >= 2:
        delim = ";"
    else:
        delim = ","

    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter=delim)
    return [row for row in reader]
