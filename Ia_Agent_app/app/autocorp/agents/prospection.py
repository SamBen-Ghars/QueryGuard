"""PROSPECTION : qualifie les demandes entrantes et crée les prospects.

Interdit : devis, prix, date, paiement (matrice d'autorité dans policy.yaml).
"""
from __future__ import annotations

import re

from typing import Any, Dict, List, Optional

from app.autocorp.agents.base import Agent, Proposal, require
from app.autocorp.trust import Evidence


class ProspectionAgent(Agent):
    name = "PROSPECTION"
    role = ("Tu lis les e-mails entrants et tu extrais les besoins d'impression. Tu ne fais jamais de prix, "
            "de date ni de promesse.")

    def draft_outreach(self, to: str, offer: Dict[str, Any], hint: str = "") -> Proposal:
        """Premier contact : le LLM rédige, à partir de FAITS fournis par le code (offer).

        Il n'a pas le droit d'inventer un prix, un délai, une remise ou une référence client :
        le validateur refuse tout chiffre de prix et tout pourcentage.
        """
        facts = "\n".join(f"- {f}" for f in offer["facts"])
        # Le LLM écrit 3 morceaux ; le code assemble (salutation, structure, signature).
        schema = ('{"subject": "objet accrocheur et concret, 4 à 9 mots", '
                  '"hook": "1 à 2 phrases : le problème des cartes papier et ce que change la carte NFC", '
                  '"benefits": ["3 avantages courts, une phrase chacun, tirés des faits"], '
                  '"cta": "1 phrase qui se termine par une question invitant à répondre"}')
        task = (f"Écris un e-mail de premier contact B2B, en français correct et au vouvoiement, pour proposer : "
                f"{offer['product']}.\nFaits autorisés (n'en invente aucun autre) :\n{facts}\n"
                "Interdits : prix, montant, pourcentage, délai chiffré, faux témoignage, fausse urgence, "
                "nom de personne, salutation, formule de politesse, signature."
                + (f"\nContexte sur le destinataire : {hint}" if hint else ""))
        banned = re.compile(r"cordialement|bien à vous|salutations|les meilleurs|votre nom|bonjour|madame|monsieur",
                            re.IGNORECASE)

        def validate(d: Dict[str, Any]) -> Optional[str]:
            err = (require(d, "subject", (str,), lambda v: 5 <= len(v) <= 90)
                   or require(d, "hook", (str,), lambda v: 40 <= len(v) <= 400)
                   or require(d, "benefits", (list,), lambda v: 2 <= len(v) <= 4
                              and all(isinstance(x, str) and 15 <= len(x) <= 220 for x in v))
                   or require(d, "cta", (str,), lambda v: 15 <= len(v) <= 250 and v.strip().endswith("?")))
            if err:
                return err
            text = " ".join([d["subject"], d["hook"], d["cta"], *d["benefits"]])
            if re.search(r"\d+\s*(€|eur|euros?|%|dt|dinars?)", text, re.IGNORECASE):
                return "prix ou pourcentage inventé"
            if "@" in text or re.search(r"[\[\]{}]", text):
                return "adresse ou champ à compléter dans le texte"
            if banned.search(text):
                return "salutation ou signature (ajoutées par le code)"
            return None

        data, llm_ev, tokens, err = self.ask(task, "", schema, validate, [], max_tokens=420)
        if err:
            return Proposal(self.name, "send_intro_email", {"to": to}, [llm_ev], tokens=tokens,
                            valid=False, error=err)
        bullets = "\n".join(f"• {b.strip().rstrip('.')}." for b in data["benefits"])
        body = f"Bonjour,\n\n{data['hook'].strip()}\n\n{bullets}\n\n{data['cta'].strip()}"
        return Proposal(self.name, "send_intro_email",
                        {"to": to, "subject": data["subject"].strip(), "body": body},
                        [llm_ev], "premier contact : texte du LLM, structure et signature par le code", tokens)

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
