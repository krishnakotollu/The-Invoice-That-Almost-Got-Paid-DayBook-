"""Plain-Python validation. check() returns readable reasons; [] means nothing failed."""
import re
from datetime import date, datetime
from decimal import Decimal
from db import all_invoices

TOL = Decimal("0.05")
REQUIRED = ("vendor", "invoice_number", "invoice_date", "total")
DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d.%m.%Y",
                "%d %b %Y", "%d %B %Y", "%d-%b-%Y")

def money(v):
    s = re.sub(r"^(INR|Rs\.?|₹|\$|£|€)\s*", "", str(v).strip(), flags=re.I)
    if not re.fullmatch(r"-?(\d+|\d{1,3}(,\d{2,3})*,\d{3})(\.\d+)?", s):
        return None
    return Decimal(s.replace(",", ""))

def day(v):
    """Day-first (assumed Indian convention)."""
    for f in DATE_FORMATS:
        try:
            return datetime.strptime(str(v).strip(), f).date()
        except ValueError:
            pass
    return None

def ambiguous(v):
    m = re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-]\d{4}", str(v).strip())
    return bool(m) and int(m[1]) <= 12 and int(m[2]) <= 12 and int(m[1]) != int(m[2])

def norm(v):
    return re.sub(r"[\W_]", "", str(v or "").casefold())

def one_edit(a, b):
    """One character changed, added, removed, or two neighbours swapped."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    i = 0
    while i < min(len(a), len(b)) and a[i] == b[i]:
        i += 1
    if len(a) != len(b):
        short, long = sorted((a, b), key=len)
        return short[i:] == long[i + 1:]
    swapped = a[i+2:] == b[i+2:] and a[i:i+2] == b[i:i+2][::-1]
    return a[i+1:] == b[i+1:] or swapped

def lookalike(s):
    return s.translate(str.maketrans("oilsb", "01158"))

def check_amounts(inv):
    lines = inv.get("line_items") or []
    amounts = [money(x.get("amount")) for x in lines]
    if not lines or None in amounts:
        return ["Line items are missing or unreadable, so the total cannot be verified"]
    out = []
    for n, x in enumerate(lines, 1):
        q, p = money(x.get("quantity")), money(x.get("unit_price"))
        if None not in (q, p) and abs(q * p - amounts[n-1]) > TOL:
            out.append(f"Line {n}: {q} x {p} is not {amounts[n-1]}")
    values = {}
    for k in ("subtotal", "tax", "discount", "total"):
        raw = inv.get(k)
        values[k] = None if raw in (None, "") else money(raw)
        if raw not in (None, "") and values[k] is None:
            out.append(f"Cannot read {k}: {raw!r}")
    lines_sum, total = sum(amounts), values["total"]
    if values["subtotal"] is not None and abs(values["subtotal"] - lines_sum) > TOL:
        out.append(f"Lines add to {lines_sum}, but subtotal says {values['subtotal']}")
    if total is not None:
        expected = lines_sum + (values["tax"] or 0) - abs(values["discount"] or 0)
        if abs(expected - total) > TOL:
            out.append(f"Lines + tax - discount = {expected}, but total says {total}")
        if total <= 0:
            out.append("Total is zero or negative")
    return out

def check_dates(inv, today):
    out, parsed = [], {}
    for k in ("invoice_date", "due_date"):
        raw = inv.get(k)
        if not raw:
            continue
        parsed[k] = day(raw)
        if parsed[k] is None:
            out.append(f"Cannot read {k}: {raw!r}")
        elif ambiguous(raw):
            out.append(f"{k} {raw!r} could be day/month or month/day")
    issued, due = parsed.get("invoice_date"), parsed.get("due_date")
    if issued and issued > today:
        out.append("Invoice date is in the future")
    if issued and (today - issued).days > 365:
        out.append("Invoice is more than a year old")
    if issued and due and due < issued:
        out.append("Due date is before the invoice date")
    return out

def check_duplicates(inv, rows):
    out = []
    num, total = norm(inv.get("invoice_number")), money(inv.get("total"))
    issued = day(inv.get("invoice_date"))
    for r in rows:
        v1, v2 = norm(inv.get("vendor")), norm(r["vendor"])
        if not (v1 and v2 and (v1 == v2 or one_edit(v1, v2))):
            continue
        old = norm(r["invoice_number"])
        same_total = total is not None and total == money(r["total"])
        same_date = issued is not None and issued == day(r["invoice_date"])
        ref = f"saved invoice {r['invoice_number']} from {r['vendor']}"
        if num and num == old:
            out.append(f"Duplicate: same number as {ref}")
        elif num and lookalike(num) == lookalike(old):
            out.append(f"Near-duplicate: number differs only by look-alike characters from {ref}")
        elif num and one_edit(num, old) and (same_total or same_date):
            why = "total" if same_total else "date"
            out.append(f"Near-duplicate: number is one edit from {ref}, with the same {why}")
        elif same_total and same_date:
            out.append(f"Possible duplicate: same total and date as {ref}")
    return out

def check(inv, conn, today=None):
    out = [f"Required field missing: {k}" for k in REQUIRED if inv.get(k) in (None, "")]
    return (out + check_amounts(inv) + check_dates(inv, today or date.today())
            + check_duplicates(inv, all_invoices(conn)))
