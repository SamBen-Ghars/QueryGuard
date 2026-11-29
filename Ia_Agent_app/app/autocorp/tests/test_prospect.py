"""Prospection automatique : un contact ajouté dans la console est repéré à la relève suivante.
Base : schéma PostgreSQL de TEST (fixture testdb). L'agent qui rédige est remplacé par un double."""
from app.autocorp import db, mail_config, web
from app.autocorp.tests.test_live import testdb  # noqa: F401 — fixture partagée


def _contact(email):
    c = db.upsert_contact(email, source="manual")
    db.request_prospecting(c["id"])
    return c


def _fake_draft(sent=True):
    def draft(cid, by, direct=False):
        if sent:
            c = db.q("SELECT email FROM §.contacts WHERE id = %s", (cid,), one=True)
            db.add_outbound(c["email"], "Cartes NFC", "Bonjour…", "outreach", "queued", "PROSPECTION", "ALLOW", "ok",
                            contact_id=cid)
            web._OUTREACH[cid] = "en file d'envoi"
        else:
            web._OUTREACH[cid] = "échec de rédaction : modèle indisponible"
    return draft


def test_who_gets_prospected(testdb):
    a, b, c = (_contact(f"contact@{x}.example.test") for x in ("a", "b", "c"))
    db.set_opt_out(b["email"])                                                     # « stop » : jamais
    db.q("INSERT INTO §.orders (contact_id, status) VALUES (%s, 'QUOTED')", (c["id"],))  # conversation ouverte
    assert [x["email"] for x in db.contacts_to_prospect()] == [a["email"]]
    db.add_outbound(a["email"], "s", "b", "outreach", "sent", "PROSPECTION", "ALLOW", "ok", contact_id=a["id"])
    assert db.contacts_to_prospect() == []                                         # une seule proposition
    db.request_prospecting(a["id"])                                                # ré-ajouté dans la console
    assert [x["email"] for x in db.contacts_to_prospect()] == [a["email"]]


def test_auto_prospect_writes_only_to_allowed_addresses(testdb, monkeypatch):
    monkeypatch.setattr(web, "_draft_outreach", _fake_draft())
    monkeypatch.setattr(mail_config, "allowed_recipients", lambda: ["test@ok.example.test"])
    ok, other = _contact("test@ok.example.test"), _contact("contact@autre.example.test")
    done = web._auto_prospect()
    assert [d["contact"] for d in done] == [ok["email"]]
    assert db.contacts_to_prospect() == []                     # l'autre adresse est abandonnée, pas réessayée
    assert "hors liste" in web._OUTREACH[other["id"]]


def test_failed_draft_is_not_retried_forever(testdb, monkeypatch):
    monkeypatch.setattr(web, "_draft_outreach", _fake_draft(sent=False))
    monkeypatch.setattr(mail_config, "allowed_recipients", lambda: [])
    c = _contact("contact@panne.example.test")
    web._auto_prospect()
    assert db.contacts_to_prospect() == [] and "échec" in web._OUTREACH[c["id"]]
