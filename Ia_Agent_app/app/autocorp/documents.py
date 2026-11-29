"""Devis et factures PDF (Tunisie), générés en code à partir des montants calculés — hors ligne.

Les chiffres viennent exclusivement du devis calculé (pricing.py) : aucun montant n'est recalculé
ni rédigé par l'IA. La facture reprend À L'IDENTIQUE le devis accepté par le client.

Profil de l'entreprise (raison sociale, matricule fiscal, RC, adresse, RIB…) : page Tarifs & devis,
stocké en base (settings `company_profile`).
"""
from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Optional

from fpdf import FPDF

from app.autocorp import db
from app.autocorp.pricing import decimals, money

DOCS = Path(__file__).with_name("runs") / "documents"
PROFILE_KEY = "company_profile"
PROFILE_FIELDS = {
    "name": "Raison sociale", "legal_form": "Forme juridique", "tax_id": "Matricule fiscal",
    "trade_register": "Registre de commerce", "address": "Adresse", "city": "Ville",
    "phone": "Téléphone", "email": "E-mail", "bank": "Banque", "rib": "RIB",
    "payment_terms_days": "Délai de paiement (jours)",
}
DEFAULT_PROFILE = {"name": "PRINTFLOW", "legal_form": "", "tax_id": "", "trade_register": "", "address": "",
                   "city": "", "phone": "", "email": "", "bank": "", "rib": "", "payment_terms_days": 30}
FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts"]


# ── profil ────────────────────────────────────────────────────────────────────

def get_profile() -> Dict[str, Any]:
    return {**DEFAULT_PROFILE, **(db.get_setting(PROFILE_KEY, {}) or {})}


def save_profile(p: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(DEFAULT_PROFILE)
    for k in PROFILE_FIELDS:
        if k == "payment_terms_days":
            try:
                out[k] = max(0, min(int(p.get(k) or 0), 365))
            except (TypeError, ValueError):
                raise ValueError("délai de paiement : nombre de jours attendu")
        else:
            out[k] = str(p.get(k) or "").strip()[:200]
    if not out["name"]:
        raise ValueError("raison sociale obligatoire")
    db.set_setting(PROFILE_KEY, out)
    return out


def missing_profile(p: Dict[str, Any]) -> list:
    return [PROFILE_FIELDS[k] for k in ("tax_id", "address", "rib") if not p.get(k)]


# ── montant en toutes lettres (dinars / millimes) ────────────────────────────

_U = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit", "neuf", "dix", "onze", "douze",
      "treize", "quatorze", "quinze", "seize"]
_T = {20: "vingt", 30: "trente", 40: "quarante", 50: "cinquante", 60: "soixante"}


def _lt100(n: int) -> str:
    if n <= 16:
        return _U[n]
    if n < 20:
        return "dix-" + _U[n - 10]
    if n < 70:
        t, u = divmod(n, 10)
        base = _T[t * 10]
        return base if u == 0 else base + (" et un" if u == 1 else "-" + _U[u])
    if n < 80:
        return "soixante" + (" et onze" if n == 71 else "-" + _lt100(n - 60))
    if n == 80:
        return "quatre-vingts"
    return "quatre-vingt-" + _lt100(n - 80)


def _lt1000(n: int) -> str:
    c, r = divmod(n, 100)
    if c == 0:
        return _lt100(r)
    head = "cent" if c == 1 else _U[c] + " cent" + ("s" if r == 0 else "")
    return head if r == 0 else head + " " + _lt100(r)


def in_words(n: int) -> str:
    if n == 0:
        return "zéro"
    parts = []
    m, r = divmod(n, 1_000_000)
    if m:
        parts.append(("un million" if m == 1 else _lt1000(m) + " millions"))
    k, r = divmod(r, 1000)
    if k:
        parts.append("mille" if k == 1 else _lt1000(k).replace("cents", "cent") + " mille")
    if r:
        parts.append(_lt1000(r))
    return " ".join(parts)


def amount_in_words(x: float, currency: str = "TND") -> str:
    d = decimals(currency)
    whole = int(round(x * 10 ** d)) // 10 ** d
    frac = int(round(x * 10 ** d)) % 10 ** d
    unit, sub = ("dinar", "millime") if currency.upper() == "TND" else ("unité", "centime")
    s = f"{in_words(whole)} {unit}{'s' if whole > 1 else ''}"
    if frac:
        s += f" et {in_words(frac)} {sub}{'s' if frac > 1 else ''}"
    return s[0].upper() + s[1:]


# ── mise en page ──────────────────────────────────────────────────────────────

class _Doc(FPDF):
    def __init__(self, profile: Dict[str, Any]):
        super().__init__(format="A4")
        self.profile = profile
        self.set_auto_page_break(True, 22)
        self.font = "helvetica"
        for d in FONT_DIRS:
            reg, bold = Path(d) / "DejaVuSans.ttf", Path(d) / "DejaVuSans-Bold.ttf"
            if reg.is_file() and bold.is_file():
                self.add_font("dejavu", "", str(reg))
                self.add_font("dejavu", "B", str(bold))
                self.font = "dejavu"
                break
        self.add_page()

    def t(self, s: Any) -> str:
        s = str(s)
        if self.font == "helvetica":                     # repli sans police Unicode : latin-1 seulement
            s = s.replace("—", "-").replace("’", "'").replace("…", "...").replace("→", "->")
            s = s.encode("latin-1", "replace").decode("latin-1")
        return s

    def footer(self):
        p = self.profile
        self.set_y(-18)
        self.set_font(self.font, "", 7.5)
        self.set_text_color(110)
        bits = [p.get("name"), p.get("legal_form"), f"MF : {p['tax_id']}" if p.get("tax_id") else "",
                f"RC : {p['trade_register']}" if p.get("trade_register") else "",
                f"RIB : {p['rib']}" if p.get("rib") else ""]
        self.cell(0, 4, self.t(" · ".join(b for b in bits if b)), align="C", new_x="LMARGIN", new_y="NEXT")
        self.cell(0, 4, self.t(f"Document généré par PRINTFLOW (agents IA, règles en code) — page {self.page_no()}"),
                  align="C")


def _header(pdf: _Doc, title: str, number: str, issued: date, extra: Dict[str, str]):
    p = pdf.profile
    pdf.set_fill_color(23, 37, 84)
    pdf.rect(0, 0, 210, 32, "F")
    pdf.set_xy(14, 9)
    pdf.set_text_color(255)
    pdf.set_font(pdf.font, "B", 20)
    pdf.cell(100, 9, pdf.t(p.get("name") or "PRINTFLOW"))
    pdf.set_font(pdf.font, "B", 16)
    pdf.set_xy(110, 8)
    pdf.cell(86, 9, pdf.t(title), align="R")
    pdf.set_font(pdf.font, "", 9)
    pdf.set_xy(110, 18)
    pdf.cell(86, 5, pdf.t(f"N° {number} — {issued.strftime('%d/%m/%Y')}"), align="R")
    pdf.set_xy(14, 19)
    pdf.cell(90, 5, pdf.t("Courtier B2B en impression · cartes de visite NFC"))
    pdf.set_text_color(30)
    pdf.set_y(40)
    # Émetteur | Client
    y = pdf.get_y()
    pdf.set_font(pdf.font, "B", 9)
    pdf.set_xy(14, y)
    pdf.cell(88, 5, pdf.t("ÉMETTEUR"))
    pdf.set_xy(110, y)
    pdf.cell(86, 5, pdf.t("CLIENT"))
    pdf.set_font(pdf.font, "", 9)
    left = [x for x in (p.get("name"), p.get("address"), p.get("city"), p.get("phone"), p.get("email"),
                        f"Matricule fiscal : {p['tax_id']}" if p.get("tax_id") else "Matricule fiscal : à compléter",
                        f"RC : {p['trade_register']}" if p.get("trade_register") else "") if x]
    right = [v for v in extra.values() if v]
    for i in range(max(len(left), len(right))):
        pdf.set_xy(14, y + 6 + i * 4.6)
        pdf.cell(88, 4.6, pdf.t(left[i] if i < len(left) and left[i] else ""))
        pdf.set_xy(110, y + 6 + i * 4.6)
        pdf.cell(86, 4.6, pdf.t(right[i] if i < len(right) else ""))
    pdf.set_y(y + 8 + max(len(left), len(right)) * 4.6)


def _lines_and_totals(pdf: _Doc, q: Dict[str, Any]):
    cur = q["currency"]
    unit_ht = q["price"] / q["quantity"]
    pdf.ln(4)
    pdf.set_fill_color(235, 239, 247)
    pdf.set_font(pdf.font, "B", 9)
    widths = (92, 20, 34, 36)
    for w, h in zip(widths, ("Désignation", "Qté", "PU HT", "Total HT")):
        pdf.cell(w, 8, pdf.t(h), border=0, fill=True, align="L" if h == "Désignation" else "R")
    pdf.ln()
    pdf.set_font(pdf.font, "", 9.5)
    pdf.cell(widths[0], 7, pdf.t(q["label"]))
    pdf.cell(widths[1], 7, str(q["quantity"]), align="R")
    pdf.cell(widths[2], 7, pdf.t(money(unit_ht, cur)), align="R")
    pdf.cell(widths[3], 7, pdf.t(money(q["price"], cur)), align="R")
    pdf.ln(5)
    pdf.set_font(pdf.font, "", 8)
    pdf.set_text_color(110)
    pdf.cell(widths[0], 5, pdf.t("Personnalisation (logo) et livraison incluses"))
    pdf.set_text_color(30)
    pdf.ln(9)
    pdf.set_font(pdf.font, "", 9.5)
    rows = []
    if q.get("discount_pct"):
        rows.append((f"Remise {q['discount_pct']:g} %", -(q["price"] - q["net_ht"])))
    rows += [("Total HT", q["net_ht"]), (f"TVA {q['vat_rate_pct']:g} %", q["vat"])]
    if q.get("stamp_duty"):
        rows.append(("Timbre fiscal", q["stamp_duty"]))
    for lab, val in rows:
        pdf.set_x(110)
        pdf.cell(50, 6.5, pdf.t(lab))
        pdf.cell(36, 6.5, pdf.t(money(val, cur)), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(110)
    pdf.set_fill_color(23, 37, 84)
    pdf.set_text_color(255)
    pdf.set_font(pdf.font, "B", 11)
    pdf.cell(50, 9, pdf.t("Total TTC"), fill=True)
    pdf.cell(36, 9, pdf.t(money(q["total_ttc"], cur)), fill=True, align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_text_color(30)
    pdf.ln(4)
    pdf.set_font(pdf.font, "", 9)


def _save(pdf: _Doc, name: str) -> Path:
    DOCS.mkdir(parents=True, exist_ok=True)
    path = DOCS / (re.sub(r"[^A-Za-z0-9_.-]", "_", name) + ".pdf")
    pdf.output(str(path))
    return path


def quote_pdf(q: Dict[str, Any], ref: str, client: Dict[str, Any], issued: Optional[date] = None) -> Path:
    issued = issued or date.today()
    pdf = _Doc(get_profile())
    _header(pdf, "DEVIS", ref, issued, {"name": client.get("name") or "", "email": client.get("email") or "",
                                        "ref": f"Valable jusqu'au {date.fromisoformat(q['valid_until']).strftime('%d/%m/%Y')}"})
    _lines_and_totals(pdf, q)
    pdf.multi_cell(0, 5, pdf.t(f"Arrêté le présent devis à la somme de : {amount_in_words(q['total_ttc'], q['currency'])} TTC."))
    pdf.ln(3)
    if q.get("lead_days"):
        pdf.multi_cell(0, 5, pdf.t(f"Délai indicatif de fabrication : {q['lead_days']} jours après validation du logo."))
    pdf.ln(2)
    pdf.set_font(pdf.font, "B", 9.5)
    pdf.multi_cell(0, 5, pdf.t(f"Pour accepter ce devis, répondez simplement à l'e-mail : « Bon pour accord {ref} »."))
    return _save(pdf, f"devis-{ref}")


def next_invoice_number(issued: date) -> str:
    """Numérotation continue par année, sans trou : F-2026-0001, F-2026-0002…"""
    with db.conn() as c, c.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(424242)")
        cur.execute(f"SELECT value FROM {db.SCHEMA}.settings WHERE key = 'invoice_seq'")
        row = cur.fetchone()
        seq = dict(row[0]) if row else {}
        n = int(seq.get(str(issued.year), 0)) + 1
        seq[str(issued.year)] = n
        cur.execute(f"""INSERT INTO {db.SCHEMA}.settings (key, value) VALUES ('invoice_seq', %s::jsonb)
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (json.dumps(seq),))
    return f"F-{issued.year}-{n:04d}"


def invoice_pdf(q: Dict[str, Any], quote_ref: str, number: str, client: Dict[str, Any],
                issued: Optional[date] = None) -> Path:
    issued = issued or date.today()
    prof = get_profile()
    due = issued + timedelta(days=int(prof.get("payment_terms_days") or 0))
    pdf = _Doc(prof)
    _header(pdf, "FACTURE", number, issued, {"name": client.get("name") or "", "email": client.get("email") or "",
                                             "ref": f"Selon devis accepté {quote_ref}"})
    _lines_and_totals(pdf, q)
    pdf.multi_cell(0, 5, pdf.t(f"Arrêtée la présente facture à la somme de : {amount_in_words(q['total_ttc'], q['currency'])} TTC."))
    pdf.ln(3)
    pay = f"Échéance : {due.strftime('%d/%m/%Y')}" if due > issued else "Payable à réception"
    pdf.multi_cell(0, 5, pdf.t(pay + (f" — par virement : {prof['bank']} · RIB {prof['rib']}" if prof.get("rib") else
                                      " — coordonnées bancaires : à compléter dans le profil de l'entreprise")))
    return _save(pdf, f"facture-{number}")
