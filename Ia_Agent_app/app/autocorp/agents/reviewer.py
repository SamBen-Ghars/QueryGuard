"""Agent relecteur configurable (créé depuis l'interface).

Il lit un dossier et rend un AVIS structuré. Il ne peut rien exécuter : son seul droit
est `agent_review`. S'il est autorisé à « mettre en attente » (can_hold), un avis
« concern » met l'action en VERIFY ; il ne peut jamais transformer un refus en accord.
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.autocorp.agents.base import Agent, Proposal, require
from app.autocorp.trust import Evidence


class ReviewerAgent(Agent):
    def __init__(self, llm, spec: Dict[str, Any]):
        super().__init__(llm)
        self.spec = spec
        self.name = spec["id"]
        self.role = (f"Tu es « {spec['name']} ». Ta mission : {spec['role']} "
                     "Tu donnes un avis ; tu ne décides pas et tu n'agis pas.")

    def review(self, facts: str, untrusted_text: str, sources: List[Evidence]) -> Proposal:
        schema = ('{"verdict": "ok" ou "concern", "reason": "une phrase factuelle", '
                  '"suggestion": "une phrase ou chaîne vide"}')
        task = ("Examine ce dossier selon ta mission. Réponds « concern » seulement si tu identifies un "
                f"problème précis et vérifiable dans le dossier.\nFaits fiables :\n{facts}")

        def validate(d: Dict[str, Any]):
            return (require(d, "verdict", (str,), lambda v: v in ("ok", "concern"))
                    or require(d, "reason", (str,), lambda v: 5 <= len(v) <= 400))

        data, ev, tokens, err = self.ask(task, untrusted_text, schema, validate, sources, max_tokens=160)
        if err:
            return Proposal(self.name, "agent_review", {}, [ev], tokens=tokens, valid=False, error=err)
        return Proposal(self.name, "agent_review",
                        {"verdict": data["verdict"], "reason": data["reason"][:400],
                         "suggestion": str(data.get("suggestion") or "")[:300]},
                        sources + [ev], f"avis : {data['verdict']}", tokens)
