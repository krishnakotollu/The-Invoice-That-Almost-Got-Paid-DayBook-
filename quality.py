"""Blur check without AI. MIN_SHARPNESS needs tuning on real scans."""
import io
import numpy as np
from PIL import Image

MIN_SHARPNESS = 0.3

def sharpness(img):
    """Steepness of the strongest edges relative to contrast (higher is crisper)."""
    a = np.asarray(img.convert("L"), dtype=float)
    gy, gx = np.gradient(a)
    contrast = a.max() - np.percentile(a, 0.5)
    return float(np.percentile(np.hypot(gx, gy), 99) / contrast) if contrast > 20 else 0.0

def pages(data, mime):
    if mime != "application/pdf":
        return [Image.open(io.BytesIO(data))]
    import pypdfium2 as pdfium
    return [p.render(scale=2).to_pil() for p in pdfium.PdfDocument(data)]

def is_blurry(data, mime):
    try:
        return any(sharpness(p) < MIN_SHARPNESS for p in pages(data, mime))
    except Exception:  # cannot verify clarity, so do not allow approval
        return True
