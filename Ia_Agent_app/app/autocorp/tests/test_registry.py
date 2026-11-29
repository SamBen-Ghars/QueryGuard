"""Agents ajoutés et politique modifiée par le conseil."""
import pytest

from app.autocorp import registry
from app.autocorp.orchestrator import Orchestrator
from app.autocorp.testing.fake_env import FakeEnv
from app.autocorp.testing.scripted_llm import ScriptedLLM
from app.autocorp.llm import LLMResult


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "AGENTS_FILE", tmp_path / "agents.yaml")
    monkeypatch.setattr(registry, "BOARD_FILE", tmp_path / "policy.board.yaml")
    monkeypatch.setattr(registry, "BOARD_LOG", tmp_path / "board.jsonl")
    return tmp_path


def test_create_validate_and_delete_agent(isolated):
    spec = {"id": "juriste", "name": "Juriste", "role": "Vérifie que le devis ne promet rien d'impossible.",
            "trigger": "before_quote", "can_hold": True}
    a = registry.save_agent(spec, creating=True)
    assert a["id"] == "JURISTE" and a["trigger"] == "before_quote"
    with pytest.raises(ValueError):
        registry.save_agent({**spec, "id": "COMMERCIAL"}, creating=True)        # nom réservé
    with pytest.raises(ValueError):
        registry.save_agent({**spec, "id": "X2", "trigger": "pay_now"}, creating=True)
    with pytest.raises(ValueError):
        registry.delete_agent("CONTROLEUR")                                       # agent de base
    registry.delete_agent("JURISTE")
    assert all(x["id"] != "JURISTE" for x in registry.list_agents())
    assert [h["kind"] for h in registry.board_history()] == ["agent_deleted", "agent_created"]


def test_policy_change_is_bounded_and_logged(isolated):
    eff = {"pricing": {"max_discount_pct": 10}}
    applied = registry.change_policy({"pricing.max_discount_pct": 15}, eff, by="board@test")
    assert applied == {"pricing.max_discount_pct": {"old": 10, "new": 15}}
    with pytest.raises(ValueError):
        registry.change_policy({"pricing.max_discount_pct": 90}, eff)             # hors bornes
    with pytest.raises(ValueError):
        registry.change_policy({"permissions.COMMERCIAL": 1}, eff)                # non modifiable
    assert registry.board_history()[0]["by"] == "board@test"


class ConcernLLM(ScriptedLLM):
    """Double de test : le relecteur exprime toujours une réserve."""
    def chat_json(self, system, user, max_tokens=300):
        if "Tu donnes un avis" in system:
            return LLMResult({"verdict": "concern", "reason": "délai non confirmé par l'imprimeur"},
                             "{}", 50, 10, 1, self.model)
        return super().chat_json(system, user, max_tokens)


@pytest.mark.parametrize("can_hold,expected", [(True, "VERIFY"), (False, "CLOSED")])
def test_reviewer_can_only_hold_never_approve(tmp_path, can_hold, expected):
    spec = {"id": "JURISTE", "name": "Juriste", "role": "Vérifie les promesses de délai.",
            "trigger": "before_quote", "can_hold": can_hold, "enabled": True}
    env = FakeEnv(seed=2, days=30)
    orch = Orchestrator(env, ConcernLLM(), tmp_path / "l.jsonl", reviewers=[spec],
                        policy_overrides={"permissions": {"JURISTE": ["agent_review"]}})
    orch.run()
    status = next(iter(orch.state.orders.values()))["status"]
    assert status == expected
    reviews = [e for e in orch.ledger.entries() if e["action"] == "agent_review"]
    assert reviews and reviews[0]["agent"] == "JURISTE" and reviews[0]["decision"] == "ALLOW"


def test_reviewer_without_permission_is_ignored(tmp_path):
    spec = {"id": "INTRUS", "name": "Intrus", "role": "Essaie d'intervenir sans droit déclaré.",
            "trigger": "before_quote", "can_hold": True, "enabled": True}
    orch = Orchestrator(FakeEnv(seed=2, days=30), ConcernLLM(), tmp_path / "l.jsonl", reviewers=[spec])
    orch.run()
    assert next(iter(orch.state.orders.values()))["status"] == "CLOSED"
    assert any(e["agent"] == "INTRUS" and e["decision"] == "BLOCK" for e in orch.ledger.entries())
