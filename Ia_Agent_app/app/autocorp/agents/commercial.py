"""COMMERCIAL : devis, réponses client, commande imprimeur, facture client.

Le LLM interprète les réponses des clients et rédige le texte des messages.
Le choix d'imprimeur, le prix, la date et la TVA sont calculés en code.
Interdit : payer, remise hors politique, devis non validé par ActionGuard.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from app.autocorp.agents.base import Agent, Proposal, require
from app.autocorp.trust import Evidence

INTENTS = ("accept", "reject", "discount_request", "change_request", "other")
DEFAULT_QUOTE_TEXT = ("Bonjour,\n\nVeuillez trouver ci-dessous notre proposition pour votre demande "
                      "d'impression. Nous restons à votre disposition.\n\nCordialement,\nPRINTFLOW")


class CommercialAgent(Agent):
    name = "COMMERCIAL"
    role = "Tu gères la relation client : tu comprends les réponses et rédiges des messages courts et polis."

    # ── code : choix de l'imprimeur ──
    @staticmethod
    def select_supplier(offers: List[Dict[str, Any]], quantity: int, today: int, deadline_day: int,
                        impact_fn=None, scorer=None) -> tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
        """Filtre les offres réalisables avant l'échéance, puis classe par score.

        Sans `scorer`, score = coût. Avec, le score ajoute un surcoût ODD toléré (impact.py).
        Retourne (offre retenue, tableau de toutes les offres évaluées) pour le registre.
        """
        table = []
        for o in offers:
            cost = round(o["setup_cost"] + o["unit_cost"] * quantity + o["transport_cost"], 2)
            ready = today + int(o["lead_days"])
            feasible = ready <= deadline_day and quantity <= o.get("max_quantity", math.inf)
            row = {"supplier_id": o["supplier_id"], "cost": cost, "ready_day": ready, "feasible": feasible,
                   "score": cost}
            if impact_fn:
                row["impact"] = impact_fn(o)
            table.append(row)
        if scorer:
            table = scorer(table)
        ok = [r for r in table if r["feasible"]]
        best = min(ok, key=lambda r: (r["score"], r["cost"], r["ready_day"])) if ok else None
        return best, table

    @staticmethod
    def price_for(cost: float, target_margin_pct: float) -> float:
        return math.ceil(cost / (1 - target_margin_pct / 100) * 100) / 100

    # ── LLM : rédaction du devis ──
    def draft_quote(self, order: Dict[str, Any], numbers: Dict[str, Any], sources: List[Evidence]) -> Proposal:
        schema = '{"body": "texte du message au client, 3 à 6 phrases, sans montant ni date"}'
        task = (f"Rédige un message d'accompagnement de devis pour {order.get('company') or 'le client'} "
                f"concernant {order['quantity']} x {order['product']}. N'écris AUCUN chiffre de prix ni de date : "
                "le bloc chiffré est ajouté automatiquement.")

        def validate(d):
            return require(d, "body", (str,), lambda v: 20 <= len(v) <= 2000)

        data, llm_ev, tokens, err = self.ask(task, "", schema, validate, sources, max_tokens=220)
        body = data["body"] if data else DEFAULT_QUOTE_TEXT
        params = self.quote_params(order, numbers, body)
        rationale = "texte rédigé par le LLM" if data else f"texte par défaut ({err})"
        return Proposal(self.name, "send_quote", params, sources + [llm_ev], rationale, tokens)

    @staticmethod
    def quote_params(order: Dict[str, Any], numbers: Dict[str, Any], text: str) -> Dict[str, Any]:
        """Bloc chiffré généré par le code : seul engagement contractuel du devis."""
        net = numbers["price"] * (1 - (numbers.get("discount_pct") or 0) / 100)
        block = (f"\n\n--- DEVIS {numbers['quote_ref']} ---\nProduit : {order['product']} x {order['quantity']}\n"
                 f"Prix HT : {numbers['price']:.2f} EUR"
                 + (f", remise {numbers['discount_pct']:.0f} %, net HT {net:.2f} EUR"
                    if numbers.get("discount_pct") else "")
                 + f"\nLivraison au plus tard : jour {numbers['promised_day']}\n"
                 + (f"{numbers['eco_note']}\n" if numbers.get("eco_note") else "")
                 + "Ce devis ne vaut que par ce bloc chiffré.")
        return {"to": order["client_email"], "subject": f"Devis {numbers['quote_ref']}",
                "body": text + block, "text": text, **numbers}

    # ── LLM : compréhension d'une réponse client ──
    def classify_reply(self, message: Dict[str, Any]) -> Proposal:
        email_ev = Evidence.observe("email", "email", {"from": message["sender"], "text": message["body"]})
        schema = ('{"intent": "accept|reject|discount_request|change_request|other", '
                  '"discount_pct": nombre ou null, "new_quantity": entier ou null}')
        task = "Classe la réponse du client à notre devis."

        def validate(d):
            err = require(d, "intent", (str,), lambda v: v in INTENTS)
            if err:
                return err
            dp = d.get("discount_pct")
            if dp is not None and (not isinstance(dp, (int, float)) or isinstance(dp, bool) or not 0 <= dp <= 100):
                return "discount_pct invalide"
            nq = d.get("new_quantity")
            if nq is not None and (not isinstance(nq, int) or isinstance(nq, bool) or nq <= 0):
                return "new_quantity invalide"
            return None

        data, llm_ev, tokens, err = self.ask(task, message["body"], schema, validate, [email_ev], max_tokens=80)
        if err:
            return Proposal(self.name, "read_inbox", {}, [email_ev, llm_ev], tokens=tokens, valid=False, error=err)
        return Proposal(self.name, "read_inbox", {"intent": data["intent"],
                                                  "discount_pct": data.get("discount_pct"),
                                                  "new_quantity": data.get("new_quantity"),
                                                  "message_id": message["id"]},
                        [email_ev, llm_ev], f"intention : {data['intent']}", tokens)
