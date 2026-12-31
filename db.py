import json
import sqlite3

def connect(path="invoices.db"):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS invoices("
                 "vendor TEXT, invoice_number TEXT, invoice_date TEXT, total TEXT)")
    return conn

def save(conn, inv):
    with conn:
        conn.execute("INSERT INTO invoices VALUES(?,?,?,?)", tuple(
            inv.get(k) for k in ("vendor", "invoice_number", "invoice_date", "total")))

def all_invoices(conn):
    return conn.execute("SELECT * FROM invoices").fetchall()

def init_approvals(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS approvals(hash TEXT PRIMARY KEY, data TEXT,"
                 " note TEXT, at TEXT DEFAULT CURRENT_TIMESTAMP)")

def file_approved(conn, h):
    init_approvals(conn)
    return conn.execute("SELECT 1 FROM approvals WHERE hash=?", (h,)).fetchone() is not None

def approve(conn, h, inv, note):
    init_approvals(conn)
    with conn:  # one transaction: both rows or neither
        conn.execute("INSERT INTO approvals(hash,data,note) VALUES(?,?,?)",
                     (h, json.dumps(inv), note))
        conn.execute("INSERT INTO invoices VALUES(?,?,?,?)", tuple(
            inv.get(k) for k in ("vendor", "invoice_number", "invoice_date", "total")))
