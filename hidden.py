"""Flags hidden text and AI-directed wording in a PDF's text layer."""
import ctypes, re
import pypdfium2 as pdfium
import pypdfium2.raw as raw

AI_WORDS = re.compile(r"ignore (all |your |previous |prior )*instructions|AI assistant|"
                      r"system prompt|mark (this )?(invoice )?(as )?approved|unsure_fields", re.I)

def unseen(tp, i):
    """True for tiny or near-white characters."""
    c = [ctypes.c_uint() for _ in range(4)]
    raw.FPDFText_GetFillColor(tp, i, *c)
    white = all(x.value > 245 for x in c[:3])
    return raw.FPDFText_GetFontSize(tp, i) < 5 or white

def hidden_text_reasons(data, mime):
    if mime != "application/pdf":
        return []
    out = []
    try:
        for page in pdfium.PdfDocument(data):
            tp = page.get_textpage()
            text = tp.get_text_range()
            count = sum(unseen(tp.raw, i) for i in range(tp.count_chars())
                        if chr(raw.FPDFText_GetUnicode(tp.raw, i)).strip())
            if count > 10:
                out.append("WARNING: this PDF contains hidden or unreadably small text")
            if AI_WORDS.search(text):
                out.append("WARNING: this PDF contains instructions aimed at an AI")
    except Exception:
        out.append("Could not inspect this PDF for hidden text")
    return list(dict.fromkeys(out))
