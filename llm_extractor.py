from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
from pathlib import Path
from typing import Any, Optional, Union

import httpx
import pymupdf

from app.models import DocumentType, ExtractedField, InvoiceData, LineItem

GEMINI_SCHEMA_PROMPT = """You are extracting structured accounts payable data from a supplier invoice sent to a city council.
Rules:
1. Extract ONLY what is actually visible on the document. If a field is missing or illegible, return null.
2. Never "fix" or silently recalculate totals — report the exact printed subtotal, tax_amount, discount, and total_amount so our deterministic validator can catch arithmetic errors.
3. Dates must be normalized to YYYY-MM-DD, while preserving the exact printed string in raw_value.
4. For every non-null field, provide a short exact evidence snippet from the invoice and a realistic confidence (0.0 to 1.0).
5. Classify document_type as one of: "invoice", "credit_note", "statement", "unknown".

Return strictly valid JSON with this structure:
{
  "document_type": "invoice",
  "vendor_name": {"value": "...", "confidence": 0.96, "evidence": "...", "raw_value": null},
  "vendor_tax_id": {"value": "...", "confidence": 0.9, "evidence": "...", "raw_value": null},
  "invoice_number": {"value": "...", "confidence": 0.95, "evidence": "...", "raw_value": null},
  "po_number": {"value": "...", "confidence": 0.9, "evidence": "...", "raw_value": null},
  "invoice_date": {"value": "YYYY-MM-DD", "confidence": 0.92, "evidence": "...", "raw_value": "18/11/2026"},
  "due_date": {"value": "YYYY-MM-DD", "confidence": 0.9, "evidence": "...", "raw_value": "..."},
  "currency": {"value": "GBP", "confidence": 0.95, "evidence": "...", "raw_value": "£"},
  "subtotal": {"value": "1240.00", "confidence": 0.94, "evidence": "...", "raw_value": "£1,240.00"},
  "tax_rate": {"value": "20%", "confidence": 0.9, "evidence": "...", "raw_value": "20%"},
  "tax_amount": {"value": "248.00", "confidence": 0.94, "evidence": "...", "raw_value": "£248.00"},
  "discount": {"value": null, "confidence": 0.0, "evidence": null, "raw_value": null},
  "total_amount": {"value": "1488.00", "confidence": 0.96, "evidence": "...", "raw_value": "£1,488.00"},
  "bank_sort_code": {"value": "20-45-12", "confidence": 0.92, "evidence": "...", "raw_value": null},
  "bank_account_number": {"value": "44810293", "confidence": 0.92, "evidence": "...", "raw_value": null},
  "iban": {"value": null, "confidence": 0.0, "evidence": null, "raw_value": null},
  "payment_terms": {"value": "Net 30", "confidence": 0.85, "evidence": "...", "raw_value": null},
  "line_items": [
    {"id": 1, "description": "...", "quantity": 1, "unit_price": 100.0, "line_total": 100.0, "confidence": 0.9, "evidence": "..."}
  ]
}"""


def _field_from_obj(obj: object) -> ExtractedField:
    if not isinstance(obj, dict):
        return ExtractedField(value=None, confidence=0.0, source="not_found")
    val = obj.get("value")
    if val is None or str(val).strip() == "":
        return ExtractedField(value=None, confidence=0.0, source="not_found")
    return ExtractedField(
        value=str(val).strip(),
        confidence=max(0.0, min(1.0, float(obj.get("confidence") or 0.8))),
        source="llm_vision",
        evidence=obj.get("evidence"),
        raw_value=obj.get("raw_value"),
    )


def extract_with_gemini_vision(page_image_paths: list[Path], ocr_text_hint: str = "") -> Optional[InvoiceData]:
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or not page_image_paths:
        return None

    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip()
    parts: list[dict] = [{"text": GEMINI_SCHEMA_PROMPT}]
    if ocr_text_hint:
        parts.append({"text": f"Optional OCR text reference (trust the image if they disagree):\n{ocr_text_hint[:4000]}"})

    for p in page_image_paths:
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        parts.append({"inline_data": {"mime_type": "image/png", "data": b64}})

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [{"parts": parts}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
    }

    try:
        with httpx.Client(timeout=28.0) as client:
            resp = client.post(url, params={"key": api_key}, json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = data["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(text)
    except Exception:
        return None

    doc_type_str = str(parsed.get("document_type") or "invoice").lower()
    doc_type = {
        "invoice": DocumentType.INVOICE,
        "credit_note": DocumentType.CREDIT_NOTE,
        "statement": DocumentType.STATEMENT,
    }.get(doc_type_str, DocumentType.UNKNOWN)

    items: list[LineItem] = []
    for idx, row in enumerate(parsed.get("line_items") or [], start=1):
        if not isinstance(row, dict):
            continue
        items.append(
            LineItem(
                id=idx,
                description=str(row.get("description") or "").strip(),
                quantity=float(row["quantity"]) if row.get("quantity") is not None else None,
                unit_price=float(row["unit_price"]) if row.get("unit_price") is not None else None,
                line_total=float(row["line_total"]) if row.get("line_total") is not None else None,
                confidence=max(0.0, min(1.0, float(row.get("confidence") or 0.85))),
                evidence=row.get("evidence"),
            )
        )

    return InvoiceData(
        document_type=doc_type,
        vendor_name=_field_from_obj(parsed.get("vendor_name")),
        vendor_tax_id=_field_from_obj(parsed.get("vendor_tax_id")),
        invoice_number=_field_from_obj(parsed.get("invoice_number")),
        po_number=_field_from_obj(parsed.get("po_number")),
        invoice_date=_field_from_obj(parsed.get("invoice_date")),
        due_date=_field_from_obj(parsed.get("due_date")),
        currency=_field_from_obj(parsed.get("currency")),
        subtotal=_field_from_obj(parsed.get("subtotal")),
        tax_rate=_field_from_obj(parsed.get("tax_rate")),
        tax_amount=_field_from_obj(parsed.get("tax_amount")),
        discount=_field_from_obj(parsed.get("discount")),
        total_amount=_field_from_obj(parsed.get("total_amount")),
        bank_sort_code=_field_from_obj(parsed.get("bank_sort_code")),
        bank_account_number=_field_from_obj(parsed.get("bank_account_number")),
        iban=_field_from_obj(parsed.get("iban")),
        payment_terms=_field_from_obj(parsed.get("payment_terms")),
        line_items=items,
    )


# ---------------------------------------------------------------------------
# Standalone Vision Extraction Helper (PDF or image -> strict invoice JSON)
# ---------------------------------------------------------------------------

SUPPORTED_IMAGE_MIMES = {"image/png", "image/jpeg", "image/webp", "image/tiff"}
INVOICE_JSON_KEYS = (
    "vendor",
    "invoice_number",
    "invoice_date",
    "due_date",
    "line_items",
    "subtotal",
    "tax",
    "total",
)

SIMPLE_VISION_PROMPT = """Extract the invoice data visible in the attached document image(s).
Rules:
1. Extract only values printed on the invoice. Use null if a field is missing or illegible.
2. Never recalculate or "fix" totals — report the exact printed subtotal, tax, and total.
3. Return numbers as plain floats (no currency symbols or commas).
4. Normalize dates to YYYY-MM-DD when unambiguous; otherwise keep the printed string.

Return strictly valid JSON with EXACTLY these top-level keys:
{
  "vendor": string | null,
  "invoice_number": string | null,
  "invoice_date": string | null,
  "due_date": string | null,
  "line_items": [
    {"description": string, "quantity": number | null, "unit_price": number | null, "total": number | null}
  ],
  "subtotal": number | null,
  "tax": number | null,
  "total": number | null
}"""

SIMPLE_RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "vendor": {"type": "STRING", "nullable": True},
        "invoice_number": {"type": "STRING", "nullable": True},
        "invoice_date": {"type": "STRING", "nullable": True},
        "due_date": {"type": "STRING", "nullable": True},
        "line_items": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "description": {"type": "STRING"},
                    "quantity": {"type": "NUMBER", "nullable": True},
                    "unit_price": {"type": "NUMBER", "nullable": True},
                    "total": {"type": "NUMBER", "nullable": True},
                },
                "required": ["description", "quantity", "unit_price", "total"],
            },
        },
        "subtotal": {"type": "NUMBER", "nullable": True},
        "tax": {"type": "NUMBER", "nullable": True},
        "total": {"type": "NUMBER", "nullable": True},
    },
    "required": list(INVOICE_JSON_KEYS),
}


class InvoiceVisionError(RuntimeError):
    """Raised when vision extraction fails due to input, API, or JSON errors."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "vision_error",
        status_code: Optional[int] = None,
        raw_text: Optional[str] = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code
        self.raw_text = raw_text


def _sniff_mime_type(data: bytes, filename: Optional[str] = None) -> str:
    if data.startswith(b"%PDF"):
        return "application/pdf"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith((b"II*\x00", b"MM\x00*")):
        return "image/tiff"
    if filename:
        guessed, _ = mimetypes.guess_type(filename)
        if guessed:
            return guessed
    return "application/octet-stream"


def _file_to_image_parts(
    file_input: Union[str, Path, bytes],
    mime_type: Optional[str],
    max_pages: int,
) -> list[dict[str, Any]]:
    if isinstance(file_input, (str, Path)):
        path = Path(file_input)
        if not path.is_file():
            raise InvoiceVisionError(f"Invoice file not found: {path}", code="invalid_input")
        data = path.read_bytes()
        resolved_mime = mime_type or _sniff_mime_type(data, path.name)
    elif isinstance(file_input, (bytes, bytearray)):
        data = bytes(file_input)
        resolved_mime = mime_type or _sniff_mime_type(data)
    else:
        raise InvoiceVisionError(
            "file_input must be a file path (str/Path) or raw bytes.",
            code="invalid_input",
        )

    if not data:
        raise InvoiceVisionError("Invoice file is empty.", code="invalid_input")

    if resolved_mime == "application/pdf":
        try:
            doc = pymupdf.open(stream=data, filetype="pdf")
        except Exception as exc:
            raise InvoiceVisionError(
                f"Could not open PDF document: {exc}", code="pdf_render_error"
            ) from exc

        try:
            if len(doc) == 0:
                raise InvoiceVisionError("PDF contains zero pages.", code="pdf_render_error")
            parts: list[dict[str, Any]] = []
            for page_idx in range(min(len(doc), max(1, max_pages))):
                pix = doc[page_idx].get_pixmap(matrix=pymupdf.Matrix(2.0, 2.0), alpha=False)
                b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
                parts.append({"inline_data": {"mime_type": "image/png", "data": b64}})
            return parts
        finally:
            doc.close()

    if resolved_mime in SUPPORTED_IMAGE_MIMES:
        b64 = base64.b64encode(data).decode("ascii")
        return [{"inline_data": {"mime_type": resolved_mime, "data": b64}}]

    raise InvoiceVisionError(
        f"Unsupported MIME type '{resolved_mime}'. Expected PDF or PNG/JPEG/WebP/TIFF image.",
        code="unsupported_file_type",
    )


def _strip_json_fences(text: str) -> str:
    cleaned = text.strip()
    m = re.match(r"^```(?:json)?\s*\n?(.*?)\n?\s*```$", cleaned, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else cleaned


def _to_optional_float(value: Any, field_name: str) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise InvoiceVisionError(
            f"Invalid numeric value for '{field_name}': {value!r}", code="invalid_json_shape"
        )
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[^0-9.\-]", "", value.replace(",", ""))
        if not cleaned or cleaned in ("-", ".", "-."):
            return None
        try:
            return float(cleaned)
        except ValueError as exc:
            raise InvoiceVisionError(
                f"Invalid numeric value for '{field_name}': {value!r}",
                code="invalid_json_shape",
            ) from exc
    raise InvoiceVisionError(
        f"Unexpected type for '{field_name}': {type(value).__name__}", code="invalid_json_shape"
    )


def _to_optional_str(value: Any) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _normalize_invoice_json(parsed: Any) -> dict[str, Any]:
    if not isinstance(parsed, dict):
        raise InvoiceVisionError(
            f"Model returned {type(parsed).__name__} instead of a JSON object.",
            code="invalid_json_shape",
        )

    raw_items = parsed.get("line_items")
    if raw_items is None:
        raw_items = []
    if not isinstance(raw_items, list):
        raise InvoiceVisionError(
            "Model returned non-list 'line_items' field.",
            code="invalid_json_shape",
        )

    line_items: list[dict[str, Any]] = []
    for idx, row in enumerate(raw_items):
        if not isinstance(row, dict):
            raise InvoiceVisionError(
                f"line_items[{idx}] must be a JSON object, got {type(row).__name__}.",
                code="invalid_json_shape",
            )
        line_items.append(
            {
                "description": _to_optional_str(row.get("description")) or "",
                "quantity": _to_optional_float(row.get("quantity"), f"line_items[{idx}].quantity"),
                "unit_price": _to_optional_float(row.get("unit_price"), f"line_items[{idx}].unit_price"),
                "total": _to_optional_float(row.get("total"), f"line_items[{idx}].total"),
            }
        )

    return {
        "vendor": _to_optional_str(parsed.get("vendor")),
        "invoice_number": _to_optional_str(parsed.get("invoice_number")),
        "invoice_date": _to_optional_str(parsed.get("invoice_date")),
        "due_date": _to_optional_str(parsed.get("due_date")),
        "line_items": line_items,
        "subtotal": _to_optional_float(parsed.get("subtotal"), "subtotal"),
        "tax": _to_optional_float(parsed.get("tax"), "tax"),
        "total": _to_optional_float(parsed.get("total"), "total"),
    }


def extract_invoice_with_vision(
    file_input: Union[str, Path, bytes],
    *,
    mime_type: Optional[str] = None,
    api_key: Optional[str] = None,
    model: Optional[str] = None,
    max_pages: int = 5,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Send an invoice PDF or image to Gemini Vision and return normalized JSON.

    Returns a dict containing: vendor, invoice_number, invoice_date, due_date,
    line_items, subtotal, tax, and total.

    Raises InvoiceVisionError on missing credentials, unreadable/unsupported files,
    API/network failures, blocked/empty responses, or invalid JSON output.
    """
    resolved_key = (api_key if api_key is not None else os.getenv("GEMINI_API_KEY", "")).strip()
    if not resolved_key:
        raise InvoiceVisionError(
            "GEMINI_API_KEY is not configured.", code="missing_api_key"
        )

    resolved_model = (model or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")).strip()
    image_parts = _file_to_image_parts(file_input, mime_type=mime_type, max_pages=max_pages)

    url = f"https://generativelanguage.googleapis.com/v1beta/models/{resolved_model}:generateContent"
    payload = {
        "contents": [{"parts": [{"text": SIMPLE_VISION_PROMPT}, *image_parts]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": SIMPLE_RESPONSE_SCHEMA,
            "temperature": 0.0,
        },
    }

    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, params={"key": resolved_key}, json=payload)
    except httpx.TimeoutException as exc:
        raise InvoiceVisionError(
            f"Vision API request timed out after {timeout}s.", code="timeout"
        ) from exc
    except httpx.RequestError as exc:
        raise InvoiceVisionError(
            f"Network error contacting vision API: {exc}", code="network_error"
        ) from exc

    if resp.status_code >= 400:
        detail = resp.text[:400]
        try:
            err_body = resp.json()
            if isinstance(err_body, dict) and isinstance(err_body.get("error"), dict):
                detail = str(err_body["error"].get("message") or detail)
        except ValueError:
            pass
        raise InvoiceVisionError(
            f"Vision API returned HTTP {resp.status_code}: {detail}",
            code="api_error",
            status_code=resp.status_code,
        )

    try:
        envelope = resp.json()
    except ValueError as exc:
        raise InvoiceVisionError(
            "Vision API returned a non-JSON response envelope.",
            code="invalid_api_response",
            raw_text=resp.text[:500],
        ) from exc

    candidates = envelope.get("candidates") if isinstance(envelope, dict) else None
    if not candidates or not isinstance(candidates, list):
        block_reason = (
            envelope.get("promptFeedback", {}).get("blockReason")
            if isinstance(envelope, dict)
            else None
        )
        if block_reason:
            raise InvoiceVisionError(
                f"Vision API blocked the request ({block_reason}).",
                code="blocked_response",
            )
        raise InvoiceVisionError(
            "Vision API response contained no candidates.",
            code="empty_response",
        )

    try:
        parts = candidates[0]["content"]["parts"]
        raw_model_text = "".join(p.get("text", "") for p in parts if isinstance(p, dict)).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise InvoiceVisionError(
            "Vision API response structure did not contain model text.",
            code="invalid_api_response",
        ) from exc

    if not raw_model_text:
        raise InvoiceVisionError(
            "Vision model returned empty text.", code="empty_response"
        )

    try:
        parsed = json.loads(_strip_json_fences(raw_model_text))
    except json.JSONDecodeError as exc:
        raise InvoiceVisionError(
            f"Vision model returned invalid JSON: {exc}",
            code="invalid_json",
            raw_text=raw_model_text[:500],
        ) from exc

    return _normalize_invoice_json(parsed)

