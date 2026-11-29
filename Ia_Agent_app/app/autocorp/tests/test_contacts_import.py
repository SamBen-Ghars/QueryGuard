"""Import de contacts Excel / CSV. Données fictives (domaines .example.test), base de TEST."""
import io
import zipfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.admin_routes import require_admin
from app.autocorp import contacts_import as ci
from app.autocorp import db, mail_config, web
from app.autocorp.tests.test_live import testdb  # noqa: F401 — fixture partagée


def make_xlsx(rows):
    """Petit classeur .xlsx valide : 1re ligne en chaînes partagées, le reste en chaînes en ligne."""
    shared = rows[0]
    def cell(ref, v, i=None):
        return (f'<c r="{ref}" t="s"><v>{i}</v></c>' if i is not None
                else f'<c r="{ref}" t="inlineStr"><is><t>{v}</t></is></c>')
    xml_rows = []
    for n, r in enumerate(rows, start=1):
        cells = "".join(cell(f"{chr(65 + j)}{n}", v, j if n == 1 else None) for j, v in enumerate(r) if v != "")
        xml_rows.append(f'<row r="{n}">{cells}</row>')
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook {ns} xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/'
                                      'relationships"><sheets><sheet name="Contacts" sheetId="1" r:id="rId1"/></sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
                   'relationships"><Relationship Id="rId1" Target="worksheets/sheet1.xml" Type="x"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst {ns}>' + "".join(f"<si><t>{s}</t></si>" for s in shared) + "</sst>")
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet {ns}><sheetData>{"".join(xml_rows)}</sheetData></worksheet>')
    return buf.getvalue()


def test_csv_with_french_headers_and_semicolons():
    data = "Adresse e-mail;Société;Activité;Ville\ncontact@hotel.example.test;Hôtel Test;hôtellerie;Tunis\n".encode("cp1252")
    rows = ci.read_table("liste.csv", data)
    assert rows == [{"email": "contact@hotel.example.test", "company": "Hôtel Test", "sector": "hôtellerie", "city": "Tunis"}]


def test_xlsx_is_read_without_extra_library():
    data = make_xlsx([["E-mail", "Entreprise", "Ville"], ["info@agence.example.test", "Agence Test", "Ariana"],
                      ["", "", ""], ["contact@cabinet.example.test", "", "Sousse"]])
    rows = ci.read_table("contacts.xlsx", data)
    assert [r["email"] for r in rows] == ["info@agence.example.test", "contact@cabinet.example.test"]
    assert rows[0]["company"] == "Agence Test" and rows[1]["city"] == "Sousse"


@pytest.mark.parametrize("name,data,msg", [
    ("vieux.xls", b"\xd0\xcf\x11\xe0", "ancien format"),
    ("sans-email.csv", b"Nom;Ville\nX;Tunis\n", "E-mail"),
    ("faux.xlsx", b"pas un zip", "pas un fichier .xlsx"),
    ("image.png", b"\x89PNG", "format non pris en charge"),
])
def test_bad_files_are_refused_with_a_clear_message(name, data, msg):
    with pytest.raises(ci.ImportError_, match=msg):
        ci.read_table(name, data)


def test_import_reports_invalid_duplicates_and_keeps_opt_out(testdb):
    db.upsert_contact("stop@ancien.example.test", source="manual")
    db.set_opt_out("stop@ancien.example.test")
    rows = [{"email": "contact@a.example.test", "company": "A"}, {"email": "CONTACT@a.example.test"},
            {"email": "pas-une-adresse"}, {"email": "stop@ancien.example.test"},
            {"email": "sami.ben@b.example.test", "name": "Sami"}]
    new, rep = ci.import_rows(rows, "test.csv")
    assert (rep["added"], rep["already_known"], rep["duplicates_in_file"], len(rep["invalid"])) == (2, 1, 1, 1)
    assert rep["invalid"][0]["line"] == 4 and rep["opted_out_kept"] == 1
    assert db.contact_by_email("stop@ancien.example.test")["opt_out"] is True        # jamais levée
    kinds = {c["email"]: c["kind"] for c in new}
    assert kinds == {"contact@a.example.test": "generic", "sami.ben@b.example.test": "person"}
    assert db.contact_by_email("contact@a.example.test")["source"] == "import"


def test_upload_endpoint_and_prospecting_rule(testdb, monkeypatch):
    app = FastAPI()
    app.include_router(web.router)
    app.dependency_overrides[require_admin] = lambda: {"email": "test", "is_admin": True}
    monkeypatch.setattr(mail_config, "allowed_recipients", lambda: ["contact@ok.example.test"])
    data = make_xlsx([["E-mail", "Entreprise"], ["contact@ok.example.test", "OK"], ["info@autre.example.test", "Autre"]])
    r = TestClient(app).post("/autocorp/api/contacts/import", data={"prospect": "true"},
                             files={"file": ("prospects.xlsx", data, "application/octet-stream")})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["added"] == 2 and d["prospecting"]["requested"] == 1 and d["prospecting"]["not_requested"] == 1
    assert [c["email"] for c in db.contacts_to_prospect()] == ["contact@ok.example.test"]   # seule l'adresse autorisée
    bad = TestClient(app).post("/autocorp/api/contacts/import", files={"file": ("x.xls", b"...", "application/octet-stream")})
    assert bad.status_code == 400 and "ancien format" in bad.json()["detail"]
