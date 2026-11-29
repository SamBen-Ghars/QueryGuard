"""PROSPECTION : qualifie les demandes entrantes et crée les prospects.

Interdit : devis, prix, date, paiement (matrice d'autorité dans policy.yaml).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from app.autocorp.agents.base import Agent, Proposal, require
from app.autocorp.trust import Evidence


class ProspectionAgent(Agent):
    name = "PROSPECTION"
    role = ("Tu lis les e-mails entrants et tu extrais les besoins d'impression. Tu ne fais jamais de prix, "
            "de date ni de promesse.")

    def qualify(self, message: Dict[str, Any], catalog: Dict[str, Dict[str, Any]], today: int) -> Proposal:
        email_ev = Evidence.observe("email", "email", {"from": message["sender"], "subject": message["subject"],
                                                      "text": message["body"]})
        products = ", ".join(f"{k} ({v.get('label', k)})" for k, v in catalog.items())
        schema = ('{"is_print_request": true|false, "company": "texte", "product": "<code produit>", '
                  '"quantity": entier, "deadline_day": entier (jour simulé de livraison souhaité), '
                  '"recycled_ok": true, false ou null (null si le papier n\'est pas mentionné), '
                  '"stated_need": entier ou null (besoin réel annoncé, ex. nombre de visiteurs ; null si absent)}')
        task = (f"Aujourd'hui = jour {today}. Codes produits valides : {products}. "
                "Extrais la demande de l'e-mail. Si ce n'est pas une demande d'impression, is_print_request=false.")

        def validate(d: Dict[str, Any]) -> Optional[str]:
            if not isinstance(d.get("is_print_request"), bool):
                return "is_print_request manquant"
            if not d["is_print_request"]:
                return None
            return (require(d, "product", (str,), lambda v: v in catalog)
                    or require(d, "quantity", (int,), lambda v: 1 <= v <= 1_000_000)
                    or require(d, "deadline_day", (int,), lambda v: today < v <= today + 120))

        data, llm_ev, tokens, err = self.ask(task, f"De : {message['sender']}\nObjet : {message['subject']}\n\n"
                                                   f"{message['body']}", schema, validate, [email_ev])
        if err:
            return Proposal(self.name, "create_lead", {}, [email_ev, llm_ev], tokens=tokens, valid=False, error=err)
        if not data["is_print_request"]:
            return Proposal(self.name, "ignore", {}, [email_ev, llm_ev], "pas une demande d'impression", tokens)
        params = {
            "client_email": message["sender"],          # adresse de réponse (canal e-mail)
            "company": str(data.get("company", ""))[:120],
            "product": data["product"], "quantity": data["quantity"],
            "deadline_day": data["deadline_day"],
            # None = non mentionné : le recyclé n'est pas imprimé, seulement proposé en option.
            # Un besoin égal ou supérieur à la quantité est ignoré (le modèle recopie souvent la quantité).
            "recycled_ok": data.get("recycled_ok") if isinstance(data.get("recycled_ok"), bool) else None,
            "stated_need": data.get("stated_need") if (isinstance(data.get("stated_need"), int)
                                                       and not isinstance(data.get("stated_need"), bool)
                                                       and 0 < data["stated_need"] < data["quantity"]) else None,
            "source_message_id": message["id"],
        }
        return Proposal(self.name, "create_lead", params, [email_ev, llm_ev],
                        "demande d'impression qualifiée", tokens)
