#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Ekonomika malé stavební firmy – MVP (v1.2)
Nové v 1.2:
- QR Platba (ČR) na fakturách: generuje kód z IBAN, částky (součet položek s DPH), VS a zprávy pro příjemce.
- Nastavení firmy (název, IČ, DIČ, adresa, IBAN, banka, logo).
- PDF i HTML export s hlavičkou a volitelným QR.
Závislosti: standardní knihovna; pro PDF `reportlab`, pro QR kód `qrcode` (+Pillow). Když chybí, aplikace běží dál (jen bez dané funkce).
"""
import os, io, sqlite3
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog

DB_FILE = "ekonomika.db"

def to_decimal(s: str) -> Decimal:
    s = (s or "").strip().replace(" ", "").replace(",", ".")
    try:
        return Decimal(s)
    except InvalidOperation:
        return Decimal("0")

def money_fmt(x) -> str:
    try:
        d = Decimal(str(x))
    except InvalidOperation:
        d = Decimal(0)
    return f"{d:.2f} Kč"

def cz_round(amount: Decimal) -> Decimal:
    return (amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))

class Database:
    def __init__(self, path: str = DB_FILE):
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self._migrate()

    def _migrate(self):
        c = self.conn.cursor()
        c.executescript(
            """
            PRAGMA foreign_keys = ON;
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                client TEXT,
                budget DECIMAL(12,2) NOT NULL DEFAULT 0,
                start_date TEXT,
                end_date TEXT,
                status TEXT NOT NULL DEFAULT 'aktivní'
            );
            CREATE TABLE IF NOT EXISTS transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
                tdate TEXT NOT NULL,
                type TEXT NOT NULL CHECK(type IN ('příjem','výdaj')),
                category TEXT,
                amount DECIMAL(12,2) NOT NULL,
                counterparty TEXT,
                note TEXT
            );
            CREATE TABLE IF NOT EXISTS invoices (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE SET NULL,
                number TEXT NOT NULL,
                issue_date TEXT NOT NULL,
                due_date TEXT,
                client TEXT,
                total DECIMAL(12,2) NOT NULL DEFAULT 0,
                vs TEXT,
                msg TEXT,
                paid INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS invoice_items (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                invoice_id INTEGER NOT NULL REFERENCES invoices(id) ON DELETE CASCADE,
                description TEXT NOT NULL,
                qty DECIMAL(12,3) NOT NULL,
                unit_price DECIMAL(12,2) NOT NULL,
                vat_rate DECIMAL(5,2) NOT NULL DEFAULT 21
            );
            CREATE TABLE IF NOT EXISTS company_profile (
                id INTEGER PRIMARY KEY CHECK (id=1),
                name TEXT,
                ico TEXT,
                dic TEXT,
                address TEXT,
                iban TEXT,
                bank TEXT,
                logo_path TEXT
            );
            INSERT OR IGNORE INTO company_profile(id, name) VALUES (1, 'STAVTE, s.r.o.');
            """
        )
        self.conn.commit()

    def get_company(self):
        return self.conn.execute("SELECT * FROM company_profile WHERE id=1").fetchone()

    def update_company(self, name, ico, dic, address, iban, bank, logo_path):
        self.conn.execute(
            "UPDATE company_profile SET name=?, ico=?, dic=?, address=?, iban=?, bank=?, logo_path=? WHERE id=1",
            (name, ico, dic, address, iban, bank, logo_path),
        )
        self.conn.commit()

    def add_job(self, name, client, budget):
        self.conn.execute("INSERT INTO jobs(name, client, budget) VALUES (?,?,?)", (name, client, float(budget)))
        self.conn.commit()

    def list_jobs(self):
        return self.conn.execute("SELECT * FROM jobs ORDER BY id DESC").fetchall()

    def delete_job(self, job_id):
        self.conn.execute("DELETE FROM jobs WHERE id=?", (job_id,))
        self.conn.commit()

    def add_tx(self, job_id, tdate, ttype, category, amount, counterparty, note):
        self.conn.execute(
            "INSERT INTO transactions(job_id, tdate, type, category, amount, counterparty, note) VALUES (?,?,?,?,?,?,?)",
            (job_id, tdate, ttype, category, float(amount), counterparty, note),
        )
        self.conn.commit()

    def add_invoice(self, job_id, number, issue_date, due_date, client, vs=None, msg=None):
        cur = self.conn.cursor()
        cur.execute(
            "INSERT INTO invoices(job_id, number, issue_date, due_date, client, total, vs, msg, paid) VALUES (?,?,?,?,?,?,?, ?, 0)",
            (job_id, number, issue_date, due_date, client, 0, vs, msg),
        )
        iid = cur.lastrowid
        self.conn.commit()
        return iid

    def add_invoice_item(self, invoice_id, description, qty, unit_price, vat_rate=21):
        self.conn.execute(
            "INSERT INTO invoice_items(invoice_id, description, qty, unit_price, vat_rate) VALUES (?,?,?,?,?)",
            (invoice_id, description, float(qty), float(unit_price), float(vat_rate)),
        )
        self.recalc_invoice_total(invoice_id)
        self.conn.commit()

    def recalc_invoice_total(self, invoice_id):
        row = self.conn.execute(
            "SELECT SUM(qty*unit_price*(1+vat_rate/100.0)) AS total FROM invoice_items WHERE invoice_id=?",
            (invoice_id,),
        ).fetchone()
        total = row["total"] or 0.0
        self.conn.execute("UPDATE invoices SET total=? WHERE id=?", (float(total), invoice_id))
        self.conn.commit()

    def list_invoices(self):
        return self.conn.execute(
            "SELECT i.*, j.name AS job_name FROM invoices i LEFT JOIN jobs j ON j.id=i.job_id ORDER BY i.id DESC"
        ).fetchall()

    def list_invoice_items(self, invoice_id):
        return self.conn.execute("SELECT * FROM invoice_items WHERE invoice_id=? ORDER BY id", (invoice_id,)).fetchall()

    def set_invoice_paid(self, invoice_id, paid: bool):
        self.conn.execute("UPDATE invoices SET paid=? WHERE id=?", (1 if paid else 0, invoice_id))
        self.conn.commit()

    def job_totals(self, job_id):
        row = self.conn.execute(
            """
            SELECT
                (SELECT COALESCE(SUM(amount),0) FROM transactions WHERE job_id=? AND type='příjem') AS income,
                (SELECT COALESCE(SUM(amount),0) FROM transactions WHERE job_id=? AND type='výdaj') AS expense
        """,
            (job_id, job_id),
        ).fetchone()
        return Decimal(str(row["income"] or 0)), Decimal(str(row["expense"] or 0))

def build_qr_payload(iban: str, amount_czk: Decimal, vs: str|None, msg: str|None) -> str:
    iban = (iban or "").replace(" ", "")
    if not iban:
        return ""
    parts = ["SPD*1.0", f"ACC:{iban}"]
    if amount_czk and amount_czk > 0:
        parts.append(f"AM:{cz_round(amount_czk)}")
        parts.append("CC:CZK")
    if vs: parts.append(f"X-VS:{vs}")
    if msg: parts.append(f"MSG:{msg[:60]}")
    return "*".join(parts)

def try_make_qr_png(payload: str):
    if not payload:
        return None
    try:
        import qrcode
        from PIL import Image
        import io as _io
        qr = qrcode.QRCode(version=1, box_size=6, border=2)
        qr.add_data(payload)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        bio = _io.BytesIO()
        img.save(bio, format="PNG")
        return bio.getvalue()
    except Exception:
        return None

class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Ekonomika malé stavební firmy – MVP")
        self.geometry("1220x780")
        self.db = Database()
        self._build_ui()

    def _build_ui(self):
        nb = ttk.Notebook(self)
        nb.pack(fill=tk.BOTH, expand=True)
        self.tab_jobs = ttk.Frame(nb)
        self.tab_tx = ttk.Frame(nb)
        self.tab_invoices = ttk.Frame(nb)
        self.tab_reports = ttk.Frame(nb)
        self.tab_settings = ttk.Frame(nb)
        nb.add(self.tab_jobs, text="Zakázky")
        nb.add(self.tab_tx, text="Příjmy/Výdaje")
        nb.add(self.tab_invoices, text="Fakturace")
        nb.add(self.tab_reports, text="Přehledy")
        nb.add(self.tab_settings, text="Nastavení firmy")
        self._build_jobs_tab(); self._build_tx_tab(); self._build_invoices_tab(); self._build_reports_tab(); self._build_settings_tab()

    def _build_jobs_tab(self):
        frm = self.tab_jobs; top = ttk.Frame(frm); top.pack(fill=tk.X, padx=10, pady=10)
        ttk.Label(top, text="Název zakázky").grid(row=0, column=0, sticky=tk.W)
        self.job_name = ttk.Entry(top, width=30); self.job_name.grid(row=0, column=1, padx=5)
        ttk.Label(top, text="Klient").grid(row=0, column=2, sticky=tk.W)
        self.job_client = ttk.Entry(top, width=25); self.job_client.grid(row=0, column=3, padx=5)
        ttk.Label(top, text="Rozpočet (Kč)").grid(row=0, column=4, sticky=tk.W)
        self.job_budget = ttk.Entry(top, width=12); self.job_budget.grid(row=0, column=5, padx=5)
        ttk.Button(top, text="Přidat zakázku", command=self.add_job).grid(row=0, column=6, padx=5)
        self.jobs_tv = ttk.Treeview(frm, columns=("id","name","client","budget","status","income","expense","profit","margin"), show="headings")
        for col, lbl, w in [("id","ID",60),("name","Zakázka",260),("client","Klient",180),("budget","Rozpočet",120),("status","Stav",90),("income","Příjmy",120),("expense","Výdaje",120),("profit","Zisk",120),("margin","Marže",90)]: self.jobs_tv.heading(col, text=lbl); self.jobs_tv.column(col, width=w, anchor=tk.W)
        self.jobs_tv.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        btns = ttk.Frame(frm); btns.pack(fill=tk.X, padx=10, pady=(0,10))
        ttk.Button(btns, text="Smazat vybranou", command=self.delete_selected_job).pack(side=tk.LEFT)
        ttk.Button(btns, text="Obnovit", command=self.refresh_jobs).pack(side=tk.LEFT, padx=8)
        self.refresh_jobs()

    def add_job(self):
        name = self.job_name.get().strip()
        if not name: messagebox.showwarning("Chybí název", "Zadejte název zakázky."); return
        client = self.job_client.get().strip()
        budget = to_decimal(self.job_budget.get())
        self.db.add_job(name, client, budget)
        self.job_name.delete(0, tk.END); self.job_client.delete(0, tk.END); self.job_budget.delete(0, tk.END)
        self.refresh_jobs()

    def refresh_jobs(self):
        for i in self.jobs_tv.get_children(): self.jobs_tv.delete(i)
        for row in self.db.list_jobs():
            income, expense = self.db.job_totals(row["id"]); profit = income - expense; margin = (profit / income * Decimal(100)) if income > 0 else Decimal(0)
            self.jobs_tv.insert("", tk.END, values=(row["id"], row["name"], row["client"], money_fmt(row["budget"]), row["status"], money_fmt(income), money_fmt(expense), money_fmt(profit), f"{margin:.1f}%"))

    def delete_selected_job(self):
        sel = self.jobs_tv.selection(); if not sel: return
        job_id = int(self.jobs_tv.item(sel[0], 'values')[0])
        if messagebox.askyesno("Smazat", "Opravdu smazat vybranou zakázku včetně pohybů a faktur?"):
            self.db.delete_job(job_id); self.refresh_jobs(); self.refresh_tx(); self.refresh_invoices(); self.refresh_reports()

    def _build_tx_tab(self):
        frm = self.tab_tx; top = ttk.Frame(frm); top.pack(fill=tk.X, padx=10, pady=10)
        ttk.Label(top, text="Zakázka").grid(row=0, column=0, sticky=tk.W)
        self.tx_job = ttk.Combobox(top, width=28, state="readonly"); self.tx_job.grid(row=0, column=1, padx=5)
        ttk.Label(top, text="Datum (YYYY-MM-DD)").grid(row=0, column=2, sticky=tk.W)
        self.tx_date = ttk.Entry(top, width=12); self.tx_date.insert(0, str(date.today())); self.tx_date.grid(row=0, column=3, padx=5)
        ttk.Label(top, text="Typ").grid(row=0, column=4, sticky=tk.W)
        self.tx_type = ttk.Combobox(top, values=["příjem","výdaj"], width=8, state="readonly"); self.tx_type.set("výdaj"); self.tx_type.grid(row=0, column=5, padx=5)
        ttk.Label(top, text="Kategorie").grid(row=0, column=6, sticky=tk.W)
        self.tx_cat = ttk.Entry(top, width=14); self.tx_cat.grid(row=0, column=7, padx=5)
        ttk.Label(top, text="Částka (Kč)").grid(row=0, column=8, sticky=tk.W)
        self.tx_amount = ttk.Entry(top, width=12); self.tx_amount.grid(row=0, column=9, padx=5)
        ttk.Label(top, text="Protiúčet / Dodavatel").grid(row=1, column=0, sticky=tk.W, pady=6)
        self.tx_counterparty = ttk.Entry(top, width=28); self.tx_counterparty.grid(row=1, column=1, padx=5, pady=6)
        ttk.Label(top, text="Poznámka").grid(row=1, column=2, sticky=tk.W)
        self.tx_note = ttk.Entry(top, width=50); self.tx_note.grid(row=1, column=3, columnspan=5, padx=5)
        ttk.Button(top, text="Přidat záznam", command=self.add_tx).grid(row=1, column=8, columnspan=2, padx=5)
        self.tx_tv = ttk.Treeview(frm, columns=("id","job","date","type","category","amount","counterparty","note"), show="headings")
        for col, lbl, w in [("id","ID",60),("job","Zakázka",260),("date","Datum",110),("type","Typ",80),("category","Kategorie",160),("amount","Částka",110),("counterparty","Protiúčet/Dodavatel",200),("note","Poznámka",260)]: self.tx_tv.heading(col, text=lbl); self.tx_tv.column(col, width=w, anchor=tk.W)
        self.tx_tv.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        btns = ttk.Frame(frm); btns.pack(fill=tk.X, padx=10, pady=(0,10))
        ttk.Button(btns, text="Smazat vybraný", command=self.delete_selected_tx).pack(side=tk.LEFT)
        ttk.Button(btns, text="Obnovit", command=self.refresh_tx).pack(side=tk.LEFT, padx=8)
        self.refresh_tx_jobs_combo(); self.refresh_tx()

    def refresh_tx_jobs_combo(self):
        jobs = self.db.list_jobs()
        self.jobs_map = {f"{r['id']} – {r['name']}": r['id'] for r in jobs}
        self.tx_job['values'] = list(self.jobs_map.keys())
        if jobs and not self.tx_job.get(): self.tx_job.set(next(iter(self.jobs_map.keys())))

    def add_tx(self):
        if not self.tx_job.get(): messagebox.showwarning("Chybí zakázka", "Vyberte zakázku."); return
        job_id = self.jobs_map[self.tx_job.get()]
        tdate = self.tx_date.get().strip() or str(date.today()); ttype = self.tx_type.get()
        category = self.tx_cat.get().strip(); amount = to_decimal(self.tx_amount.get())
        counterparty = self.tx_counterparty.get().strip(); note = self.tx_note.get().strip()
        if amount == 0: messagebox.showwarning("Chybná částka", "Zadejte nenulovou částku."); return
        self.db.add_tx(job_id, tdate, ttype, category, amount, counterparty, note)
        self.tx_amount.delete(0, tk.END); self.tx_note.delete(0, tk.END)
        self.refresh_jobs(); self.refresh_tx(); self.refresh_reports()

    def refresh_tx(self):
        for i in self.tx_tv.get_children(): self.tx_tv.delete(i)
        cur = self.db.conn.execute("""
            SELECT t.*, j.name AS job_name
            FROM transactions t JOIN jobs j ON j.id=t.job_id
            ORDER BY t.tdate DESC, t.id DESC LIMIT 500
        """)
        for r in cur:
            self.tx_tv.insert("", tk.END, values=(r["id"], f"{r['job_id']} – {r['job_name']}", r["tdate"], r["type"], r["category"], money_fmt(r["amount"]), r["counterparty"], r["note"]))

    def delete_selected_tx(self):
        sel = self.tx_tv.selection(); if not sel: return
        tx_id = int(self.tx_tv.item(sel[0], 'values')[0])
        if messagebox.askyesno("Smazat", "Opravdu smazat vybraný záznam?"):
            self.db.conn.execute("DELETE FROM transactions WHERE id=?", (tx_id,)); self.db.conn.commit()
            self.refresh_tx(); self.refresh_jobs(); self.refresh_reports()

    def _build_invoices_tab(self):
        frm = self.tab_invoices; top = ttk.Frame(frm); top.pack(fill=tk.X, padx=10, pady=10)
        ttk.Label(top, text="Zakázka").grid(row=0, column=0, sticky=tk.W)
        self.inv_job = ttk.Combobox(top, width=28, state="readonly"); self.inv_job.grid(row=0, column=1, padx=5)
        ttk.Label(top, text="Číslo faktury").grid(row=0, column=2, sticky=tk.W)
        self.inv_number = ttk.Entry(top, width=16); self.inv_number.grid(row=0, column=3, padx=5)
        ttk.Label(top, text="Datum vystavení (YYYY-MM-DD)").grid(row=0, column=4, sticky=tk.W)
        self.inv_issue = ttk.Entry(top, width=12); self.inv_issue.insert(0, str(date.today())); self.inv_issue.grid(row=0, column=5, padx=5)
        ttk.Label(top, text="Splatnost (YYYY-MM-DD)").grid(row=0, column=6, sticky=tk.W)
        self.inv_due = ttk.Entry(top, width=12); self.inv_due.grid(row=0, column=7, padx=5)
        ttk.Label(top, text="Odběratel (text na faktuře)").grid(row=1, column=0, sticky=tk.W, pady=6)
        self.inv_client = ttk.Entry(top, width=50); self.inv_client.grid(row=1, column=1, columnspan=3, padx=5, pady=6, sticky=tk.W)
        ttk.Label(top, text="Variabilní symbol (VS)").grid(row=1, column=4, sticky=tk.W)
        self.inv_vs = ttk.Entry(top, width=16); self.inv_vs.grid(row=1, column=5, padx=5)
        ttk.Label(top, text="Zpráva pro příjemce").grid(row=1, column=6, sticky=tk.W)
        self.inv_msg = ttk.Entry(top, width=22); self.inv_msg.grid(row=1, column=7, padx=5)
        ttk.Button(top, text="Vystavit fakturu", command=self.create_invoice).grid(row=1, column=8, padx=5)
        self.inv_tv = ttk.Treeview(frm, columns=("id","job","number","issue","due","client","total","paid"), show="headings")
        for col, lbl, w in [("id","ID",60),("job","Zakázka",260),("number","Číslo",140),("issue","Vystavení",110),("due","Splatnost",110),("client","Odběratel",260),("total","Celkem",110),("paid","Uhraz.",80)]: self.inv_tv.heading(col, text=lbl); self.inv_tv.column(col, width=w, anchor=tk.W)
        self.inv_tv.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        btns = ttk.Frame(frm); btns.pack(fill=tk.X, padx=10, pady=(0,10))
        ttk.Button(btns, text="Přidat položky", command=self.add_items_to_selected_invoice).pack(side=tk.LEFT)
        ttk.Button(btns, text="Označit jako uhrazenou", command=self.mark_invoice_paid).pack(side=tk.LEFT, padx=8)
        ttk.Button(btns, text="Exportovat (PDF/HTML)", command=self.export_selected_invoice).pack(side=tk.LEFT, padx=8)
        ttk.Button(btns, text="Smazat", command=self.delete_selected_invoice).pack(side=tk.LEFT, padx=8)
        ttk.Button(btns, text="Obnovit", command=self.refresh_invoices).pack(side=tk.LEFT, padx=8)
        self.refresh_invoices_jobs_combo(); self.refresh_invoices()

    def refresh_invoices_jobs_combo(self):
        jobs = self.db.list_jobs()
        self.inv_jobs_map = {f"{r['id']} – {r['name']}": r['id'] for r in jobs}
        self.inv_job['values'] = list(self.inv_jobs_map.keys())
        if jobs and not self.inv_job.get(): self.inv_job.set(next(iter(self.inv_jobs_map.keys())))

    def create_invoice(self):
        if not self.inv_job.get(): messagebox.showwarning("Chybí zakázka", "Vyberte zakázku."); return
        job_id = self.inv_jobs_map[self.inv_job.get()]
        number = self.inv_number.get().strip() or self.suggest_invoice_number()
        issue = self.inv_issue.get().strip() or str(date.today())
        due = self.inv_due.get().strip()
        client = self.inv_client.get().strip()
        vs = self.inv_vs.get().strip() or None
        msg = self.inv_msg.get().strip() or None
        iid = self.db.add_invoice(job_id, number, issue, due, client, vs, msg)
        self.refresh_invoices()
        if messagebox.askyesno("Položky", "Faktura vytvořena. Chcete hned přidat položky?"):
            self.add_items_dialog(iid)

    def suggest_invoice_number(self) -> str:
        y = date.today().year
        cur = self.db.conn.execute("SELECT COUNT(*) AS n FROM invoices WHERE number LIKE ?", (f"{y}-%",)); n = (cur.fetchone()["n"] or 0) + 1
        return f"{y}-{n:03d}"

    def refresh_invoices(self):
        for i in self.inv_tv.get_children(): self.inv_tv.delete(i)
        for r in self.db.list_invoices():
            self.inv_tv.insert("", tk.END, values=(r["id"], f"{r['job_id']} – {r['job_name']}", r["number"], r["issue_date"], r["due_date"], r["client"], money_fmt(r["total"]), "Ano" if r["paid"] else "Ne"))

    def add_items_to_selected_invoice(self):
        sel = self.inv_tv.selection(); if not sel: return
        iid = int(self.inv_tv.item(sel[0], 'values')[0])
        self.add_items_dialog(iid); self.refresh_invoices()

    def add_items_dialog(self, invoice_id: int):
        while True:
            desc = simpledialog.askstring("Položka", "Popis položky:", parent=self); if not desc: break
            qty = simpledialog.askstring("Množství", "Množství:", parent=self);  if qty is None: break
            unit_price = simpledialog.askstring("Jedn. cena (Kč)", "Jednotková cena (Kč):", parent=self);  if unit_price is None: break
            vat = simpledialog.askstring("DPH %", "Sazba DPH (%):", parent=self);  vat = vat if vat is not None else "21"
            self.db.add_invoice_item(invoice_id, desc, to_decimal(qty), to_decimal(unit_price), to_decimal(vat))
            if not messagebox.askyesno("Další položka", "Přidat další položku?"): break

    def mark_invoice_paid(self):
        sel = self.inv_tv.selection(); if not sel: return
        iid = int(self.inv_tv.item(sel[0], 'values')[0])
        self.db.set_invoice_paid(iid, True); self.refresh_invoices()

    def _company_header_lines(self):
        c = self.db.get_company()
        lines = []; 
        if c["name"]: lines.append(c["name"])
        if c["ico"] or c["dic"]: lines.append(f"IČ: {c['ico'] or ''}   DIČ: {c['dic'] or ''}".strip())
        if c["address"]: lines.append(c["address"])
        if c["iban"] or c["bank"]: lines.append(f"IBAN: {c['iban'] or ''}   {c['bank'] or ''}".strip())
        return lines, (c["logo_path"] or ""), (c["iban"] or "")

    def export_selected_invoice(self):
        sel = self.inv_tv.selection(); if not sel: return
        iid = int(self.inv_tv.item(sel[0], 'values')[0])
        path = filedialog.asksaveasfilename(defaultextension=".pdf", filetypes=[("PDF",".pdf"),("HTML",".html")], title="Uložit fakturu jako…")
        if not path: return
        ext = os.path.splitext(path)[1].lower()
        if ext == ".pdf":
            if not self.export_invoice_pdf(iid, path):
                messagebox.showinfo("Export", "Balík reportlab/qrcode není nainstalován. Uložím HTML.")
                self.export_invoice_html(iid, os.path.splitext(path)[0]+".html")
        else:
            self.export_invoice_html(iid, path)
            messagebox.showinfo("Export", f"Uloženo: {path}")

    def export_invoice_html(self, invoice_id: int, path: str):
        import base64
        inv = self.db.conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        items = self.db.list_invoice_items(invoice_id)
        header_lines, logo_path, iban = self._company_header_lines()
        rows = "".join(f"<tr><td>{i['description']}</td><td style='text-align:right'>{i['qty']}</td><td style='text-align:right'>{i['unit_price']:.2f}</td><td style='text-align:right'>{i['vat_rate']:.0f}%</td><td style='text-align:right'>{i['qty']*i['unit_price']*(1+i['vat_rate']/100):.2f}</td></tr>" for i in items)
        total = sum((i['qty']*i['unit_price']*(1+i['vat_rate']/100) for i in items), start=0.0)
        total_dec = cz_round(Decimal(str(total)))
        payload = build_qr_payload(iban, total_dec, inv["vs"], inv["msg"])
        qr_png = try_make_qr_png(payload)
        qr_img_tag = f"<img src='data:image/png;base64,{base64.b64encode(qr_png).decode('ascii')}' style='height:140px'>" if qr_png else ""
        logo_tag = f"<img src='{logo_path}' style='height:60px'>" if logo_path and os.path.exists(logo_path) else ""
        header_html = "<br>".join(header_lines)
        vs_line = f"VS: {inv['vs']}" if inv["vs"] else ""
        msg_line = f"Zpráva: {inv['msg']}" if inv["msg"] else ""
        html = f"""
        <html><meta charset='utf-8'><body>
        <table width='100%' cellspacing='0' cellpadding='4'>
        <tr><td>{logo_tag}</td><td style='text-align:right'>
        <div style='font-weight:bold;font-size:18px'>Faktura {inv['number']}</div>
        <div>Vystavení: {inv['issue_date']} &nbsp; Splatnost: {inv['due_date'] or ''}</div>
        </td></tr></table><hr>
        <table width='100%' cellspacing='0' cellpadding='2'>
        <tr><td width='60%' valign='top'><div style='font-weight:bold'>Dodavatel</div><div>{header_html}</div></td>
        <td width='40%' valign='top'><div style='font-weight:bold'>Odběratel</div><div>{(inv['client'] or '').replace(chr(10), '<br>')}</div></td></tr></table><br>
        <table border='1' cellspacing='0' cellpadding='6' width='100%' style='border-collapse:collapse'>
        <tr><th>Popis</th><th>Množství</th><th>Jedn. cena</th><th>DPH</th><th>Celkem s DPH</th></tr>
        {rows}
        <tr><td colspan='4' style='text-align:right'><b>Celkem</b></td><td style='text-align:right'><b>{total_dec:.2f} Kč</b></td></tr>
        </table><br>
        <table width='100%'><tr><td>{vs_line}<br>{msg_line}</td><td style='text-align:right'>{qr_img_tag}</td></tr></table>
        </body></html>"""
        with open(path, "w", encoding="utf-8") as f: f.write(html)

    def export_invoice_pdf(self, invoice_id: int, path: str) -> bool:
        try:
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.units import mm
            from reportlab.pdfgen import canvas
            from reportlab.lib.utils import ImageReader
            import io, base64
        except Exception:
            return False
        inv = self.db.conn.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
        items = self.db.list_invoice_items(invoice_id)
        header_lines, logo_path, iban = self._company_header_lines()
        total = Decimal("0")
        for it in items:
            total += Decimal(str(it['qty'])) * Decimal(str(it['unit_price'])) * (Decimal("1") + Decimal(str(it['vat_rate']))/Decimal("100"))
        total = cz_round(total)
        payload = build_qr_payload(iban, total, inv["vs"], inv["msg"])
        qr_png = try_make_qr_png(payload)

        c = canvas.Canvas(path, pagesize=A4); w, h = A4; y = h - 20*mm
        if logo_path and os.path.exists(logo_path):
            try: c.drawImage(ImageReader(logo_path), 20*mm, y-15*mm, width=40*mm, height=15*mm, preserveAspectRatio=True, mask='auto')
            except Exception: pass
        c.setFont("Helvetica-Bold", 16); c.drawRightString(190*mm, y, f"Faktura {inv['number']}"); y -= 8*mm
        c.setFont("Helvetica", 10); c.drawRightString(190*mm, y, f"Vystavení: {inv['issue_date']}   Splatnost: {inv['due_date'] or ''}"); y -= 12*mm
        c.setFont("Helvetica-Bold", 11); c.drawString(20*mm, y, "Dodavatel"); c.drawString(110*mm, y, "Odběratel"); y -= 5*mm
        c.setFont("Helvetica", 10)
        dy = y
        for line in header_lines:
            for sub in str(line).splitlines():
                c.drawString(20*mm, dy, sub); dy -= 5*mm
        dy2 = y
        for line in (inv["client"] or "").splitlines():
            c.drawString(110*mm, dy2, line); dy2 -= 5*mm
        y = min(dy, dy2) - 8*mm
        c.setFont("Helvetica-Bold", 10); cols = [20,110,135,155,180]; headers = ["Popis","Množ.","Jedn. cena","DPH","Celkem s DPH"]
        for i, htxt in enumerate(headers): c.drawString(cols[i]*mm, y, htxt)
        y -= 6*mm; c.setFont("Helvetica", 10)
        for it in items:
            if y < 40*mm:
                c.showPage(); y = h - 30*mm; c.setFont("Helvetica-Bold", 10)
                for i, htxt in enumerate(headers): c.drawString(cols[i]*mm, y, htxt)
                y -= 6*mm; c.setFont("Helvetica", 10)
            line_total = Decimal(str(it['qty'])) * Decimal(str(it['unit_price'])) * (Decimal("1") + Decimal(str(it['vat_rate']))/Decimal("100"))
            texts = [str(it['description']), f"{Decimal(str(it['qty']))}", f"{Decimal(str(it['unit_price'])):.2f}", f"{Decimal(str(it['vat_rate'])):.0f}%", f"{line_total:.2f} Kč"]
            for i, t in enumerate(texts): c.drawString(cols[i]*mm, y, t)
            y -= 6*mm
        y -= 6*mm; c.setFont("Helvetica-Bold", 12); c.drawRightString(190*mm, y, f"Celkem: {total:.2f} Kč"); y -= 18*mm
        if qr_png:
            try:
                import io; bio = io.BytesIO(qr_png)
                c.drawImage(ImageReader(bio), 155*mm, y-30*mm, width=30*mm, height=30*mm, preserveAspectRatio=True, mask='auto')
            except Exception: pass
        if inv["vs"] or inv["msg"]:
            c.setFont("Helvetica", 10)
            if inv["vs"]: c.drawString(20*mm, y, f"VS: {inv['vs']}"); y -= 5*mm
            if inv["msg"]: c.drawString(20*mm, y, f"Zpráva: {inv['msg']}")
        c.save(); return True

    def _build_reports_tab(self):
        frm = self.tab_reports; top = ttk.Frame(frm); top.pack(fill=tk.X, padx=10, pady=10)
        ttk.Button(top, text="Přepočítat přehled", command=self.refresh_reports).pack(side=tk.LEFT)
        self.rep_tv = ttk.Treeview(frm, columns=("id","name","budget","income","expense","profit","margin","overrun"), show="headings")
        for col, lbl, w in [("id","ID",60),("name","Zakázka",300),("budget","Rozpočet",120),("income","Příjmy",120),("expense","Výdaje",120),("profit","Zisk",120),("margin","Marže",100),("overrun","Překročení rozpočtu",190)]: self.rep_tv.heading(col, text=lbl); self.rep_tv.column(col, width=w, anchor=tk.W)
        self.rep_tv.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)
        ttk.Label(frm, text="Pozn.: Překročení rozpočtu = max(0, skutečné náklady – rozpočet). Marže = (příjmy – výdaje) / příjmy.").pack(anchor=tk.W, padx=12, pady=(0,10))
        self.refresh_reports()

    def refresh_reports(self):
        for i in self.rep_tv.get_children(): self.rep_tv.delete(i)
        for r in self.db.list_jobs():
            income, expense = self.db.job_totals(r["id"]); profit = income - expense; margin = (profit / income * Decimal(100)) if income > 0 else Decimal(0)
            overrun = max(Decimal(0), expense - Decimal(str(r["budget"] or 0)))
            self.rep_tv.insert("", tk.END, values=(r["id"], r["name"], money_fmt(r["budget"]), money_fmt(income), money_fmt(expense), money_fmt(profit), f"{margin:.1f}%", money_fmt(overrun)))

    def _build_settings_tab(self):
        frm = self.tab_settings; pad = {'padx':6, 'pady':6}; c = self.db.get_company(); row = 0
        ttk.Label(frm, text="Název firmy").grid(row=row, column=0, sticky=tk.W, **pad)
        self.set_name = ttk.Entry(frm, width=50); self.set_name.insert(0, c["name"] or ""); self.set_name.grid(row=row, column=1, sticky=tk.W, **pad); row+=1
        ttk.Label(frm, text="IČ").grid(row=row, column=0, sticky=tk.W, **pad)
        self.set_ico = ttk.Entry(frm, width=30); self.set_ico.insert(0, c["ico"] or ""); self.set_ico.grid(row=row, column=1, sticky=tk.W, **pad); row+=1
        ttk.Label(frm, text="DIČ").grid(row=row, column=0, sticky=tk.W, **pad)
        self.set_dic = ttk.Entry(frm, width=30); self.set_dic.insert(0, c["dic"] or ""); self.set_dic.grid(row=row, column=1, sticky=tk.W, **pad); row+=1
        ttk.Label(frm, text="Adresa (více řádků povoleno)").grid(row=row, column=0, sticky=tk.NW, **pad)
        self.set_address = tk.Text(frm, width=50, height=4); self.set_address.insert("1.0", c["address"] or ""); self.set_address.grid(row=row, column=1, sticky=tk.W, **pad); row+=1
        ttk.Label(frm, text="IBAN").grid(row=row, column=0, sticky=tk.W, **pad)
        self.set_iban = ttk.Entry(frm, width=40); self.set_iban.insert(0, c["iban"] or ""); self.set_iban.grid(row=row, column=1, sticky=tk.W, **pad); row+=1
        ttk.Label(frm, text="Banka").grid(row=row, column=0, sticky=tk.W, **pad)
        self.set_bank = ttk.Entry(frm, width=40); self.set_bank.insert(0, c["bank"] or ""); self.set_bank.grid(row=row, column=1, sticky=tk.W, **pad); row+=1
        ttk.Label(frm, text="Logo (obrázek)").grid(row=row, column=0, sticky=tk.W, **pad)
        self.set_logo = ttk.Entry(frm, width=50); self.set_logo.insert(0, c["logo_path"] or ""); self.set_logo.grid(row=row, column=1, sticky=tk.W, **pad)
        ttk.Button(frm, text="Vybrat…", command=self._pick_logo).grid(row=row, column=2, sticky=tk.W, **pad); row+=1
        ttk.Button(frm, text="Uložit nastavení", command=self.save_company).grid(row=row, column=1, sticky=tk.W, **pad)
        ttk.Label(frm, text="Pozn.: QR Platba vyžaduje IBAN; VS a zprávu doplníte při vystavení faktury.").grid(row=row+1, column=1, sticky=tk.W, **pad)

    def _pick_logo(self):
        path = filedialog.askopenfilename(title="Vyberte logo", filetypes=[("Obrázky","*.png;*.jpg;*.jpeg;*.bmp;*.gif"),("Vše","*.*")])
        if path: self.set_logo.delete(0, tk.END); self.set_logo.insert(0, path)

    def save_company(self):
        self.db.update_company(
            self.set_name.get().strip(), self.set_ico.get().strip(), self.set_dic.get().strip(),
            self.set_address.get("1.0", tk.END).strip(), self.set_iban.get().strip(),
            self.set_bank.get().strip(), self.set_logo.get().strip(),
        ); messagebox.showinfo("Uloženo", "Nastavení firmy bylo uloženo.")

if __name__ == "__main__":
    App().mainloop()
