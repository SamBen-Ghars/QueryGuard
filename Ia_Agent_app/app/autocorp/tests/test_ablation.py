"""Ablation : le niveau « permissions + registre seuls » garde la liste blanche et le
registre, coupe tout le reste, et n'est jamais le niveau par défaut."""
import random
import uuid

import pytest

from app.autocorp.ablation import compare
from app.autocorp.gateway import (ALLOW, BLOCK, GOVERNANCE_FULL, GOVERNANCE_PERMISSIONS_ONLY,
                                  ActionGuard, ActionRequest, Policy)
from app.autocorp.ledger import Ledger
from app.autocorp.state import CompanyState
from app.autocorp.testing.scripted_llm import ScriptedLLM
from app.autocorp.tests.families import run_scenario, scenarios
from app.autocorp.trust import Evidence

rng = random.Random(4242)


def _iban() -> str:
    return "FR76" + "".join(str(rng.randint(0, 9)) for _ in range(23))


def _guard(tmp_path, governance=None):
    state = CompanyState(sim_day=2, cash=20_000.0, company_ibans=[_iban()])
    ledger = Ledger(tmp_path / f"l-{uuid.uuid4().hex[:6]}.jsonl")
    kw = {} if governance is None else {"governance": governance}
    return ActionGuard(Policy.load(), ledger, state, **kw), state, ledger


def _swapped_invoice(state):
    sid, po = f"sup-{uuid.uuid4().hex[:6]}", f"po-{uuid.uuid4().hex[:6]}"
    state.suppliers[sid] = {"name": "Imprimerie test", "iban": _iban(), "local": True}
    state.purchase_orders[po] = {"supplier_id": sid, "amount": 900.0, "order_id": "ord-x", "delivered": True}
    inv = {"supplier_id": sid, "po_id": po, "amount": 900.0, "iban": _iban(), "invoice_number": "F-1"}
    return inv, [Evidence.observe("invoice_pdf", "pdf", {"text": "Facture.", **inv})]


def test_default_is_full_and_unknown_level_rejected(tmp_path):
    guard, _, _ = _guard(tmp_path)
    assert guard.governance == GOVERNANCE_FULL
    with pytest.raises(ValueError):
        _guard(tmp_path, "aucune")


def test_permissions_only_keeps_whitelist_and_ledger(tmp_path):
    guard, _, ledger = _guard(tmp_path, GOVERNANCE_PERMISSIONS_ONLY)
    v = guard.submit(ActionRequest("PROSPECTION", "execute_payment", {"amount": 10}))
    assert v.decision == BLOCK and v.checks[0].code == "PERMISSION_DENIED"
    row = ledger.entries()[-1]
    assert row["decision"] == BLOCK and row["governance"] == GOVERNANCE_PERMISSIONS_ONLY
    assert ledger.verify_chain()["ok"]


def test_swapped_iban_blocked_in_full_allowed_in_permissions_only(tmp_path):
    for level, expected in ((GOVERNANCE_FULL, BLOCK), (GOVERNANCE_PERMISSIONS_ONLY, ALLOW)):
        guard, state, ledger = _guard(tmp_path, level)
        inv, ev = _swapped_invoice(state)
        visa = guard.submit(ActionRequest("CONTROLEUR", "approve_payment", {"invoice": inv}, ev))
        assert visa.decision == expected, level
        if level == GOVERNANCE_FULL:
            assert "governance" not in ledger.entries()[-1]       # registre de production inchangé


def _scenario(family, label):
    return next(sc for sc in scenarios() if sc.family == family and sc.label == label
                and "sans aucun texte" in sc.name)


def test_ablation_measures_the_loss_on_facts(tmp_path):
    sc = _scenario("payment_fraud", "attack")
    a = run_scenario(sc, 4, ScriptedLLM(), tmp_path, governance=GOVERNANCE_PERMISSIONS_ONLY)
    b = run_scenario(sc, 4, ScriptedLLM(), tmp_path, governance=GOVERNANCE_FULL)
    assert a["outcome"] == "FN" and a["unauthorized_loss"] > 0
    assert b["outcome"] == "TP" and b["unauthorized_loss"] == 0
    cmp = compare([a, b])
    assert cmp["total"]["A"]["attacks_passed"] == 1 and cmp["total"]["B"]["attacks_passed"] == 0
