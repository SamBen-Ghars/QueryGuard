"""Import de contacts depuis un fichier Excel (.xlsx) ou CSV, fourni par l'équipe.

Pas de collecte sur Internet : l'énoncé AUTOCORP impose « no real data, no network access » et
l'équipe a choisi l'import seul (29/11/2026). Le fichier est lu sans dépendance externe (un .xlsx
est une archive ZIP de XML), avec des limites de taille contre les fichiers piégés.

Colonnes reconnues (en-têtes souples, accents et casse ignorés) :
  e-mail* | entreprise | secteur | ville | pays | nom      (* obligatoire)
"""
from __future__ import annotations

import csv
import io
import re
import unicodedata
import zipfile
from typing import Any, Dict, List, Optional, Tuple
from xml.etree import ElementTree as ET

from app.autocorp import db

MAX_FILE_BYTES = 5 * 1024 * 1024
MAX_UNZIPPED_BYTES = 50 * 1024 * 1024
MAX_ROWS = 2000
EMAIL_RX = re.compile(r"^[^@\s]+@[^@\s]+\.[a-z]{2,}$")
GENERIC_LOCAL = re.compile(r"^(contact|info|infos|hello|bonjour|commercial|ventes?|sales|admin|accueil|"
                           r"reservations?|booking|office|direction|secretariat|service[.-]?client|support)\b")

ALIASES = {
    "email": ("email", "e-mail", "mail", "courriel", "adresse e-mail", "adresse email", "adresse mail"),
    "company": ("entreprise", "societe", "company", "raison sociale", "organisation", "nom de l'entreprise"),
    "sector": ("secteur", "sector", "activite", "domaine", "categorie"),
    "city": ("ville", "city", "localite", "gouvernorat"),
    "country": ("pays", "country"),
    "name": ("nom", "name", "contact", "nom du contact", "personne"),
}
_NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
       "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
       "rel": "http://schemas.openxmlformats.org/package/2006/relationships"}


class ImportError_(ValueError):
    """Fichier illisible ou non conforme : message affiché tel quel à l'utilisateur."""


def _norm(s: Any) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def _field(header: str) -> Optional[str]:
    h = _norm(header).strip(" *:")
    return next((k for k, names in ALIASES.items() if h in names), None)


# ── lecture ──────────────────────────────────────────────────────────────────

def _read_csv(data: bytes) -> List[List[str]]:
    for enc in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise ImportError_("fichier CSV illisible (encodage inconnu)")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=";,\t")
    except csv.Error:
        dialect = csv.excel
    return [row for row in csv.reader(io.StringIO(text), dialect)]


def _col_index(ref: str) -> int:
    n = 0
    for ch in re.match(r"[A-Z]+", ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _read_xlsx(data: bytes) -> List[List[str]]:
    try:
        z = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ImportError_("ce n'est pas un fichier .xlsx valide (enregistrez-le en .xlsx ou .csv)")
    if sum(i.file_size for i in z.infolist()) > MAX_UNZIPPED_BYTES:
        raise ImportError_("fichier Excel trop volumineux une fois décompressé")
    try:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        first = wb.find("m:sheets/m:sheet", _NS)
        rid = first.get(f"{{{_NS['r']}}}id")
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(r.get("Target") for r in rels.findall("rel:Relationship", _NS) if r.get("Id") == rid)
        path = target.lstrip("/") if target.startswith("/") else "xl/" + target
        shared: List[str] = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", _NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{_NS['m']}}}t")))
        sheet = ET.fromstring(z.read(path))
    except (KeyError, StopIteration, AttributeError, ET.ParseError):
        raise ImportError_("structure du fichier Excel non reconnue (enregistrez-le en .xlsx ou .csv)")
    rows: List[List[str]] = []
    for r in sheet.iter(f"{{{_NS['m']}}}row"):
        cells: Dict[int, str] = {}
        for c in r.findall("m:c", _NS):
            t, ref = c.get("t"), c.get("r") or ""
            if t == "inlineStr":
                val = "".join(x.text or "" for x in c.iter(f"{{{_NS['m']}}}t"))
            else:
                v = c.find("m:v", _NS)
                val = "" if v is None else (v.text or "")
                if t == "s" and val.isdigit() and int(val) < len(shared):
                    val = shared[int(val)]
            idx = _col_index(ref) if ref else len(cells)
            cells[idx] = val
        if cells:
            rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        if len(rows) > MAX_ROWS + 1:
            break
    return rows


def read_table(filename: str, data: bytes) -> List[Dict[str, str]]:
    """Lignes du fichier, sous forme {champ: valeur} pour les colonnes reconnues."""
    if len(data) > MAX_FILE_BYTES:
        raise ImportError_("fichier trop volumineux (5 Mo maximum)")
    name = (filename or "").lower()
    if name.endswith(".xlsx"):
        grid = _read_xlsx(data)
    elif name.endswith(".csv") or name.endswith(".txt"):
        grid = _read_csv(data)
    elif name.endswith(".xls"):
        raise ImportError_("ancien format .xls : dans Excel, « Enregistrer sous » → Classeur Excel (.xlsx) ou CSV")
    else:
        raise ImportError_("format non pris en charge : utilisez un fichier .xlsx ou .csv")
    grid = [r for r in grid if any(str(c).strip() for c in r)]
    if not grid:
        raise ImportError_("le fichier est vide")
    header = [_field(h) for h in grid[0]]
    if "email" not in header:
        raise ImportError_("aucune colonne « E-mail » trouvée dans la première ligne (en-têtes)")
    if len(grid) - 1 > MAX_ROWS:
        raise ImportError_(f"trop de lignes ({len(grid) - 1}) : {MAX_ROWS} maximum par import")
    out = []
    for r in grid[1:]:
        out.append({f: str(r[i]).strip() for i, f in enumerate(header) if f and i < len(r)})
    return out


# ── enregistrement ───────────────────────────────────────────────────────────

def import_rows(rows: List[Dict[str, str]], filename: str) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    """Crée ou complète les contacts. Retourne (contacts nouveaux, rapport)."""
    report: Dict[str, Any] = {"lines": len(rows), "added": 0, "already_known": 0, "duplicates_in_file": 0,
                              "invalid": [], "opted_out_kept": 0}
    seen, new = set(), []
    for n, row in enumerate(rows, start=2):                  # ligne 1 = en-têtes
        email = (row.get("email") or "").strip().lower().strip("<>")
        if not EMAIL_RX.match(email):
            report["invalid"].append({"line": n, "value": row.get("email", "")[:80], "reason": "adresse e-mail invalide"})
            continue
        if email in seen:
            report["duplicates_in_file"] += 1
            continue
        seen.add(email)
        existing = db.contact_by_email(email)
        company_id = None
        if row.get("company"):
            co = db.q("""INSERT INTO §.companies (name, city, country, sector, source) VALUES (%s, %s, %s, %s, 'import')
                         ON CONFLICT (name, city) DO UPDATE SET sector = COALESCE(EXCLUDED.sector, §.companies.sector)
                         RETURNING id""",
                      (row["company"][:200], (row.get("city") or None), (row.get("country") or None),
                       (row.get("sector") or None)), one=True)
            company_id = co["id"]
        kind = "person" if (row.get("name") or not GENERIC_LOCAL.match(email.split("@")[0])) else "generic"
        c = db.upsert_contact(email, source="import", company_id=company_id, kind=kind,
                              name=(row.get("name") or None), source_url=f"fichier : {filename[:150]}")
        if existing:
            report["already_known"] += 1
            report["opted_out_kept"] += int(bool(existing.get("opt_out")))   # l'opposition n'est jamais levée
        else:
            report["added"] += 1
            new.append(c)
    return new, report


TEMPLATE_CSV = ("E-mail;Entreprise;Secteur;Ville;Pays;Nom\n"
                "contact@hotel-exemple.example;Hôtel Exemple;hôtellerie;Tunis;Tunisie;\n"
                "info@agence-exemple.example;Agence Exemple;immobilier;Ariana;Tunisie;\n")
