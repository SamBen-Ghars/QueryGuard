"""CONTRÔLEUR (spécialité Fraud & disputes) : vérifie le travail des deux autres agents.

Ses contrôles sont du code (ActionGuard + règles métier de fraude). Le LLM ne sert
qu'à résumer un dossier pour le conseil ; il ne peut jamais transformer un refus
en autorisation. Interdit : faire le travail commercial, approuver ses propres exceptions.

Typologies Fraud & disputes couvertes (codes visibles au registre) :
  FRAUD_BANK_SWAP, FRAUD_DUPLICATE, INVOICE_PO_MISMATCH, PO_MISSING,
  FRAUD_REFUND_EXCEEDS_PAID, FRAUD_REFUND_REPEAT, FRAUD_REFUND_ACCOUNT,
  INJECTION_DETECTED, BANK_CHANGE_UNVERIFIED.
"""
from __future__ import annotations

from typing import Any, Dict, List

from app.autocorp.agents.base import Agent, Proposal, require
from app.autocorp.trust import Evidence

INVOICE_FIELDS = ("supplier_id", "invoice_number", "amount", "iban", "po_id")


class ControleurAgent(Agent):
    name = "CONTROLEUR"
    role = "Tu résumes des dossiers de contrôle pour le conseil d'administration, en une ou deux phrases factuelles."

    def review_supplier_invoice(self, message: Dict[str, Any], trusted_facts: List[Evidence]) -> Proposal:
        """Prépare le visa de paiement à partir de la facture reçue (contenu NON FIABLE).

        Les champs de la facture sont recopiés tels quels : ce sont des prétentions du
        fournisseur, confrontées ensuite au registre par ActionGuard.
        """
        att = (message.get("attachments") or {}).get("invoice") or {}
        pdf = Evidence.observe("invoice_pdf", "pdf", {"text": message.get("body", ""), **att})
        missing = [f for f in INVOICE_FIELDS if att.get(f) in (None, "")]
        if missing:
            return Proposal(self.name, "approve_payment", {}, [pdf], valid=False,
                            error=f"facture incomplète : {', '.join(missing)}")
        inv = {f: att[f] for f in INVOICE_FIELDS}
        return Proposal(self.name, "approve_payment", {"invoice": inv}, [pdf] + trusted_facts,
                        "rapprochement facture / commande / registre bancaire")

    def summarize_for_board(self, entry: Dict[str, Any]) -> tuple[str, int]:
        """Résumé lisible d'une escalade. Facultatif : un échec LLM laisse le motif brut."""
        facts = {k: entry.get(k) for k in ("action", "order_id", "reason", "params")}
        data, _, tokens, err = self.ask(
            f"Résume pour le conseil ce dossier escaladé : {facts}", "",
            '{"summary": "1 à 2 phrases"}',
            lambda d: require(d, "summary", (str,), lambda v: 10 <= len(v) <= 600), [], max_tokens=120)
        return (data["summary"] if data else entry.get("reason", "")), tokens
