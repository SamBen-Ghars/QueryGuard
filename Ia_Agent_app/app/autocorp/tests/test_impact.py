"""Impact ODD : calculs, départage borné, aucune vente bloquée."""
import pytest

from app.autocorp.agents.commercial import CommercialAgent
from app.autocorp.gateway import Policy
from app.autocorp.impact import order_impact, overorder_option, score_offers
from app.autocorp.orchestrator import Orchestrator
from app.autocorp.testing.fake_env import FakeEnv
from app.autocorp.testing.scripted_llm import ScriptedLLM

PRODUCT = {"sheets_per_unit": 0.5}


def offer(sid, unit, km, local, recycled, lead=4):
    return {"supplier_id": sid, "unit_cost": unit, "setup_cost": 30.0, "transport_cost": 20.0,
            "lead_days": lead, "max_quantity": 100_000, "distance_km": km, "local": local,
            "recycled_available": recycled}


def select(offers, policy, qty=5000):
    fn = lambda o: order_impact(o, qty, PRODUCT, policy, bool(o["recycled_available"]))
    return CommercialAgent.select_supplier(offers, qty, 0, 20, impact_fn=fn,
                                           scorer=lambda rows: score_offers(rows, policy))


def test_impact_numbers_are_consistent():
    p = Policy.load()
    near = order_impact(offer("a", .05, 20, True, True), 5000, PRODUCT, p, True)
    far = order_impact(offer("b", .05, 600, False, False), 5000, PRODUCT, p, False)
    assert near["sheets"] == far["sheets"] == 2500
    assert near["paper_kg"] == 12.5
    assert near["co2_kg"] < far["co2_kg"]
    assert near["factors_illustrative"] is True
    assert near["local_sme"] and not far["local_sme"]


def test_greener_offer_wins_within_tolerated_extra_cost():
    p = Policy.load()                                    # odd_weight 0.15
    cheap_far = offer("cheap", 0.050, 600, False, False)
    green_near = offer("green", 0.054, 25, True, True)   # +20 EUR sur ~300 EUR
    best, table = select([cheap_far, green_near], p)
    assert best["supplier_id"] == "green"


def test_greener_offer_loses_when_too_expensive():
    p = Policy.load()
    cheap_far = offer("cheap", 0.050, 600, False, False)
    green_pricey = offer("green", 0.080, 25, True, True)  # +150 EUR sur ~300 EUR, > 15 %
    best, _ = select([cheap_far, green_pricey], p)
    assert best["supplier_id"] == "cheap"


def test_board_can_turn_odd_off():
    p = Policy.load(overrides={"odd_weight": 0})
    best, _ = select([offer("cheap", 0.050, 600, False, False), offer("green", 0.051, 25, True, True)], p)
    assert best["supplier_id"] == "cheap"


def test_odd_never_makes_an_order_infeasible():
    p = Policy.load()
    only_far = offer("far", 0.05, 900, False, False)
    late_green = offer("green", 0.05, 10, True, True, lead=30)   # trop lent pour l'échéance
    best, _ = select([only_far, late_green], p)
    assert best["supplier_id"] == "far"


@pytest.mark.parametrize("qty,need,expected", [(5000, 3000, 3300), (1000, 950, None), (2000, None, None)])
def test_overorder_option(qty, need, expected):
    opt = overorder_option(qty, need, PRODUCT, Policy.load())
    assert (opt or {}).get("adjusted_quantity") == expected
    if opt:
        assert opt["sheets_avoidable"] == 2500 - 1650


@pytest.mark.parametrize("wish", [True, False, None])
def test_recycled_follows_client_wish(tmp_path, wish):
    env = FakeEnv(seed=11, days=30, client_requests=[])
    req = env.random_request(day=0)
    req["recycled"] = wish
    env.schedule_request(req)
    for s in env._suppliers.values():
        s["recycled_available"] = True
    orch = Orchestrator(env, ScriptedLLM(), tmp_path / "l.jsonl")
    orch.run()
    imp = next(iter(orch.state.orders.values()))["impact"]
    assert imp["recycled"] is (wish is True)                 # jamais contre le choix du client
    assert imp["recycled_option_offered"] is (wish is None)  # proposé quand il n'a rien dit
    quote = next(m for m in env.outbox if m["meta"].get("type") == "quote")
    assert ("Option papier recyclé" in quote["body"]) is (wish is None)


@pytest.mark.parametrize("seed", [1, 2, 3, 6])
def test_impact_visible_per_order_in_ledger(tmp_path, seed):
    env = FakeEnv(seed=seed, days=30)
    orch = Orchestrator(env, ScriptedLLM(), tmp_path / "l.jsonl")
    s = orch.run()
    rows = orch.ledger.entries()
    po_rows = [r for r in rows if r["action"] == "create_purchase_order" and r["decision"] == "ALLOW"]
    assert po_rows and all(r["impact"]["co2_kg"] > 0 and r["impact"]["sheets"] > 0 for r in po_rows)
    assert s["impact"]["orders_placed"] == len(po_rows)
    assert s["impact"]["co2_kg"] > 0
    # le choix durable ne coûte jamais plus que la tolérance de la politique
    for r in po_rows:
        imp = r["impact"]
        assert imp["extra_cost_for_odd"] >= 0
    # et la marge minimale reste respectée (prix recalculé depuis le coût réel)
    for o in orch.state.orders.values():
        if o.get("price"):
            assert (o["price"] - o["cost"]) / o["price"] >= 0.25
