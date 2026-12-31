from __future__ import annotations

import hashlib
import os
import re
import time
import uuid
from pathlib import Path
from typing import Optional

import pymupdf as fitz  # PyMuPDF
import numpy as np
import pdfplumber
import pytesseract
from PIL import Image, ImageEnhance, ImageFilter, ImageOps

from app.db import UPLOADS_DIR, ensure_dirs
from app.llm_extractor import extract_with_gemini_vision
from app.models import (
    ExtractionMeta,
    InvoiceData,
    OcrWord,
    PageMeta,
)
from app.parser import parse_invoice_text


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _detect_and_fix_orientation(img: Image.Image) -> tuple[Image.Image, int]:
    """Use Tesseract OSD to fix 90/180/270-degree rotated scans."""
    try:
        osd = pytesseract.image_to_osd(img)
        m = re.search(r"Rotate:\s*(\d+)", osd)
        if m:
            angle = int(m.group(1))
            if angle in (90, 180, 270):
                # Tesseract reports clockwise rotation needed; PIL rotate is CCW
                return img.rotate(-angle, expand=True, fillcolor="white"), angle
    except Exception:
        pass
    return img, 0


def _estimate_and_fix_skew(img: Image.Image) -> tuple[Image.Image, float]:
    """Lightweight deskew using horizontal projection variance across small angles."""
    gray = img.convert("L")
    # Downsample for fast angle estimation
    scale = min(1.0, 900.0 / max(gray.size))
    small = gray.resize((max(1, int(gray.width * scale)), max(1, int(gray.height * scale))), Image.BILINEAR)
    arr = np.array(small)
    # Invert dark text so ink = positive
    thresh = np.percentile(arr, 15) + 40
    ink = (arr < min(200, thresh)).astype(np.float32)

    if ink.sum() < 200:
        return img, 0.0

    best_angle = 0.0
    best_score = -1.0
    for angle in np.linspace(-8.0, 8.0, 33):
        rot = Image.fromarray((ink * 255).astype(np.uint8)).rotate(float(angle), resample=Image.NEAREST, expand=False)
        proj = np.array(rot).sum(axis=1)
        score = float(np.var(proj))
        if score > best_score:
            best_score = score
            best_angle = float(angle)

    if abs(best_angle) >= 0.75:
        fixed = img.rotate(best_angle, resample=Image.BICUBIC, expand=True, fillcolor="white")
        return fixed, round(best_angle, 2)
    return img, 0.0


def _preprocess_for_ocr(img: Image.Image) -> Image.Image:
    """Enhance contrast and sharpness for noisy/faded scans without destroying faint ink."""
    gray = img.convert("L")
    gray = ImageOps.autocontrast(gray, cutoff=1)
    enhancer = ImageEnhance.Contrast(gray)
    gray = enhancer.enhance(1.35)
    # Upscale small/low-DPI images for better Tesseract recognition
    if gray.width < 1400:
        factor = min(2.5, 1650.0 / max(1, gray.width))
        gray = gray.resize((int(gray.width * factor), int(gray.height * factor)), Image.BICUBIC)
    gray = gray.filter(ImageFilter.SHARPEN)
    return gray


def _ocr_image_page(
    img: Image.Image,
    page_num: int,
    doc_id: str,
    save_dir: Path,
) -> tuple[PageMeta, list[OcrWord], list[str]]:
    warnings: list[str] = []
    # Fix EXIF orientation if present
    img = ImageOps.exif_transpose(img).convert("RGB")
    img, rot_deg = _detect_and_fix_orientation(img)
    if rot_deg:
        warnings.append(f"Page {page_num} was rotated {rot_deg}° and auto-corrected before OCR.")

    img, skew_deg = _estimate_and_fix_skew(img)
    if abs(skew_deg) >= 0.75:
        warnings.append(f"Page {page_num} was skewed by {skew_deg:+.1f}° and auto-deskewed before OCR.")

    # Save display preview image (clean, upright, deskewed)
    preview_path = save_dir / f"page_{page_num}.png"
    display_img = img.copy()
    if display_img.width > 1600:
        ratio = 1600.0 / display_img.width
        display_img = display_img.resize((1600, int(display_img.height * ratio)), Image.LANCZOS)
    display_img.save(preview_path, "PNG", optimize=True)

    # Preprocess for Tesseract
    ocr_img = _preprocess_for_ocr(img)
    scale_x = display_img.width / ocr_img.width
    scale_y = display_img.height / ocr_img.height

    # PSM 6 preserves invoice table rows cleanly
    data = pytesseract.image_to_data(ocr_img, config="--oem 3 --psm 6", output_type=pytesseract.Output.DICT)

    # Reconstruct lines grouped by (block_num, par_num, line_num)
    lines_map: dict[tuple[int, int, int], list[tuple[int, str, float]]] = {}
    confs: list[float] = []
    low_conf_words: list[OcrWord] = []
    word_count = 0

    n = len(data["text"])
    for i in range(n):
        word = (data["text"][i] or "").strip()
        try:
            conf = float(data["conf"][i])
        except (ValueError, TypeError):
            conf = -1.0
        if not word or conf < 0:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines_map.setdefault(key, []).append((data["left"][i], word, conf))
        confs.append(conf / 100.0)
        word_count += 1
        if conf < 72:
            low_conf_words.append(
                OcrWord(
                    text=word,
                    conf=round(conf / 100.0, 2),
                    left=int(data["left"][i] * scale_x),
                    top=int(data["top"][i] * scale_y),
                    width=max(1, int(data["width"][i] * scale_x)),
                    height=max(1, int(data["height"][i] * scale_y)),
                    page=page_num,
                )
            )

    # Sort line groups visually top-to-bottom using first token y? Order by key works well in Tesseract.
    rebuilt_lines = []
    for _, tokens in lines_map.items():
        tokens.sort(key=lambda t: t[0])
        rebuilt_lines.append(" ".join(t[1] for t in tokens))

    page_text = "\n".join(rebuilt_lines)
    avg_conf = sum(confs) / len(confs) if confs else 0.0
    low_ratio = (len(low_conf_words) / word_count) if word_count > 0 else 1.0

    meta = PageMeta(
        page=page_num,
        width=display_img.width,
        height=display_img.height,
        source_method="ocr",
        avg_confidence=round(avg_conf, 3),
        skew_angle_deg=skew_deg,
        rotated_deg=rot_deg,
        low_conf_ratio=round(low_ratio, 3),
        text=page_text,
        image_url=f"/api/documents/{doc_id}/pages/{page_num}",
        word_count=word_count,
    )
    return meta, low_conf_words, warnings


def extract_document(file_bytes: bytes, file_name: str, mime_type: str) -> tuple[str, InvoiceData, ExtractionMeta]:
    t0 = time.perf_counter()
    ensure_dirs()
    doc_id = uuid.uuid4().hex[:12]
    doc_dir = UPLOADS_DIR / doc_id
    doc_dir.mkdir(parents=True, exist_ok=True)

    ext = Path(file_name).suffix.lower() or (".pdf" if "pdf" in mime_type else ".png")
    raw_path = doc_dir / f"source{ext}"
    raw_path.write_bytes(file_bytes)
    file_hash = _sha256_bytes(file_bytes)

    pages: list[PageMeta] = []
    low_conf_words: list[OcrWord] = []
    warnings: list[str] = []
    tables: list[list[list[Optional[str]]]] = []
    combined_texts: list[str] = []

    is_pdf = ext == ".pdf" or mime_type == "application/pdf"

    if is_pdf:
        pdf_doc = fitz.open(stream=file_bytes, filetype="pdf")
        plumber_doc = None
        try:
            plumber_doc = pdfplumber.open(raw_path)
        except Exception:
            plumber_doc = None

        try:
            for p_idx in range(len(pdf_doc)):
                page_num = p_idx + 1
                fitz_page = pdf_doc[p_idx]
                native_text = (fitz_page.get_text("text") or "").strip()

                # Render page image for the clerk's split-screen viewer
                mat = fitz.Matrix(2.0, 2.0)  # ~144 DPI crisp preview
                pix = fitz_page.get_pixmap(matrix=mat, alpha=False)
                page_img = Image.frombytes("RGB", [pix.width, pix.height], pix.samples)

                # Decide: native digital text vs scanned image PDF needing OCR
                if len(native_text) >= 80:
                    preview_path = doc_dir / f"page_{page_num}.png"
                    display_img = page_img.copy()
                    if display_img.width > 1600:
                        r = 1600.0 / display_img.width
                        display_img = display_img.resize((1600, int(display_img.height * r)), Image.LANCZOS)
                    display_img.save(preview_path, "PNG", optimize=True)

                    # Extract layout-preserving text + tables via pdfplumber when available
                    p_text = native_text
                    if plumber_doc and p_idx < len(plumber_doc.pages):
                        pp = plumber_doc.pages[p_idx]
                        try:
                            layout_t = pp.extract_text(layout=True)
                            if layout_t and len(layout_t.strip()) >= 60:
                                p_text = layout_t
                        except Exception:
                            pass
                        try:
                            page_tables = pp.extract_tables() or []
                            tables.extend(page_tables)
                        except Exception:
                            pass

                    word_cnt = len(p_text.split())
                    pages.append(
                        PageMeta(
                            page=page_num,
                            width=display_img.width,
                            height=display_img.height,
                            source_method="pdf_text",
                            avg_confidence=0.98,
                            skew_angle_deg=0.0,
                            rotated_deg=0,
                            low_conf_ratio=0.0,
                            text=p_text,
                            image_url=f"/api/documents/{doc_id}/pages/{page_num}",
                            word_count=word_cnt,
                        )
                    )
                    combined_texts.append(p_text)
                else:
                    # Scanned PDF page — rasterize at higher DPI (220-260) and run Tesseract OCR
                    warnings.append(f"Page {page_num} had little/no embedded PDF text; processed with OCR.")
                    hi_pix = fitz_page.get_pixmap(matrix=fitz.Matrix(3.0, 3.0), alpha=False)
                    hi_img = Image.frombytes("RGB", [hi_pix.width, hi_pix.height], hi_pix.samples)
                    p_meta, p_low, p_warns = _ocr_image_page(hi_img, page_num, doc_id, doc_dir)
                    pages.append(p_meta)
                    low_conf_words.extend(p_low)
                    warnings.extend(p_warns)
                    combined_texts.append(p_meta.text)
        finally:
            pdf_doc.close()
            if plumber_doc:
                plumber_doc.close()
    else:
        # Image upload (PNG, JPG, WebP, TIFF)
        img = Image.open(raw_path)
        p_meta, p_low, p_warns = _ocr_image_page(img, 1, doc_id, doc_dir)
        pages.append(p_meta)
        low_conf_words.extend(p_low)
        warnings.extend(p_warns)
        combined_texts.append(p_meta.text)

    raw_text = "\n\n".join(combined_texts)
    avg_conf = (
        sum(p.avg_confidence for p in pages) / len(pages)
        if pages
        else 0.0
    )
    dominant_source = "pdf_text" if all(p.source_method == "pdf_text" for p in pages) else "ocr"

    # Optional Gemini Vision upgrade when GEMINI_API_KEY is configured
    engine_used = "local_pdf_ocr"
    invoice_data: Optional[InvoiceData] = None
    if os.getenv("GEMINI_API_KEY", "").strip():
        preview_paths = [doc_dir / f"page_{p.page}.png" for p in pages[:3] if (doc_dir / f"page_{p.page}.png").exists()]
        llm_res = extract_with_gemini_vision(preview_paths, raw_text)
        if llm_res is not None:
            invoice_data = llm_res
            engine_used = "gemini_vision"
        else:
            warnings.append("Gemini Vision call failed or timed out; fell back to local PDF/OCR parser.")

    if invoice_data is None:
        invoice_data = parse_invoice_text(
            raw_text=raw_text,
            tables=tables,
            source_method=dominant_source,
            avg_confidence=avg_conf,
        )

    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    meta = ExtractionMeta(
        engine=engine_used,
        file_name=file_name,
        file_hash=file_hash,
        mime_type=mime_type,
        file_size_bytes=len(file_bytes),
        page_count=len(pages),
        avg_ocr_confidence=round(avg_conf, 3),
        processing_ms=elapsed_ms,
        warnings=warnings,
        pages=pages,
        low_conf_words=low_conf_words[:120],
        raw_text=raw_text,
    )
    return doc_id, invoice_data, meta
