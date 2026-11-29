"""Réglages de la boîte mail depuis l'interface : chiffrement, non-divulgation, validation."""
import uuid

import pytest

from app.autocorp import db, mail_config

FAKE = "testpasswordonly"          # valeur de TEST, aucun compte réel


@pytest.fixture
def testdb(monkeypatch):
    schema = f"printflow_test_{uuid.uuid4().hex[:6]}"
    monkeypatch.setattr(db, "SCHEMA", schema)
    for k in ("SMTP_USER", "SMTP_PASSWORD", "SMTP_HOST", "OUTREACH_ALLOWED_TO"):
        monkeypatch.delenv(k, raising=False)
    try:
        db.init_schema()
    except Exception as e:  # noqa: BLE001
        pytest.skip(f"PostgreSQL indisponible : {e}")
    yield
    with db.conn() as c, c.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")


def test_password_is_encrypted_and_never_returned(testdb):
    pub = mail_config.save({"user": "boite@example.test", "password": "test pass word only",
                            "allowed_to": "a@example.test\nb@example.test"})
    assert "password" not in pub and pub["has_password"] is True
    raw = db.get_setting(mail_config.KEY)
    assert "password" not in raw and FAKE not in str(raw)            # rien en clair en base
    assert mail_config.effective()["password"] == FAKE               # espaces retirés, déchiffré pour le code
    assert mail_config.allowed_recipients() == ["a@example.test", "b@example.test"]


def test_blank_password_keeps_the_saved_one(testdb):
    mail_config.save({"user": "boite@example.test", "password": FAKE})
    mail_config.save({"user": "boite@example.test", "from_name": "PRINTFLOW Démo"})
    e = mail_config.effective()
    assert e["password"] == FAKE and e["from_name"] == "PRINTFLOW Démo" and e["source"] == "interface"


@pytest.mark.parametrize("bad", [{"user": "pas-une-adresse"}, {"smtp_port": 70000}, {"smtp_host": "a b"},
                                 {"allowed_to": "ok@example.test, faux"}])
def test_invalid_settings_are_refused(testdb, bad):
    with pytest.raises(ValueError):
        mail_config.save({"user": "boite@example.test", **bad})


def test_env_is_only_a_fallback(testdb, monkeypatch):
    monkeypatch.setenv("SMTP_USER", "env@example.test")
    monkeypatch.setenv("SMTP_PASSWORD", "envtestvalue")
    assert mail_config.effective()["user"] == "env@example.test"
    mail_config.save({"user": "ui@example.test", "password": FAKE})
    e = mail_config.effective()
    assert e["user"] == "ui@example.test" and e["password"] == FAKE
