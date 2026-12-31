from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from app.models import DocumentType, ExtractedField, InvoiceData, LineItem

MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

# Matches currency amounts like £1,240.00, 1240.00, -45.00, (45.00)
MONEY_TOKEN_RE = re.compile(r"(?:[£$€]|GBP|USD|EUR)?\s*\(?-?\d{1,3}(?:,\d{3})*\.\d{2}\)?|(?:[£$€]|GBP|USD|EUR)\s*-?\d+(?:,\d{3})*(?:\.\d{2})?")
STRICT_MONEY_RE = re.compile(r"^[£$€]?\s*\(?-?\d{1,3}(?:,\d{3})*\.\d{2}\)?$")


def _normalize_ocr_text(text: str) -> str:
    # Keep line structure, normalize weird unicode quotes/dashes/spaces
    t = text.replace("\u00a0", " ").replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    t = t.replace("£", "£").replace("Â£", "£")
    return t


def _clean_money_str(raw: str) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip()
    neg = bool(re.search(r"^\(.*\)$|^-|^[£$€]\s*-", s))
    # Fix OCR mistaking O for 0 inside decimal numbers
    s = re.sub(r"(?<=\d)[Oo](?=[\d.,]|$)", "0", s)
    s = re.sub(r"[^0-9.,]", "", s)
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 2 and len(parts) == 2:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        val = float(s)
        if neg:
            val = -val
        return f"{val:.2f}"
    except ValueError:
        return None


def _extract_last_money(line: str) -> Optional[tuple[str, str]]:
    """Return (normalized_money_str, raw_token) for the rightmost monetary amount in a line."""
    # Prefer decimals .XX so we don't accidentally grab invoice numbers or years
    dec_matches = list(re.finditer(r"(?:[£$€]\s*)?\(?-?\d{1,3}(?:,\d{3})*\.\d{2}\)?|(?:[£$€]\s*)?\(?-?\d+\.\d{2}\)?", line))
    if dec_matches:
        m = dec_matches[-1]
        cleaned = _clean_money_str(m.group(0))
        if cleaned is not None:
            return cleaned, m.group(0).strip()
    # Fallback: currency-prefixed integer amount
    cur_matches = list(re.finditer(r"[£$€]\s*-?\d{1,3}(?:,\d{3})*", line))
    if cur_matches:
        m = cur_matches[-1]
        cleaned = _clean_money_str(m.group(0))
        if cleaned is not None:
            return cleaned, m.group(0).strip()
    return None


def _parse_date_to_iso(raw: str) -> Optional[str]:
    if not raw:
        return None
    s = raw.strip().rstrip(".,;")
    # Fix common OCR confusion
    s = re.sub(r"\s+", " ", s)

    # ISO: YYYY-MM-DD
    m = re.search(r"\b(\d{4})[-/](\d{1,2})[-/](\d{1,2})\b", s)
    if m:
        try:
            d = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
            return d.strftime("%Y-%m-%d")
        except ValueError:
            pass

    # Numeric UK-first: DD/MM/YYYY or DD-MM-YY
    m = re.search(r"\b(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\b", s)
    if m:
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if year < 100:
            year += 2000
        # If month > 12 and day <= 12, swap (US MM/DD/YYYY)
        if month > 12 and day <= 12:
            day, month = month, day
        try:
            d = datetime(year, month, day)
            return d.strftime("%Y-%m-%d")
        except ValueError:
            pass

    # Text month: 18 Nov 2026 or 18th November 2026
    m = re.search(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3,9})[.,]?\s+(\d{4})\b", s)
    if m:
        day = int(m.group(1))
        mon = MONTH_MAP.get(m.group(2).lower())
        year = int(m.group(3))
        if mon:
            try:
                return datetime(year, mon, day).strftime("%Y-%m-%d")
            except ValueError:
                pass

    # US text month: November 18, 2026
    m = re.search(r"\b([A-Za-z]{3,9})[.,]?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b", s)
    if m:
        mon = MONTH_MAP.get(m.group(1).lower())
        day = int(m.group(2))
        year = int(m.group(3))
        if mon:
            try:
                return datetime(year, mon, day).strftime("%Y-%m-%d")
            except ValueError:
                pass

    return None


def _extract_raw_date_token(text: str) -> Optional[str]:
    patterns = [
        r"\b\d{4}[-/]\d{1,2}[-/]\d{1,2}\b",
        r"\b\d{1,2}[/.\-]\d{1,2}[/.\-]\d{2,4}\b",
        r"\b\d{1,2}(?:st|nd|rd|th)?\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*[.,]?\s+\d{4}\b",
        r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*[.,]?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}\b",
    ]
    for pat in patterns:
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            return m.group(0)
    return None


def _detect_doc_type(text: str) -> DocumentType:
    head = "\n".join(text.splitlines()[:25]).lower()
    if re.search(r"\bcredit\s+note\b|\bcredit\s+memo\b", head):
        return DocumentType.CREDIT_NOTE
    if re.search(r"\bstatement\s+of\s+account\b|\baccount\s+statement\b|\bmonthly\s+statement\b", head):
        return DocumentType.STATEMENT
    if re.search(r"\binvoice\b|\bvat\s+invoice\b|\btax\s+invoice\b|\bamount\s+due\b", text.lower()):
        return DocumentType.INVOICE
    return DocumentType.UNKNOWN


def _detect_currency(text: str) -> ExtractedField:
    if "£" in text or re.search(r"\bGBP\b", text, re.IGNORECASE):
        return ExtractedField(value="GBP", confidence=0.95, source="text", evidence="£ / GBP detected")
    if "€" in text or re.search(r"\bEUR\b", text, re.IGNORECASE):
        return ExtractedField(value="EUR", confidence=0.93, source="text", evidence="€ / EUR detected")
    if "$" in text or re.search(r"\bUSD\b", text, re.IGNORECASE):
        return ExtractedField(value="USD", confidence=0.92, source="text", evidence="$ / USD detected")
    return ExtractedField(value="GBP", confidence=0.55, source="default", evidence="No currency symbol found; defaulted to GBP")


def _conf(base: float, doc_conf: float) -> float:
    return round(max(0.15, min(0.99, base * (0.45 + 0.55 * doc_conf))), 3)


def _extract_vendor(lines: list[str], source_method: str, doc_conf: float) -> ExtractedField:
    skip_re = re.compile(
        r"^(tax\s+invoice|vat\s+invoice|invoice|credit\s+note|statement|remittance|bill\s+to|invoice\s+to|to:|from:|supplier:|page\s+\d|date:|due\s+date|po\s+|purchase\s+order|tel|phone|email|www\.|http|vat\s+reg|company\s+reg|reg\s+no|accounts\s+payable|city\s+council|oakridge|civic\s+centre|council\s+house|\d+\s+[a-z]+\s+(road|street|lane|way|ave|avenue|drive|close))",
        re.IGNORECASE,
    )
    company_hint = re.compile(r"\b(ltd|limited|plc|llp|inc|corp|co\.?|company|services|solutions|maintenance|grounds|signage|print|group|contractors|engineering|supplies)\b", re.IGNORECASE)

    # First check explicit "From:" / "Supplier:" / "Vendor:"
    for i, line in enumerate(lines[:20]):
        m = re.match(r"^(?:supplier|vendor|from)\s*[:\-]\s*(.+)$", line, re.IGNORECASE)
        if m and len(m.group(1).strip()) >= 3:
            val = m.group(1).strip()
            if "council" not in val.lower():
                return ExtractedField(value=val, confidence=_conf(0.93, doc_conf), source=source_method, evidence=line)

    # Score top lines
    best_line = None
    best_score = -1.0
    for idx, line in enumerate(lines[:14]):
        s = line.strip()
        if len(s) < 3 or len(s) > 70:
            continue
        if skip_re.search(s):
            continue
        if re.search(r"^\d[\d\s\-/()]+$", s):
            continue
        if "@" in s or "council" in s.lower() or "accounts payable" in s.lower():
            continue
        # Remove trailing invoice keywords if merged onto same OCR line e.g. "Thames Valley Grounds Ltd INVOICE"
        cleaned = re.sub(r"\s+(?:TAX\s+|VAT\s+)?(?:INVOICE|CREDIT\s+NOTE|STATEMENT).*$", "", s, flags=re.IGNORECASE).strip()
        cleaned = cleaned.strip(" |:-•")
        if len(cleaned) < 3:
            continue
        # Skip pure address/postcode
        if re.search(r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b", cleaned):
            continue
        score = 1.0 - idx * 0.06
        if company_hint.search(cleaned):
            score += 0.65
        if cleaned[0].isalpha():
            score += 0.15
        if sum(ch.isdigit() for ch in cleaned) > 3:
            score -= 0.4
        if score > best_score:
            best_score = score
            best_line = (cleaned, s)

    if best_line:
        val, ev = best_line
        base = 0.89 if company_hint.search(val) else 0.71
        return ExtractedField(value=val, confidence=_conf(base, doc_conf), source=source_method, evidence=ev)

    return ExtractedField(value=None, confidence=0.0, source="not_found")


def _extract_invoice_number(lines: list[str], source_method: str, doc_conf: float) -> ExtractedField:
    # Handle OCR variants like "lnvoice No", "Inv0ice No", "Invoice Number", "Inv #", "Credit Note No"
    label_re = re.compile(
        r"(?:(?:tax\s+|vat\s+)?(?:[il1]nv[o0][il1]ce|inv)\s*(?:no\.?|number|num|ref|#)|credit\s+note\s*(?:no\.?|number|#)|document\s*(?:no\.?|#))\s*[:\-;.\s]*[\"'“”‘’`*_~|]*([A-Z0-9][A-Z0-9\-/]{2,28})",
        re.IGNORECASE,
    )
    bad_tokens = {"DATE", "DUE", "TOTAL", "PAGE", "NUMBER", "FROM", "AMOUNT", "ORDER", "TERMS", "DETAILS", "SUMMARY"}

    for i, line in enumerate(lines):
        m = label_re.search(line)
        if m:
            cand = m.group(1).strip().strip(".,;:")
            if cand.upper() not in bad_tokens and any(c.isdigit() for c in cand):
                return ExtractedField(value=cand, confidence=_conf(0.95, doc_conf), source=source_method, evidence=line, raw_value=cand)

        # Label on one line, value on next line
        if re.match(r"^(?:invoice\s*(?:no\.?|number|#)|credit\s+note\s*(?:no\.?|#))\s*[:\-]?\s*$", line, re.IGNORECASE):
            if i + 1 < len(lines):
                nxt = lines[i + 1].strip().split()[0].strip(".,;:")
                if nxt and nxt.upper() not in bad_tokens and any(c.isdigit() for c in nxt):
                    return ExtractedField(value=nxt, confidence=_conf(0.84, doc_conf), source=source_method, evidence=f"{line} {nxt}", raw_value=nxt)

    return ExtractedField(value=None, confidence=0.0, source="not_found")


def _extract_po_number(lines: list[str], source_method: str, doc_conf: float) -> ExtractedField:
    po_re = re.compile(
        r"(?:purchase\s+order(?:\s*(?:no\.?|number|ref|#))?|p\.?o\.?\s*(?:no\.?|number|ref|#)|your\s+order(?:\s*(?:no\.?|ref))?|order\s*(?:no\.?|ref))\s*[:\-]?\s*([A-Z0-9][A-Z0-9\-/]{3,28})",
        re.IGNORECASE,
    )
    bad = {"DATE", "TOTAL", "NONE", "N/A", "NA", "NUMBER", "TBD", "PENDING"}
    for line in lines:
        m = po_re.search(line)
        if m:
            cand = m.group(1).strip().strip(".,;:")
            if cand.upper() not in bad and any(c.isdigit() for c in cand):
                return ExtractedField(value=cand, confidence=_conf(0.93, doc_conf), source=source_method, evidence=line, raw_value=cand)
    return ExtractedField(value=None, confidence=0.0, source="not_found")


def _extract_dates(lines: list[str], source_method: str, doc_conf: float) -> tuple[ExtractedField, ExtractedField, ExtractedField]:
    inv_date = ExtractedField(value=None, confidence=0.0, source="not_found")
    due_date = ExtractedField(value=None, confidence=0.0, source="not_found")
    terms = ExtractedField(value=None, confidence=0.0, source="not_found")

    inv_label_re = re.compile(r"(?:invoice\s*date|inv\.?\s*date|tax\s*point|date\s+of\s+issue|credit\s*date|^date\b)", re.IGNORECASE)
    due_label_re = re.compile(r"(?:due\s*date|payment\s*due|pay\s*by|payable\s*by)", re.IGNORECASE)
    terms_re = re.compile(r"\b(?:payment\s+terms\s*[:\-]?\s*)?(net\s*\d{1,3}|due\s+on\s+receipt|\d{1,3}\s+days(?:\s+from\s+invoice)?)\b", re.IGNORECASE)

    for i, line in enumerate(lines):
        if due_date.value is None and due_label_re.search(line):
            tok = _extract_raw_date_token(line)
            if not tok and i + 1 < len(lines):
                tok = _extract_raw_date_token(lines[i + 1])
            if tok:
                iso = _parse_date_to_iso(tok)
                if iso:
                    due_date = ExtractedField(value=iso, confidence=_conf(0.93, doc_conf), source=source_method, evidence=line, raw_value=tok)
                    continue

        if inv_date.value is None and inv_label_re.search(line) and not due_label_re.search(line):
            tok = _extract_raw_date_token(line)
            if not tok and i + 1 < len(lines):
                tok = _extract_raw_date_token(lines[i + 1])
            if tok:
                iso = _parse_date_to_iso(tok)
                if iso:
                    inv_date = ExtractedField(value=iso, confidence=_conf(0.93, doc_conf), source=source_method, evidence=line, raw_value=tok)

        if terms.value is None:
            tm = terms_re.search(line)
            if tm:
                terms = ExtractedField(value=tm.group(1).strip(), confidence=_conf(0.88, doc_conf), source=source_method, evidence=line)

    # Fallback: pick earliest date in top 25 lines if invoice date still missing
    if inv_date.value is None:
        for line in lines[:25]:
            if due_label_re.search(line):
                continue
            tok = _extract_raw_date_token(line)
            if tok:
                iso = _parse_date_to_iso(tok)
                if iso:
                    inv_date = ExtractedField(value=iso, confidence=_conf(0.70, doc_conf), source=source_method, evidence=line, raw_value=tok)
                    break

    return inv_date, due_date, terms


def _extract_vat_and_bank(lines: list[str], full_text: str, source_method: str, doc_conf: float) -> tuple[ExtractedField, ExtractedField, ExtractedField, ExtractedField]:
    vat = ExtractedField(value=None, confidence=0.0, source="not_found")
    sort_code = ExtractedField(value=None, confidence=0.0, source="not_found")
    acct_no = ExtractedField(value=None, confidence=0.0, source="not_found")
    iban = ExtractedField(value=None, confidence=0.0, source="not_found")

    vat_re = re.compile(r"(?:vat\s*(?:reg(?:istration)?\.?\s*(?:no\.?|number)?|no\.?|number|id)?|tax\s*id)\s*[:\-]?\s*(GB\s*\d{3}\s*\d{4}\s*\d{2}|\d{9}|[A-Z]{2}\s*[A-Z0-9]{8,12})", re.IGNORECASE)
    sort_re = re.compile(r"(?:sort\s*code)\s*[:\-]?\s*(\d{2}[\-\s]\d{2}[\-\s]\d{2})", re.IGNORECASE)
    acct_re = re.compile(r"(?:account\s*(?:no\.?|number|#)|acc\.?\s*(?:no\.?|#)|a/c)\s*[:\-]?\s*(\d{8})\b", re.IGNORECASE)
    iban_re = re.compile(r"\b([A-Z]{2}\d{2}[A-Z0-9]{4}\d{7}[A-Z0-9]{0,16})\b")

    for line in lines:
        if vat.value is None:
            m = vat_re.search(line)
            if m and "council" not in line.lower():
                val = re.sub(r"\s+", " ", m.group(1).strip().upper())
                vat = ExtractedField(value=val, confidence=_conf(0.92, doc_conf), source=source_method, evidence=line)

        if sort_code.value is None:
            m = sort_re.search(line)
            if m:
                val = re.sub(r"[\s\-]+", "-", m.group(1).strip())
                sort_code = ExtractedField(value=val, confidence=_conf(0.94, doc_conf), source=source_method, evidence=line)

        if acct_no.value is None:
            m = acct_re.search(line)
            if m:
                acct_no = ExtractedField(value=m.group(1).strip(), confidence=_conf(0.94, doc_conf), source=source_method, evidence=line)

        if iban.value is None and "iban" in line.lower():
            m = iban_re.search(line.replace(" ", ""))
            if m:
                iban = ExtractedField(value=m.group(1).strip().upper(), confidence=_conf(0.93, doc_conf), source=source_method, evidence=line)

    # Also allow standalone sort code + 8-digit account pattern if explicitly labeled "Bank" nearby
    if sort_code.value is None:
        m = re.search(r"\b(\d{2}-\d{2}-\d{2})\b", full_text)
        if m:
            sort_code = ExtractedField(value=m.group(1), confidence=_conf(0.76, doc_conf), source=source_method, evidence=m.group(0))

    return vat, sort_code, acct_no, iban


def _extract_totals(lines: list[str], source_method: str, doc_conf: float) -> tuple[ExtractedField, ExtractedField, ExtractedField, ExtractedField, ExtractedField]:
    subtotal = ExtractedField(value=None, confidence=0.0, source="not_found")
    tax_rate = ExtractedField(value=None, confidence=0.0, source="not_found")
    tax_amount = ExtractedField(value=None, confidence=0.0, source="not_found")
    discount = ExtractedField(value=None, confidence=0.0, source="not_found")
    total = ExtractedField(value=None, confidence=0.0, source="not_found")

    subtotal_re = re.compile(r"\b(sub[\s\-]?total|net\s+total|total\s+excl\.?\s*(?:vat|tax)|net\s+amount|total\s+net)\b", re.IGNORECASE)
    tax_re = re.compile(r"\b(vat|gst|sales\s+tax|tax\s+amount|tax)\b", re.IGNORECASE)
    discount_re = re.compile(r"\b(discount|less\s+discount|rebate)\b", re.IGNORECASE)
    total_strong_re = re.compile(r"\b(grand\s+total|total\s+due|amount\s+due|balance\s+due|total\s+payable|invoice\s+total|total\s+incl\.?\s*(?:vat|tax)|total\s*\(gbp\)|total\s*\(usd\)|total\s*\(eur\)|credit\s+total|total\s+credit)\b", re.IGNORECASE)
    total_generic_re = re.compile(r"(?:^|\s)total\s*[:£$€\d]", re.IGNORECASE)

    # Scan from bottom up so summary block takes precedence over table header "Line Total"
    for line in reversed(lines):
        low = line.lower()
        # Skip table headers
        if "description" in low and "qty" in low:
            continue
        if "vat reg" in low or "vat no" in low or "vat number" in low or "tax id" in low or "tax point" in low or "tax invoice" in low or "vat invoice" in low:
            continue

        money = _extract_last_money(line)
        if not money:
            continue
        val, raw = money

        if total.value is None and total_strong_re.search(line) and not subtotal_re.search(line):
            total = ExtractedField(value=val, confidence=_conf(0.95, doc_conf), source=source_method, evidence=line, raw_value=raw)
            continue

        if subtotal.value is None and subtotal_re.search(line):
            subtotal = ExtractedField(value=val, confidence=_conf(0.94, doc_conf), source=source_method, evidence=line, raw_value=raw)
            continue

        if discount.value is None and discount_re.search(line):
            # store positive magnitude for discount
            try:
                discount_val = abs(float(val))
                discount = ExtractedField(value=f"{discount_val:.2f}", confidence=_conf(0.90, doc_conf), source=source_method, evidence=line, raw_value=raw)
            except ValueError:
                pass
            continue

        if tax_amount.value is None and tax_re.search(line) and "excl" not in low and "incl" not in low and "total" not in low:
            tax_amount = ExtractedField(value=val, confidence=_conf(0.92, doc_conf), source=source_method, evidence=line, raw_value=raw)
            rm = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", line)
            if rm and tax_rate.value is None:
                tax_rate = ExtractedField(value=f"{rm.group(1)}%", confidence=_conf(0.92, doc_conf), source=source_method, evidence=line)
            continue

        if total.value is None and total_generic_re.search(line) and not subtotal_re.search(line) and "line total" not in low:
            total = ExtractedField(value=val, confidence=_conf(0.86, doc_conf), source=source_method, evidence=line, raw_value=raw)

    return subtotal, tax_rate, tax_amount, discount, total


def _parse_tables_for_line_items(tables: list[list[list[Optional[str]]]], doc_conf: float) -> list[LineItem]:
    items: list[LineItem] = []
    idx = 1
    skip_desc = re.compile(r"^(description|item|service|details|qty|quantity|sub[\s\-]?total|total|vat|tax|grand total|amount due|balance due|net total|discount|payment|bank)", re.IGNORECASE)

    for table in tables:
        if not table or len(table) < 2:
            continue
        header_row = [((c or "").strip().lower()) for c in table[0]]
        joined_header = " ".join(header_row)
        if not any(k in joined_header for k in ("description", "item", "service", "qty", "quantity", "amount", "total", "price", "rate")):
            continue

        # Identify column roles
        col_desc = col_qty = col_unit = col_total = None
        for i, h in enumerate(header_row):
            if col_desc is None and any(k in h for k in ("desc", "item", "service", "detail", "work", "product")):
                col_desc = i
            elif col_qty is None and any(k in h for k in ("qty", "quantity", "hours", "hrs", "units")):
                col_qty = i
            elif col_unit is None and any(k in h for k in ("unit", "rate", "price")):
                col_unit = i
            elif any(k in h for k in ("amount", "total", "net", "value", "cost")):
                col_total = i

        for row in table[1:]:
            cells = [re.sub(r"\s+", " ", (c or "").strip()) for c in row]
            if not any(cells):
                continue
            desc = cells[col_desc] if (col_desc is not None and col_desc < len(cells)) else cells[0]
            if not desc or skip_desc.search(desc):
                continue

            def _to_float(val: Optional[str]) -> Optional[float]:
                if not val:
                    return None
                cleaned = _clean_money_str(val)
                if cleaned is not None:
                    try:
                        return float(cleaned)
                    except ValueError:
                        return None
                m = re.search(r"-?\d+(?:\.\d+)?", val.replace(",", ""))
                return float(m.group(0)) if m else None

            qty = _to_float(cells[col_qty]) if (col_qty is not None and col_qty < len(cells)) else None
            unit_p = _to_float(cells[col_unit]) if (col_unit is not None and col_unit < len(cells)) else None
            line_t = _to_float(cells[col_total]) if (col_total is not None and col_total < len(cells)) else None

            if line_t is None:
                continue
            items.append(
                LineItem(
                    id=idx,
                    description=desc,
                    quantity=qty,
                    unit_price=unit_p,
                    line_total=line_t,
                    confidence=_conf(0.93, doc_conf),
                    evidence=" | ".join(c for c in cells if c),
                )
            )
            idx += 1

    return items


def _parse_text_line_items(lines: list[str], doc_conf: float) -> list[LineItem]:
    items: list[LineItem] = []
    skip_re = re.compile(
        r"\b(sub[\s\-]?total|net\s+total|grand\s+total|total\s+due|amount\s+due|balance\s+due|invoice\s+total|credit\s+total|total\s+credit|vat\s+@|vat\s*\(|sales\s+tax|gst|discount|sort\s+code|account\s+no|iban|invoice\s+no|invoice\s+date|due\s+date|po\s+number|purchase\s+order|bill\s+to|payment\s+terms|thank\s+you|page\s+\d)\b",
        re.IGNORECASE,
    )
    header_re = re.compile(r"\b(description|service|item)\b.*\b(amount|total|price|rate|qty|quantity)\b", re.IGNORECASE)

    # Pattern 1: "Description  QTY  UNIT_PRICE  LINE_TOTAL"
    row_3num = re.compile(
        r"^(.{4,95}?)\s+(\d+(?:\.\d{1,2})?)\s+(?:hrs?|hours?|days?|units?|ea|x)?\s*[£$€]?\s*(\d{1,3}(?:,\d{3})*\.\d{2})\s+[£$€]?\s*(\(?-?\d{1,3}(?:,\d{3})*\.\d{2}\)?)$",
        re.IGNORECASE,
    )
    # Pattern 2: "Description  LINE_TOTAL"
    row_1num = re.compile(
        r"^([A-Za-z][^\n]{5,90}?)\s+[£$€]\s*(\(?-?\d{1,3}(?:,\d{3})*\.\d{2}\)?)$"
    )

    in_table = False
    idx = 1
    for line in lines:
        s = line.strip()
        if not s:
            continue
        if header_re.search(s):
            in_table = True
            continue
        if skip_re.search(s):
            if in_table and re.search(r"\b(sub[\s\-]?total|net\s+total|grand\s+total|total\s+due|amount\s+due|balance\s+due|vat)\b", s, re.IGNORECASE):
                # don't immediately break in case of multi-page table header later
                continue
            continue

        # Skip generic "Total  £1,234.00"
        if re.match(r"^total\b", s, re.IGNORECASE):
            continue

        m3 = row_3num.match(s)
        if m3:
            desc = m3.group(1).strip(" |:-")
            if len(desc) < 3 or re.search(r"^\d{2}[-/]\d{2}", desc):
                continue
            qty = float(m3.group(2))
            unit_p = float(_clean_money_str(m3.group(3)) or 0)
            line_t = float(_clean_money_str(m3.group(4)) or 0)
            items.append(
                LineItem(
                    id=idx,
                    description=desc,
                    quantity=qty,
                    unit_price=unit_p,
                    line_total=line_t,
                    confidence=_conf(0.89 if in_table else 0.78, doc_conf),
                    evidence=s,
                )
            )
            idx += 1
            continue

        if in_table:
            m1 = row_1num.match(s)
            if m1:
                desc = m1.group(1).strip(" |:-")
                line_t = float(_clean_money_str(m1.group(2)) or 0)
                items.append(
                    LineItem(
                        id=idx,
                        description=desc,
                        quantity=1.0,
                        unit_price=line_t,
                        line_total=line_t,
                        confidence=_conf(0.76, doc_conf),
                        evidence=s,
                    )
                )
                idx += 1

    return items


def parse_invoice_text(
    raw_text: str,
    tables: Optional[list[list[list[Optional[str]]]]] = None,
    source_method: str = "pdf_text",
    avg_confidence: float = 0.95,
) -> InvoiceData:
    text = _normalize_ocr_text(raw_text)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]

    doc_type = _detect_doc_type(text)
    currency = _detect_currency(text)
    vendor = _extract_vendor(lines, source_method, avg_confidence)
    inv_no = _extract_invoice_number(lines, source_method, avg_confidence)
    po_no = _extract_po_number(lines, source_method, avg_confidence)
    inv_date, due_date, terms = _extract_dates(lines, source_method, avg_confidence)
    vat, sort_code, acct_no, iban = _extract_vat_and_bank(lines, text, source_method, avg_confidence)
    subtotal, tax_rate, tax_amount, discount, total = _extract_totals(lines, source_method, avg_confidence)

    line_items: list[LineItem] = []
    if tables:
        line_items = _parse_tables_for_line_items(tables, avg_confidence)
    if not line_items:
        line_items = _parse_text_line_items(lines, avg_confidence)

    # Cross-fill: if tax rate not explicitly extracted but subtotal & tax are valid
    if tax_rate.value is None and subtotal.value and tax_amount.value:
        try:
            sub = float(subtotal.value)
            tx = float(tax_amount.value)
            if sub > 0 and tx > 0:
                implied = round((tx / sub) * 100, 1)
                if abs(implied - round(implied)) < 0.2:
                    tax_rate = ExtractedField(value=f"{round(implied):d}%", confidence=_conf(0.82, avg_confidence), source="derived", evidence=f"Implied from {tx:.2f} / {sub:.2f}")
        except ValueError:
            pass

    return InvoiceData(
        document_type=doc_type,
        vendor_name=vendor,
        vendor_tax_id=vat,
        invoice_number=inv_no,
        po_number=po_no,
        invoice_date=inv_date,
        due_date=due_date,
        currency=currency,
        subtotal=subtotal,
        tax_rate=tax_rate,
        tax_amount=tax_amount,
        discount=discount,
        total_amount=total,
        bank_sort_code=sort_code,
        bank_account_number=acct_no,
        iban=iban,
        payment_terms=terms,
        line_items=line_items,
    )
