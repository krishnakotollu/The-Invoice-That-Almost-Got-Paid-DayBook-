import hashlib
import pandas as pd
import streamlit as st
import extract
from checks import check, money, norm
from db import approve, connect, file_approved
from hidden import hidden_text_reasons
from quality import is_blurry

FIELDS = ["vendor", "invoice_number", "invoice_date", "due_date", "currency",
          "subtotal", "tax", "discount", "total"]
COLUMNS = ["description", "quantity", "unit_price", "amount"]

def text(v):
    return None if v is None or pd.isna(v) or str(v).strip() == "" else str(v).strip()

st.set_page_config(page_title="DayBook", layout="wide")
st.title("DayBook")
up = st.file_uploader("Upload one invoice", type=["pdf", "png", "jpg", "jpeg"])
if not up:
    st.stop()
data = up.getvalue()
h = hashlib.sha256(data).hexdigest()
if h not in st.session_state:
    try:
        with st.spinner("Reading twice to cross-check..."):
            st.session_state[h] = (extract.read(data, up.type), extract.read(data, up.type))
    except Exception as e:
        st.error(f"Could not read this file, so process it manually. ({type(e).__name__})")
        st.stop()
first, second = st.session_state[h]
conn = connect()

left, right = st.columns(2)
with left:
    if up.type == "application/pdf":
        st.pdf(data, height=800)
    else:
        st.image(data)
with right:
    if file_approved(conn, h):
        st.success("This file has been approved. It cannot be approved again.")
        st.stop()
    inv = {f: text(st.text_input(f.replace("_", " ").capitalize(),
                                 text(first.get(f)) or "", key=h + f)) for f in FIELDS}
    original = [{c: text(x.get(c)) for c in COLUMNS} for x in first.get("line_items") or []]
    table = st.data_editor(pd.DataFrame(original, columns=COLUMNS, dtype="string"),
                           num_rows="dynamic", hide_index=True, key=h + "lines")
    inv["line_items"] = [{c: text(x[c]) for c in COLUMNS} for x in table.to_dict("records")]

    reasons = hidden_text_reasons(data, up.type) + check(inv, conn)
    if first.get("document_type") != "invoice":
        reasons.append("This may not be an invoice")
    reasons += [f"AI is unsure about: {u}" for u in first.get("unsure_fields") or []]
    for f in ("vendor", "invoice_number", "invoice_date", "total"):
        a, b = first.get(f), second.get(f)
        if (money(a) != money(b)) if f == "total" else (norm(a) != norm(b)):
            reasons.append(f"Two AI reads disagree on {f}: {a!r} and {b!r}")
    changed = [f for f in FIELDS if inv[f] != text(first.get(f))]
    if inv["line_items"] != original:
        changed.append("line items")
    if changed:
        reasons.append("Edited by clerk: " + ", ".join(changed))

    unclear = is_blurry(data, up.type) or first.get("legibility") == "poor"
    if unclear:
        st.error("**Needs review: the scan is not clear.** Check it, then request a clearer "
                 "scan or image. It cannot be approved.\n\n"
                 + "\n".join(f"- {r}" for r in reasons))
        st.caption("Message to send to the supplier")
        st.code(f"The copy of invoice {inv['invoice_number'] or '(number unreadable)'} "
                "is not clear enough to process. Please send a sharp, complete scan or image.",
                language=None, wrap_lines=True)
        st.stop()
    blocked = any(r.startswith("Duplicate:") for r in reasons)
    note = ""
    if reasons:
        st.warning("**Needs review**\n\n" + "\n".join(f"- {r}" for r in reasons))
        if not blocked:
            note = st.text_input("What did you check against the original?", key=h + "note")
    else:
        st.success("**Ready to approve**")
    if st.button("Approve", type="primary",
                 disabled=blocked or bool(reasons and not note.strip())):
        approve(conn, h, inv, note)
        st.rerun()
