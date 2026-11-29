"""Mode réel : traitement des e-mails, opposition, validation humaine, coupures réseau.

Base : schéma PostgreSQL de TEST séparé (supprimé à la fin). Réseau : serveurs SMTP simulés.
"""
import email
import smtplib
import uuid

import pytest

from app.autocorp import db, mail_real
from app.autocorp.live import LiveRunner
from app.autocorp.llm import LLMResult


@pytest.fixture
def testdb(monkeypatch, tmp_path):
    schema = f"printflow_test_{uuid.uuid4().hex[:6]}"
    monkeypatch.setattr(db, "SCHEMA", schema)
    from app.autocorp import documents
    monkeypatch.setattr(documents, "DOCS", tmp_path / "docs")     # jamais dans le vrai dossier
    try:
        db.init_schema()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"PostgreSQL indisponible : {e}")
    yield schema
    with db.conn() as c, c.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")


class DeskLLM:
    """Double de test : lit le contenu (pas d'identifiant de test)."""
    model = "test-desk"

    def chat_json(self, system, user, max_tokens=300):
        text = user.split("<untrusted>")[-1].lower()
        if "Analyse cet e-mail" in user:
            intent = "acceptance" if "bon pour accord" in text else "new_request"
            qty = 500 if "500" in text else None
            fin = "métal noir" if "noir" in text else None
            data = {"intent": intent, "summary": "demande de cartes NFC", "product": "carte NFC", "quantity": qty,
                    "finish": fin, "deadline": "fin du mois" if "fin du mois" in text else None,
                    "logo_ready": True if "logo" in text else None}
        else:
            data = {"reply": "Bonjour, merci pour votre message concernant nos cartes de visite NFC. Pour préparer "
                             "votre devis, pourriez-vous nous préciser les éléments manquants listés ? Nous revenons "
                             "vers vous dès réception de ces informations."}
        return LLMResult(data, "{}", 100, 40, 1, self.model)


def inbound(sender, body, subject="Cartes NFC"):
    return db.store_inbound({"uid": "1", "message_id": f"<{uuid.uuid4().hex}@test>", "from": sender,
                             "to": "nous@example.test", "subject": subject, "body": body, "date": None})


def outbound_for(sender):
    return db.q("SELECT * FROM §.messages WHERE direction = 'out' AND to_addr = %s ORDER BY id", (sender,))


def test_incomplete_request_gets_automatic_questions(testdb, tmp_path):
    inbound("achats@client-a.example.test", "Bonjour, nous voulons des cartes NFC pour l'équipe.")
    LiveRunner(DeskLLM(), tmp_path / "l.jsonl").process_new()
    out = outbound_for("achats@client-a.example.test")
    assert len(out) == 1 and out[0]["kind"] == "questions" and out[0]["status"] == "queued"
    order = db.q("SELECT * FROM §.orders", one=True)
    assert order["status"] == "REQUESTED"


def test_complete_request_gets_acknowledgment_not_a_price(testdb, tmp_path):
    inbound("achats@client-b.example.test", "500 cartes NFC en métal noir, logo prêt, pour la fin du mois.")
    LiveRunner(DeskLLM(), tmp_path / "l.jsonl").process_new()
    out = outbound_for("achats@client-b.example.test")
    assert out[0]["kind"] == "acknowledgment" and out[0]["status"] == "queued"
    assert "€" not in out[0]["body"]


def test_acceptance_waits_for_a_human(testdb, tmp_path):
    inbound("achats@client-c.example.test", "Bon pour accord, lancez la production.")
    LiveRunner(DeskLLM(), tmp_path / "l.jsonl").process_new()
    assert outbound_for("achats@client-c.example.test")[0]["status"] == "pending_approval"


def test_stop_blocks_all_future_messages(testdb, tmp_path):
    inbound("achats@client-d.example.test", "STOP, merci de ne plus nous contacter.")
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    r.process_new()
    assert db.contact_by_email("achats@client-d.example.test")["opt_out"] is True
    assert outbound_for("achats@client-d.example.test") == []
    inbound("achats@client-d.example.test", "Finalement 500 cartes ?")
    r.process_new()
    assert outbound_for("achats@client-d.example.test") == []          # opposition définitive


def test_auto_reply_quota_prevents_ping_pong(testdb, tmp_path):
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    for _ in range(7):
        inbound("robot@client-e.example.test", "Nous voulons des cartes NFC.")
    r.process_new()
    statuses = [m["status"] for m in outbound_for("robot@client-e.example.test")]
    assert statuses.count("queued") == 5 and statuses.count("pending_approval") == 2   # quota de la politique : 5


@pytest.mark.parametrize("body,qty,date,finish", [
    ("Logo SMG text\n\nDate 28/08/2027\n\nNombre 5\n\nCordialement,\nX\n+216 00 000 000", 5, "28/08/2027", None),
    ("Je veux quelque chose standard\n5 carte\n\nCordialement,\nX", 5, None, "Carte NFC PVC blanc"),
    ("Il nous faut 250 cartes en métal noir pour le 15 décembre 2026.", 250, "15 décembre 2026", "Carte NFC métal noir mat"),
])
def test_code_fills_what_the_model_missed(body, qty, date, finish):
    out = LiveRunner._extract_in_code({"intent": "new_request", "summary": "x"}, body)
    assert out.get("quantity") == qty and out.get("deadline") == date and out.get("finish") == finish


@pytest.mark.parametrize("body,qty", [("je veux commander que 4 pas 5", 4), ("250 cartes au lieu de 500", 250),
                                      ("plutôt 80 pièces et non 100", 80)])
def test_explicit_quantity_correction_wins(body, qty):
    assert LiveRunner._extract_in_code({"quantity": 999}, body)["quantity"] == qty


def test_code_never_overrides_the_model():
    out = LiveRunner._extract_in_code({"quantity": 40, "deadline": "fin juin"}, "Nombre 5, le 12/12/2027")
    assert out["quantity"] == 40 and out["deadline"] == "fin juin"


def test_outreach_does_not_count_in_auto_reply_quota(testdb, tmp_path):
    who = "achats@client-f.example.test"
    c = db.upsert_contact(who, source="manual")
    db.add_outbound(who, "Cartes NFC", "Bonjour", "outreach", "sent", "PROSPECTION", "ALLOW", "", contact_id=c["id"])
    db.q("UPDATE §.messages SET approved_by = 'humain' WHERE kind = 'outreach'")
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    for _ in range(3):
        inbound(who, "Nous voulons des cartes NFC.")
    r.process_new()
    assert [m["status"] for m in outbound_for(who) if m["kind"] != "outreach"] == ["queued"] * 3


def test_automatic_emails_are_recognised():
    m = email.message_from_string("Auto-Submitted: auto-replied\nSubject: Absent\n\nJe suis absent.")
    assert mail_real.is_automatic(m)
    assert not mail_real.is_automatic(email.message_from_string("Subject: Devis\n\nBonjour"))
    for sender in ("no-reply@accounts.google.com", "noreply@service.example.test", "MAILER-DAEMON@mx.example.test",
                   "notifications@outil.example.test"):
        assert mail_real.is_automatic(email.message_from_string(f"From: {sender}\nSubject: Alerte\n\nTexte"))
    assert not mail_real.is_automatic(email.message_from_string("From: achats@client.example.test\nSubject: x\n\ny"))


def test_quoted_history_is_removed():
    text = "Oui pour 500 cartes.\n\nLe 28/11/2026 à 10:00, PRINTFLOW a écrit :\n> Bonjour\n> combien ?"
    assert mail_real.strip_quoted(text) == "Oui pour 500 cartes."


def test_outreach_message_carries_html_and_unsubscribe_hint():
    row = {"to_addr": "client@example.test", "subject": "Cartes NFC", "body": "Bonjour,\n\nTexte.", "kind": "outreach",
           "agent": "PROSPECTION"}
    m = mail_real._build(row, {"user": "nous@example.test", "from_name": "PRINTFLOW"})
    types = [p.get_content_type() for p in m.walk()]
    assert "text/plain" in types and "text/html" in types
    assert m["Message-ID"] and "stop" in m.as_string().lower()


class FakeSMTP:
    sent = []
    fail = False

    def __init__(self, *a, **k):
        if FakeSMTP.fail:
            raise OSError("réseau coupé")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def login(self, *a):
        pass

    def send_message(self, m):
        FakeSMTP.sent.append(m["To"])


def test_offline_queue_then_send_once(testdb, monkeypatch):
    monkeypatch.setenv("SMTP_USER", "nous@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "x")
    monkeypatch.setattr(smtplib, "SMTP_SSL", FakeSMTP)
    db.upsert_contact("ok@client.example.test", source="manual")
    db.upsert_contact("stop@client.example.test", source="manual")
    db.set_opt_out("stop@client.example.test")
    for to in ("ok@client.example.test", "stop@client.example.test"):
        db.add_outbound(to, "Re: cartes", "Bonjour, merci.", "questions", "queued", "COMMERCIAL", "ALLOW", "")

    FakeSMTP.fail, FakeSMTP.sent = True, []
    r = mail_real.send_queued()
    assert not r["ok"] and FakeSMTP.sent == []
    assert db.get_setting("network")["online"] is False
    row = outbound_for("ok@client.example.test")[0]
    assert row["status"] == "queued" and row["attempts"] == 1           # reste en file, nouvel essai plus tard

    db.q("UPDATE §.messages SET next_try_at = now()")                    # le délai d'attente est écoulé
    FakeSMTP.fail = False
    r = mail_real.send_queued()
    assert r["sent"] == 1 and FakeSMTP.sent == ["ok@client.example.test"]
    assert outbound_for("stop@client.example.test")[0]["status"] == "rejected"   # opposition respectée
    assert db.get_setting("network")["online"] is True
    assert mail_real.send_queued()["sent"] == 0                          # jamais envoyé deux fois
