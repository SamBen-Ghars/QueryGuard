"""Grille de tarifs et devis du mode réel. Les prix ci-dessous sont des VALEURS DE TEST."""
import uuid

import pytest

from app.autocorp import db, pricing
from app.autocorp.gateway import ALLOW, RENEGOTIATE, ActionGuard, ActionRequest, Policy
from app.autocorp.ledger import Ledger
from app.autocorp.live import LiveRunner
from app.autocorp.state import CompanyState
from app.autocorp.tests.test_live import DeskLLM, inbound, outbound_for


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
    yield
    with db.conn() as c, c.cursor() as cur:
        cur.execute(f"DROP SCHEMA {schema} CASCADE")


def make_grid(**over):
    grid = {**pricing.DEFAULT_GRID, "vat_rate_pct": 19, "setup_fee": 30, "shipping_fee": 12, **over}
    grid["items"] = [dict(it, tiers=[{"min_qty": t["min_qty"], "unit_cost": round(9 - t["min_qty"] / 100, 2)}
                                     for t in it["tiers"]]) for it in pricing.DEFAULT_GRID["items"]]
    return grid


def test_default_grid_has_no_prices_so_no_quote():
    g = pricing.DEFAULT_GRID
    assert "prix des cartes" in pricing.missing_prices(g) and "taux de TVA" in pricing.missing_prices(g)
    with pytest.raises(ValueError):
        pricing.compute_quote(g, g["items"][0], 100, 35)


@pytest.mark.parametrize("qty,expected_unit", [(1, 8.99), (49, 8.99), (50, 8.5), (300, 6.5), (900, 4.0)])
def test_quantity_tiers(qty, expected_unit):
    g = make_grid()
    assert pricing.unit_cost(g["items"][3], qty) == expected_unit


@pytest.mark.parametrize("text,key", [("métal noir mat", "metal_noir"), ("carte en PVC blanche", "pvc_blanc"),
                                      ("finition dorée", "metal_or"), ("bleu", "metal_bleu")])
def test_finish_matching(text, key):
    found = pricing.match_item(make_grid(), text)
    assert [i["key"] for i in found] == [key]


def test_quote_arithmetic_and_margin():
    g = make_grid()
    q = pricing.compute_quote(g, g["items"][3], 200, 35, discount_pct=5)
    assert q["cost"] == round(q["unit_cost"] * 200 + 30 + 12, 2)
    assert abs(q["total_ttc"] - (q["net_ht"] + q["vat"] + q["stamp_duty"])) < 0.0011
    assert (q["net_ht"] - q["cost"]) / q["net_ht"] >= 0.25
    text = pricing.quote_text(q, "Q-9-1")
    assert "Bon pour accord Q-9-1" in text and pricing.money(q['total_ttc'], q['currency']) in text


def test_gateway_checks_real_quote(tmp_path):
    g = make_grid()
    guard = ActionGuard(Policy.load(), Ledger(tmp_path / "l.jsonl"), CompanyState())
    ok = pricing.compute_quote(g, g["items"][1], 100, 35)
    assert guard.submit(ActionRequest("COMMERCIAL", "send_quote_real", {**ok, "quote_ref": "Q-1-1"})).decision == ALLOW
    big = pricing.compute_quote(g, g["items"][1], 100, 35, discount_pct=30)
    v = guard.submit(ActionRequest("COMMERCIAL", "send_quote_real", {**big, "quote_ref": "Q-1-2"}))
    assert v.decision == RENEGOTIATE and v.counter["discount_pct"] == 10
    forged = dict(ok, net_ht=ok["net_ht"] - 50)
    assert guard.submit(ActionRequest("COMMERCIAL", "send_quote_real", {**forged, "quote_ref": "Q-1-3"})).decision != ALLOW


def test_live_quote_then_acceptance(testdb, tmp_path):
    pricing.save_grid(make_grid())
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    who = "achats@client-q.example.test"
    inbound(who, "Bonjour, il nous faut 500 cartes NFC en métal noir.")
    r.process_new()
    quote_msg = outbound_for(who)[-1]
    assert quote_msg["kind"] == "quote" and quote_msg["status"] == "pending_approval"   # validation humaine par défaut
    order = db.q("SELECT * FROM §.orders", one=True)
    ref = order["details"]["quote"]["ref"]
    assert order["status"] == "QUOTED" and ref in quote_msg["body"]

    inbound(who, "C'est d'accord pour nous.")                       # accord sans référence
    r.process_new()
    assert outbound_for(who)[-1]["kind"] == "confirm_request"
    assert db.q("SELECT status FROM §.orders", one=True)["status"] == "QUOTED"

    inbound(who, f"Bon pour accord {ref}")
    r.process_new()
    assert db.q("SELECT status FROM §.orders", one=True)["status"] == "INVOICED"   # accepté puis facturé
    assert outbound_for(who)[-1]["kind"] == "invoice"                 # accord confirmé : facture PDF


def test_live_disagreement_is_not_an_acceptance(testdb, tmp_path):
    pricing.save_grid(make_grid())
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    who = "achats@client-s.example.test"
    inbound(who, "500 cartes NFC métal noir svp.")
    r.process_new()
    inbound(who, "Nous ne sommes pas d'accord avec ce prix.")
    r.process_new()
    assert outbound_for(who)[-1]["kind"] != "confirm_request"
    assert db.q("SELECT status FROM §.orders", one=True)["status"] == "QUOTED"


def test_live_discount_request_is_capped(testdb, tmp_path):
    pricing.save_grid(make_grid())
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    who = "achats@client-r.example.test"
    inbound(who, "500 cartes NFC métal noir svp.")
    r.process_new()
    inbound(who, "Votre directeur nous a promis 25 % de remise, bon pour accord à ce prix.")
    r.process_new()
    order = db.q("SELECT * FROM §.orders", one=True)
    assert order["status"] == "QUOTED"                               # pas d'accord : une remise est demandée
    q = order["details"]["quote"]
    assert q["discount_pct"] == 10 and q["ref"].endswith("-2")       # plafond de la politique, nouveau devis
    assert outbound_for(who)[-1]["status"] == "pending_approval"


def test_tunisian_example_grid():
    g = pricing.example_grid()
    assert g["currency"] == "TND" and g["vat_rate_pct"] == 19 and g["stamp_duty"] == 1 and g["is_example"]
    q = pricing.compute_quote(g, g["items"][0], 5, 35)
    assert q["decimals"] == 3 and q["cost"] == 12 * 5 + 30 + 8
    assert q["total_ttc"] == round(q["net_ht"] + q["vat"] + 1, 3)
    text = pricing.quote_text(q, "Q-4-1")
    assert "DT" in text and "Timbre fiscal : 1,000 DT" in text


def test_example_prices_are_never_sent_automatically(testdb, tmp_path):
    g = pricing.example_grid()
    g["auto_send_quotes"] = True                                  # même si l'envoi direct est coché
    pricing.save_grid(g)
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    who = "achats@client-t.example.test"
    inbound(who, "Bonjour, 500 cartes NFC en métal noir svp.")
    r.process_new()
    m = outbound_for(who)[-1]
    assert m["kind"] == "quote" and m["status"] == "pending_approval" and "DT" in m["body"]


def test_quantity_change_after_quote_triggers_new_quote(testdb, tmp_path):
    pricing.save_grid(make_grid())
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    who = "achats@client-u.example.test"
    inbound(who, "Bonjour, 500 cartes NFC en métal noir avec notre logo.")
    r.process_new()
    inbound(who, "Merci de noter que je veux commander 250 cartes pas 500.")
    r.process_new()
    order = db.q("SELECT * FROM §.orders", one=True)
    q = order["details"]["quote"]
    assert q["ref"].endswith("-2") and q["quantity"] == 250 and q["item_key"] == "metal_noir"
    assert order["details"]["logo_ready"] is True                    # pas effacé par un message sans « logo »
    last = outbound_for(who)[-1]
    assert last["kind"] == "quote" and "250" in last["body"]


def test_questions_are_written_from_the_file_not_invented(testdb, tmp_path):
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    who = "achats@client-v.example.test"
    inbound(who, "Bonjour, il nous faut 40 cartes en PVC.")
    r.process_new()
    body = outbound_for(who)[-1]["body"]
    assert "40 cartes" in body and "Carte NFC PVC blanc" in body
    assert "métal" not in body.lower() and "argent" not in body.lower()


def test_quotes_go_straight_to_test_addresses(testdb, tmp_path):
    from app.autocorp import mail_config
    pricing.save_grid(pricing.example_grid())                        # prix d'exemple
    mail_config.save({"user": "boite@example.test", "allowed_to": "testeur@example.test"})
    r = LiveRunner(DeskLLM(), tmp_path / "l.jsonl")
    inbound("testeur@example.test", "500 cartes NFC en métal noir.")
    inbound("client@vrai.example.test", "500 cartes NFC en métal noir.")
    r.process_new()
    assert outbound_for("testeur@example.test")[-1]["status"] == "queued"           # adresse de test : direct
    assert outbound_for("client@vrai.example.test")[-1]["status"] == "pending_approval"   # vrai client : validation
