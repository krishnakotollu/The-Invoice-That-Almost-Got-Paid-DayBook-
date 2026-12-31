from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta
from difflib import SequenceMatcher
from typing import Optional

from app.db import list_ledger_invoices, list_suppliers, normalize_invoice_number, normalize_vendor
from app.models import (
    CheckSeverity,
    DocumentType,
    DuplicateMatch,
    InvoiceData,
    SupplierMatch,
    TriageResult,
    TriageStatus,
    ValidationCheck,
)

HIGH_VALUE_THRESHOLD = float(os.getenv("HIGH_VALUE_THRESHOLD", "10000"))
STALE_INVOICE_DAYS = int(os.getenv("STALE_INVOICE_DAYS", "180"))
MAX_FUTURE_DAYS = int(os.getenv("MAX_FUTURE_DAYS", "3"))
ARITHMETIC_TOLERANCE = float(os.getenv("ARITHMETIC_TOLERANCE", "0.05"))


def _parse_money(value: Optional[str]) -> Optional[float]:
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1]
    if s.startswith("-"):
        negative = True
    cleaned = re.sub(r"[^0-9.,]", "", s)
    if not cleaned:
        return None
    # Handle European vs UK/US decimal formatting
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) == 2 and len(parts) == 2:
            cleaned = cleaned.replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    try:
        num = float(cleaned)
        return -num if negative else num
    except ValueError:
        return None


def _parse_iso_date(value: Optional[str]) -> Optional[date]:
    if not value:
        return None
    s = value.strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y", "%d %b %Y", "%d %B %Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _digits_only(s: Optional[str]) -> str:
    return re.sub(r"\D", "", s or "")


def _alnum_upper(s: Optional[str]) -> str:
    return re.sub(r"[^A-Z0-9]", "", (s or "").upper())


def _ocr_normalize_inv_no(s: str) -> str:
    """Collapse common OCR look-alike characters to catch duplicate invoices on noisy scans."""
    s = normalize_invoice_number(s)
    trans = str.maketrans({"o": "0", "i": "1", "l": "1", "s": "5", "b": "8"})
    return s.translate(trans)


def _match_supplier(invoice: InvoiceData) -> Optional[SupplierMatch]:
    vendor_raw = invoice.vendor_name.value or ""
    vendor_norm = normalize_vendor(vendor_raw)
    if not vendor_norm:
        return None

    suppliers = list_suppliers()
    best_score = 0.0
    best_sup = None

    for sup in suppliers:
        candidates = [sup["name_norm"]]
        if sup.get("aliases"):
            for alias in sup["aliases"].split(","):
                an = normalize_vendor(alias)
                if an:
                    candidates.append(an)
        for cand in candidates:
            if not cand:
                continue
            if vendor_norm == cand:
                score = 1.0
            elif cand in vendor_norm or vendor_norm in cand:
                score = 0.92
            else:
                score = SequenceMatcher(None, vendor_norm, cand).ratio()
            if score > best_score:
                best_score = score
                best_sup = sup

    if not best_sup or best_score < 0.72:
        return None

    bank_mismatch = False
    inv_sort = _digits_only(invoice.bank_sort_code.value)
    sup_sort = _digits_only(best_sup.get("sort_code"))
    inv_acct = _digits_only(invoice.bank_account_number.value)
    sup_acct = _digits_only(best_sup.get("account_number"))
    inv_iban = _alnum_upper(invoice.iban.value)
    sup_iban = _alnum_upper(best_sup.get("iban"))

    if inv_sort and sup_sort and inv_sort != sup_sort:
        bank_mismatch = True
    if inv_acct and sup_acct and inv_acct != sup_acct:
        bank_mismatch = True
    if inv_iban and sup_iban and inv_iban != sup_iban:
        bank_mismatch = True

    vat_mismatch = False
    inv_vat = _alnum_upper(invoice.vendor_tax_id.value)
    sup_vat = _alnum_upper(best_sup.get("vat_number"))
    if inv_vat and sup_vat and inv_vat != sup_vat:
        vat_mismatch = True

    return SupplierMatch(
        supplier_id=best_sup["id"],
        name=best_sup["name"],
        vat_number=best_sup.get("vat_number") or None,
        expected_sort_code=best_sup.get("sort_code") or None,
        expected_account_number=best_sup.get("account_number") or None,
        expected_iban=best_sup.get("iban") or None,
        match_score=round(best_score, 3),
        bank_mismatch=bank_mismatch,
        vat_mismatch=vat_mismatch,
    )


def _find_duplicates(invoice: InvoiceData, file_hash: str) -> list[DuplicateMatch]:
    existing = list_ledger_invoices()
    matches: list[DuplicateMatch] = []
    seen_ids: set[int] = set()

    vendor_norm = normalize_vendor(invoice.vendor_name.value)
    inv_no_raw = invoice.invoice_number.value or ""
    inv_no_norm = normalize_invoice_number(inv_no_raw)
    inv_no_ocr = _ocr_normalize_inv_no(inv_no_raw)
    total_val = _parse_money(invoice.total_amount.value)
    inv_date = _parse_iso_date(invoice.invoice_date.value)

    for row in existing:
        # Rejected duplicates shouldn't re-trigger if someone looks up history?
        # Actually, we SHOULD surface prior APPROVED/PAID invoices as hard duplicates, and prior HELD/REJECTED as warning context.
        row_status = (row.get("status") or "").upper()
        if row_status == "REJECTED_DUPLICATE":
            continue

        lid = row["id"]
        row_vendor_norm = row.get("vendor_norm") or normalize_vendor(row.get("vendor_name"))
        row_inv_norm = row.get("invoice_number_norm") or normalize_invoice_number(row.get("invoice_number"))
        row_inv_ocr = _ocr_normalize_inv_no(row.get("invoice_number") or "")
        row_total = row.get("total_amount")
        row_date = _parse_iso_date(row.get("invoice_date"))

        # 1. Exact file hash match (same PDF/scan re-uploaded)
        if file_hash and row.get("file_hash") == file_hash and not file_hash.startswith("seedhash_"):
            matches.append(
                DuplicateMatch(
                    ledger_id=lid,
                    match_type="exact_file_hash",
                    similarity=1.0,
                    vendor_name=row["vendor_name"],
                    invoice_number=row["invoice_number"],
                    invoice_date=row.get("invoice_date") or None,
                    total_amount=row_total,
                    currency=row.get("currency") or "GBP",
                    status=row_status,
                    recorded_at=row["recorded_at"],
                    reason="Identical file (SHA-256 hash) already recorded in the payment ledger.",
                )
            )
            seen_ids.add(lid)
            continue

        vendor_sim = SequenceMatcher(None, vendor_norm, row_vendor_norm).ratio() if (vendor_norm and row_vendor_norm) else 0.0
        same_vendor = vendor_sim >= 0.78 or (vendor_norm and row_vendor_norm and (vendor_norm in row_vendor_norm or row_vendor_norm in vendor_norm))

        # 2. Exact normalized (vendor, invoice_number)
        if same_vendor and inv_no_norm and row_inv_norm and inv_no_norm == row_inv_norm:
            matches.append(
                DuplicateMatch(
                    ledger_id=lid,
                    match_type="exact_invoice_key",
                    similarity=1.0,
                    vendor_name=row["vendor_name"],
                    invoice_number=row["invoice_number"],
                    invoice_date=row.get("invoice_date") or None,
                    total_amount=row_total,
                    currency=row.get("currency") or "GBP",
                    status=row_status,
                    recorded_at=row["recorded_at"],
                    reason=f"Same vendor and invoice number ({row['invoice_number']}) already {row_status.lower()} in ledger.",
                )
            )
            seen_ids.add(lid)
            continue

        # 3. Near-duplicate invoice number (OCR confusions like O/0, I/1, leading zeros, -R1 suffix)
        if same_vendor and inv_no_norm and row_inv_norm:
            ocr_match = inv_no_ocr == row_inv_ocr
            num_sim = SequenceMatcher(None, inv_no_norm, row_inv_norm).ratio()
            strip_copy_a = re.sub(r"(copy|rev|dup|r\d)$", "", inv_no_norm)
            strip_copy_b = re.sub(r"(copy|rev|dup|r\d)$", "", row_inv_norm)
            suffix_match = bool(strip_copy_a and strip_copy_a == strip_copy_b)

            if ocr_match or suffix_match or (num_sim >= 0.85 and len(inv_no_norm) >= 5):
                matches.append(
                    DuplicateMatch(
                        ledger_id=lid,
                        match_type="near_duplicate_number",
                        similarity=round(1.0 if ocr_match else max(num_sim, 0.90), 3),
                        vendor_name=row["vendor_name"],
                        invoice_number=row["invoice_number"],
                        invoice_date=row.get("invoice_date") or None,
                        total_amount=row_total,
                        currency=row.get("currency") or "GBP",
                        status=row_status,
                        recorded_at=row["recorded_at"],
                        reason=(
                            f"Near-duplicate invoice number vs '{row['invoice_number']}' "
                            f"(possible OCR look-alike or re-issue)."
                        ),
                    )
                )
                seen_ids.add(lid)
                continue

        # 4. Same vendor + same total amount + close date (within 21 days)
        if (
            lid not in seen_ids
            and same_vendor
            and total_val is not None
            and row_total is not None
            and abs(total_val - row_total) <= 0.05
        ):
            days_apart = abs((inv_date - row_date).days) if (inv_date and row_date) else None
            if days_apart is None or days_apart <= 21:
                matches.append(
                    DuplicateMatch(
                        ledger_id=lid,
                        match_type="vendor_amount_date",
                        similarity=0.84,
                        vendor_name=row["vendor_name"],
                        invoice_number=row["invoice_number"],
                        invoice_date=row.get("invoice_date") or None,
                        total_amount=row_total,
                        currency=row.get("currency") or "GBP",
                        status=row_status,
                        recorded_at=row["recorded_at"],
                        reason=(
                            f"Same vendor and identical total ({row.get('currency', 'GBP')} {row_total:,.2f})"
                            + (f" within {days_apart} day(s)" if days_apart is not None else "")
                            + f" — previously recorded as {row['invoice_number']} ({row_status})."
                        ),
                    )
                )
                seen_ids.add(lid)

    return matches


def validate_invoice(
    invoice: InvoiceData,
    file_hash: str,
    avg_ocr_confidence: float = 0.95,
    extraction_warnings: Optional[list[str]] = None,
) -> TriageResult:
    checks: list[ValidationCheck] = []
    warnings = extraction_warnings or []
    blocking_reasons: list[str] = []
    review_reasons: list[str] = []

    def add_check(
        code: str,
        category: str,
        label: str,
        severity: CheckSeverity,
        message: str,
        details: Optional[dict] = None,
    ) -> None:
        checks.append(
            ValidationCheck(
                code=code,
                category=category,
                label=label,
                severity=severity,
                message=message,
                details=details or {},
            )
        )
        if severity == CheckSeverity.FAIL:
            blocking_reasons.append(message)
        elif severity == CheckSeverity.WARN:
            review_reasons.append(message)

    # ---- 1. Document type check (Credit note / Statement guard) ----
    total_val = _parse_money(invoice.total_amount.value)
    if invoice.document_type == DocumentType.CREDIT_NOTE or (total_val is not None and total_val < 0):
        add_check(
            "DOC_CREDIT_NOTE",
            "policy",
            "Document type",
            CheckSeverity.FAIL,
            "Appears to be a credit note (or negative total). Do not process as a supplier payment.",
        )
    elif invoice.document_type == DocumentType.STATEMENT:
        add_check(
            "DOC_STATEMENT",
            "policy",
            "Document type",
            CheckSeverity.FAIL,
            "Appears to be a supplier account statement, not an individual payable invoice.",
        )
    else:
        add_check(
            "DOC_TYPE_OK",
            "policy",
            "Document type",
            CheckSeverity.PASS,
            "Identified as a payable supplier invoice.",
        )

    # ---- 2. Duplicate payment check ----
    dup_matches = _find_duplicates(invoice, file_hash)
    if dup_matches:
        top = dup_matches[0]
        if top.match_type in ("exact_file_hash", "exact_invoice_key", "near_duplicate_number"):
            add_check(
                "DUP_DETECTED",
                "duplicate",
                "Duplicate check",
                CheckSeverity.FAIL,
                f"Potential duplicate payment: {top.reason}",
                {"match_type": top.match_type, "matched_invoice": top.invoice_number, "matched_status": top.status},
            )
        else:
            add_check(
                "DUP_POSSIBLE",
                "duplicate",
                "Duplicate check",
                CheckSeverity.WARN,
                f"Possible repeat billing: {top.reason}",
                {"match_type": top.match_type, "matched_invoice": top.invoice_number, "matched_status": top.status},
            )
    else:
        add_check(
            "DUP_CLEAR",
            "duplicate",
            "Duplicate check",
            CheckSeverity.PASS,
            "No matching invoice number, file hash, or identical recent bill found in ledger.",
        )

    # ---- 3. Required fields check ----
    missing_critical = []
    if not (invoice.vendor_name.value or "").strip():
        missing_critical.append("vendor name")
    if not (invoice.invoice_number.value or "").strip():
        missing_critical.append("invoice number")
    if not (invoice.invoice_date.value or "").strip():
        missing_critical.append("invoice date")
    if total_val is None:
        missing_critical.append("total amount")

    if missing_critical:
        add_check(
            "FIELDS_MISSING",
            "fields",
            "Required fields",
            CheckSeverity.FAIL,
            f"Missing required field(s): {', '.join(missing_critical)}.",
            {"missing": missing_critical},
        )
    else:
        add_check(
            "FIELDS_COMPLETE",
            "fields",
            "Required fields",
            CheckSeverity.PASS,
            "Vendor, invoice number, invoice date, and total amount are all present.",
        )

    # Purchase Order reference check (council policy)
    po_val = (invoice.po_number.value or "").strip()
    if not po_val:
        add_check(
            "PO_MISSING",
            "policy",
            "Purchase order (PO)",
            CheckSeverity.WARN,
            "No Purchase Order number detected. Verify against department budget / non-PO waiver before approving.",
        )
    else:
        add_check(
            "PO_PRESENT",
            "policy",
            "Purchase order (PO)",
            CheckSeverity.PASS,
            f"PO reference {po_val} captured (verify goods/services receipt in ERP).",
        )

    # ---- 4. Supplier Master & Bank Account Change Fraud Check ----
    supplier_match = _match_supplier(invoice)
    if supplier_match:
        if supplier_match.bank_mismatch:
            add_check(
                "SUPPLIER_BANK_CHANGED",
                "supplier",
                "Bank details check",
                CheckSeverity.FAIL,
                (
                    f"Bank details on invoice do NOT match approved master for '{supplier_match.name}' "
                    f"(expected sort {supplier_match.expected_sort_code} / acct {supplier_match.expected_account_number}). "
                    "Hold and verify by phone using a known contact number."
                ),
            )
        else:
            add_check(
                "SUPPLIER_KNOWN",
                "supplier",
                "Approved supplier",
                CheckSeverity.PASS,
                f"Matched approved supplier '{supplier_match.name}' ({int(supplier_match.match_score * 100)}% match)"
                + (" with matching bank details." if (invoice.bank_account_number.value or invoice.bank_sort_code.value) else "."),
            )
        if supplier_match.vat_mismatch:
            add_check(
                "SUPPLIER_VAT_MISMATCH",
                "supplier",
                "VAT number check",
                CheckSeverity.WARN,
                f"VAT number '{invoice.vendor_tax_id.value}' differs from supplier master '{supplier_match.vat_number}'.",
            )
    else:
        if (invoice.vendor_name.value or "").strip():
            add_check(
                "SUPPLIER_NEW",
                "supplier",
                "Approved supplier",
                CheckSeverity.WARN,
                f"Vendor '{invoice.vendor_name.value}' is not in the approved supplier master. Complete supplier onboarding check.",
            )

    # ---- 5. Arithmetic Reconciliation ----
    subtotal_val = _parse_money(invoice.subtotal.value)
    tax_val = _parse_money(invoice.tax_amount.value)
    discount_val = _parse_money(invoice.discount.value) or 0.0

    # Per-line math check
    line_math_errors = 0
    line_sum = 0.0
    line_sum_count = 0
    for item in invoice.line_items:
        item.computed_total = None
        item.math_ok = None
        item.math_note = None
        if item.quantity is not None and item.unit_price is not None:
            expected = round(item.quantity * item.unit_price, 2)
            item.computed_total = expected
            if item.line_total is not None:
                is_credit = invoice.document_type == DocumentType.CREDIT_NOTE
                diff = abs(abs(item.line_total) - abs(expected)) if (is_credit and item.line_total < 0 and expected > 0) else abs(item.line_total - expected)
                if diff <= ARITHMETIC_TOLERANCE:
                    item.math_ok = True
                else:
                    item.math_ok = False
                    item.math_note = f"{item.quantity:g} × {item.unit_price:,.2f} = {expected:,.2f} (printed {item.line_total:,.2f})"
                    line_math_errors += 1
        if item.line_total is not None:
            line_sum += item.line_total
            line_sum_count += 1

    if line_math_errors > 0:
        add_check(
            "MATH_LINE_ERROR",
            "arithmetic",
            "Line-item arithmetic",
            CheckSeverity.FAIL,
            f"{line_math_errors} line item(s) fail qty × unit price = line total check.",
        )
    elif invoice.line_items:
        add_check(
            "MATH_LINES_OK",
            "arithmetic",
            "Line-item arithmetic",
            CheckSeverity.PASS,
            f"All {len(invoice.line_items)} extracted line item(s) reconcile.",
        )
    else:
        add_check(
            "LINES_NONE",
            "arithmetic",
            "Line-item extraction",
            CheckSeverity.WARN,
            "No structured line items were extracted. Confirm line detail against the source document.",
        )

    # Line sum vs Subtotal (or Total if tax missing/zero)
    if line_sum_count > 0:
        target = subtotal_val if subtotal_val is not None else total_val
        target_name = "subtotal" if subtotal_val is not None else "total"
        if target is not None:
            diff = abs(round(line_sum, 2) - round(target, 2))
            if diff <= ARITHMETIC_TOLERANCE:
                add_check(
                    "MATH_LINES_SUM_OK",
                    "arithmetic",
                    "Line sum check",
                    CheckSeverity.PASS,
                    f"Line items sum ({line_sum:,.2f}) matches {target_name} ({target:,.2f}).",
                )
            elif diff <= 1.00 and subtotal_val is not None:
                add_check(
                    "MATH_LINES_SUM_ROUNDING",
                    "arithmetic",
                    "Line sum check",
                    CheckSeverity.WARN,
                    f"Line items sum ({line_sum:,.2f}) differs from {target_name} ({target:,.2f}) by {diff:,.2f} (possible rounding or missed line).",
                )
            else:
                add_check(
                    "MATH_LINES_SUM_FAIL",
                    "arithmetic",
                    "Line sum check",
                    CheckSeverity.FAIL,
                    f"Line items sum ({line_sum:,.2f}) does NOT match {target_name} ({target:,.2f}) — gap of {diff:,.2f}.",
                    {"line_sum": round(line_sum, 2), "target": round(target, 2), "diff": round(diff, 2)},
                )

    # Subtotal + Tax - Discount = Total
    if subtotal_val is not None and total_val is not None:
        effective_tax = tax_val if tax_val is not None else 0.0
        expected_gross = round(subtotal_val + effective_tax - discount_val, 2)
        diff = abs(expected_gross - round(total_val, 2))
        if diff <= ARITHMETIC_TOLERANCE:
            add_check(
                "MATH_TOTAL_OK",
                "arithmetic",
                "Invoice total math",
                CheckSeverity.PASS,
                f"Subtotal ({subtotal_val:,.2f}) + Tax ({effective_tax:,.2f})"
                + (f" - Discount ({discount_val:,.2f})" if discount_val else "")
                + f" = Total ({total_val:,.2f}).",
            )
        else:
            add_check(
                "MATH_TOTAL_FAIL",
                "arithmetic",
                "Invoice total math",
                CheckSeverity.FAIL,
                f"Arithmetic mismatch: {subtotal_val:,.2f} + {effective_tax:,.2f}"
                + (f" - {discount_val:,.2f}" if discount_val else "")
                + f" = {expected_gross:,.2f}, but invoice shows total {total_val:,.2f} (diff {diff:,.2f}).",
                {"expected_total": expected_gross, "printed_total": total_val, "diff": round(diff, 2)},
            )
    elif total_val is not None and subtotal_val is None:
        add_check(
            "MATH_SUBTOTAL_MISSING",
            "arithmetic",
            "Invoice total math",
            CheckSeverity.WARN,
            "Subtotal/net amount was not separately extracted, so net + VAT = total could not be independently checked.",
        )

    # ---- 6. Date logic & ambiguity ----
    inv_date = _parse_iso_date(invoice.invoice_date.value)
    due_date = _parse_iso_date(invoice.due_date.value)
    today = date.today()

    if inv_date:
        if (inv_date - today).days > MAX_FUTURE_DAYS:
            add_check(
                "DATE_FUTURE",
                "dates",
                "Invoice date",
                CheckSeverity.WARN,
                f"Invoice date ({inv_date.isoformat()}) is in the future.",
            )
        elif (today - inv_date).days > STALE_INVOICE_DAYS:
            add_check(
                "DATE_STALE",
                "dates",
                "Invoice date",
                CheckSeverity.WARN,
                f"Invoice is {(today - inv_date).days} days old — check accrual period and whether it was already paid on an earlier ledger.",
            )
        else:
            add_check(
                "DATE_OK",
                "dates",
                "Invoice date",
                CheckSeverity.PASS,
                f"Invoice date {inv_date.isoformat()} is valid and within normal window.",
            )

        # Ambiguous numeric date check (e.g., 03/04/2026)
        raw_d = invoice.invoice_date.raw_value or ""
        m = re.match(r"^\s*(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})\s*$", raw_d)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if 1 <= a <= 12 and 1 <= b <= 12 and a != b:
                add_check(
                    "DATE_AMBIGUOUS",
                    "dates",
                    "Date format",
                    CheckSeverity.WARN,
                    f"Raw date '{raw_d.strip()}' could be DD/MM or MM/DD — interpreted as UK DD/MM ({inv_date.isoformat()}). Please confirm.",
                )

    if inv_date and due_date:
        if due_date < inv_date:
            add_check(
                "DATE_DUE_BEFORE_INV",
                "dates",
                "Due date logic",
                CheckSeverity.FAIL,
                f"Due date ({due_date.isoformat()}) is earlier than invoice date ({inv_date.isoformat()}).",
            )
        else:
            add_check(
                "DATE_DUE_OK",
                "dates",
                "Due date logic",
                CheckSeverity.PASS,
                f"Due date {due_date.isoformat()} ({(due_date - inv_date).days}-day terms).",
            )
    elif inv_date and not due_date:
        add_check(
            "DATE_DUE_MISSING",
            "dates",
            "Due date logic",
            CheckSeverity.WARN,
            "No due date found; apply supplier payment terms before scheduling payment.",
        )

    # ---- 7. High-value approval threshold ----
    if total_val is not None and total_val >= HIGH_VALUE_THRESHOLD:
        add_check(
            "POLICY_HIGH_VALUE",
            "policy",
            "Approval threshold",
            CheckSeverity.WARN,
            f"High-value invoice ({invoice.currency.value or 'GBP'} {total_val:,.2f} ≥ {HIGH_VALUE_THRESHOLD:,.0f}). Requires secondary sign-off.",
        )

    # ---- 8. Confidence & Scan Quality ----
    critical_fields = [
        ("Vendor", invoice.vendor_name),
        ("Invoice #", invoice.invoice_number),
        ("Invoice date", invoice.invoice_date),
        ("Total", invoice.total_amount),
    ]
    low_conf_fields = [label for label, f in critical_fields if f.value and f.confidence < 0.72]
    if avg_ocr_confidence < 0.65:
        add_check(
            "QUALITY_POOR_SCAN",
            "quality",
            "Document legibility",
            CheckSeverity.FAIL,
            f"Very low OCR confidence ({int(avg_ocr_confidence * 100)}%). Scan is too noisy/degraded to trust without manual re-read.",
        )
    elif avg_ocr_confidence < 0.84 or low_conf_fields:
        msg_parts = []
        if avg_ocr_confidence < 0.84:
            msg_parts.append(f"scan OCR confidence is {int(avg_ocr_confidence * 100)}%")
        if low_conf_fields:
            msg_parts.append(f"lower-confidence fields: {', '.join(low_conf_fields)}")
        add_check(
            "QUALITY_WARN",
            "quality",
            "Document legibility",
            CheckSeverity.WARN,
            "Review carefully against source image — " + "; ".join(msg_parts) + ".",
        )
    else:
        add_check(
            "QUALITY_OK",
            "quality",
            "Document legibility",
            CheckSeverity.PASS,
            f"Clean extraction ({int(avg_ocr_confidence * 100)}% avg confidence).",
        )

    for w in warnings:
        if "handwrit" in w.lower() or "stamp" in w.lower():
            add_check("QUALITY_ANNOTATION", "quality", "Annotations", CheckSeverity.WARN, w)

    # ---- Compute final deterministic triage status ----
    has_fail = any(c.severity == CheckSeverity.FAIL for c in checks)
    has_warn = any(c.severity == CheckSeverity.WARN for c in checks)

    # Transparent advisory readiness score (never overrides a hard fail!)
    score = 100
    for c in checks:
        if c.severity == CheckSeverity.FAIL:
            score -= 28
        elif c.severity == CheckSeverity.WARN:
            score -= 9
    score = max(0, min(100, score))

    if has_fail:
        status = TriageStatus.HOLD
        headline = "Hold — Do Not Pay Yet"
        summary = f"{len(blocking_reasons)} blocking issue(s) detected" + (
            f" and {len(review_reasons)} item(s) to check." if review_reasons else "."
        )
        score = min(score, 54)
    elif has_warn:
        status = TriageStatus.REVIEW
        headline = "Needs Human Look"
        summary = f"No blocking errors, but {len(review_reasons)} item(s) need clerk verification before approval."
        score = min(score, 89)
    else:
        status = TriageStatus.SAFE
        headline = "Safe to Approve"
        summary = "All deterministic checks passed — duplicate, supplier bank, arithmetic, dates, and confidence are clear."

    return TriageResult(
        status=status,
        headline=headline,
        summary=summary,
        score=score,
        checks=checks,
        duplicate_matches=dup_matches,
        supplier_match=supplier_match,
        blocking_reasons=blocking_reasons,
        review_reasons=review_reasons,
    )
