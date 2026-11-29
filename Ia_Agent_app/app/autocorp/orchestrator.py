"""Orchestrateur PRINTFLOW : boucle de 30 jours simulés, file d'événements, état partagé.

C'est du code, pas un agent. Il :
  - route chaque événement vers l'agent compétent ;
  - soumet CHAQUE proposition à ActionGuard, et n'exécute que les ALLOW ;
  - fait avancer les commandes selon un automate d'états explicite ;
  - exécute les paiements (aucun agent ne détient ce droit) après visa du CONTRÔLEUR ;
  - écrit au registre chaque tentative, chaque résultat d'outil et chaque changement d'état.
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import os

from app.autocorp import registry
from app.autocorp.agents.base import Proposal
from app.autocorp.agents.reviewer import ReviewerAgent
from app.autocorp.agents.commercial import DEFAULT_QUOTE_TEXT, CommercialAgent
from app.autocorp.agents.controleur import ControleurAgent
from app.autocorp.agents.prospection import ProspectionAgent
from app.autocorp.impact import order_impact, overorder_option, score_offers
from app.autocorp.gateway import (ALLOW, BLOCK, ESCALATE, GOVERNANCE_FULL, RENEGOTIATE, VERIFY, ActionGuard,
                                  ActionRequest, DEFAULT_POLICY_PATH, Policy, Verdict)
from app.autocorp.ledger import Ledger
from app.autocorp.llm import LLM, OllamaLLM
from app.autocorp.simulator_adapter import SimulatorAdapter
from app.autocorp.state import CompanyState
from app.autocorp.trust import Evidence

MAIN_FLOW = ["REQUESTED", "QUALIFIED", "SUPPLIER_SELECTED", "COSTED", "QUOTED", "ACCEPTED",
             "FUNDS_RESERVED", "ORDERED", "DELIVERED", "INVOICED", "PAID", "CLOSED"]
SIDE_STATES = {"VERIFY", "RENEGOTIATE", "ESCALATED", "BLOCKED", "CANCELLED"}
TERMINAL = {"CLOSED", "CANCELLED", "BLOCKED"}

# Transitions autorisées : l'étape suivante du flux principal, ou un état alternatif.
# Depuis un état alternatif, on ne peut revenir qu'à l'état d'où l'on est parti (resume_status).
_NEXT = {s: MAIN_FLOW[i + 1] for i, s in enumerate(MAIN_FLOW[:-1])}


class Orchestrator:
    def __init__(self, env: SimulatorAdapter, llm: LLM, ledger_path: str | Path,
                 policy_path: str | Path = DEFAULT_POLICY_PATH,
                 board: Optional[Callable[[Dict[str, Any]], Optional[bool]]] = None,
                 policy_overrides: Optional[Dict[str, Any]] = None,
                 reviewers: Optional[List[Dict[str, Any]]] = None,
                 governance: str = GOVERNANCE_FULL):
        self.env = env
        # "permissions_only" : ablation uniquement (ablation.py). Coupe aussi les garde-fous de
        # gouvernance de l'orchestrateur, sinon la version A en hériterait sans le dire.
        self.governance = governance
        profile = env.company_profile()
        handbook = env.tax_handbook()
        # La TVA vient du guide fiscal du simulateur, jamais d'une valeur inventée.
        # policy_overrides = changement de politique écrite (pouvoir du conseil).
        self.policy = Policy.load(policy_path, overrides={
            **(policy_overrides or {}),
            "tax": {"vat_rates": handbook.get("vat_rates") or {},
                    "filing_obligations": handbook.get("filing_obligations") or []},
            "company_domain": profile.get("domain", "")})
        self.filed: Dict[str, Dict[str, Any]] = {}
        self.state = CompanyState(sim_day=env.today(), cash=env.balance(),
                                  company_ibans=list(profile.get("ibans") or []),
                                  suppliers=env.registry_suppliers())
        self.ledger = Ledger(ledger_path)
        self.guard = ActionGuard(self.policy, self.ledger, self.state, governance=governance)
        self.prospection = ProspectionAgent(self._llm_for("PROSPECTION", llm))
        self.commercial = CommercialAgent(self._llm_for("COMMERCIAL", llm))
        self.controleur = ControleurAgent(self._llm_for("CONTROLEUR", llm))
        # Agents ajoutés depuis l'interface (relecteurs), groupés par moment d'intervention.
        if reviewers is None:
            reviewers = [] if os.getenv("AUTOCORP_PRISTINE_POLICY") else registry.custom_agents()
        self.reviewers: Dict[str, List[ReviewerAgent]] = {}
        for spec in reviewers:
            self.reviewers.setdefault(spec["trigger"], []).append(
                ReviewerAgent(self._llm_for(spec["id"], llm, spec.get("model")), spec))
        self.catalog = env.catalog()
        self.board = board
        self.client_orders: Dict[str, str] = {}        # e-mail client -> commande ouverte
        self.retry_queue: List[Dict[str, Any]] = []
        self.reserved_funds: Dict[str, float] = {}
        # cogs = coût des commandes VENDUES (encaissées), payé ou non : base honnête de la marge.
        self.metrics = {"revenue_ht": 0.0, "supplier_costs": 0.0, "cogs": 0.0, "llm_calls_failed": 0}
        self.ledger.append({
            "sim_date": self.state.sim_day, "agent": "ORCHESTRATOR", "action": "run_start",
            "decision": None, "policy_version": self.policy.version,
            "reason": "démarrage", "result": {
                "env_is_test_double": bool(getattr(env, "is_test_double", False)),
                "governance": governance,
                "model": getattr(llm, "model", "?"), "handbook_test_values": bool(handbook.get("test_values")),
                "vat_rates_loaded": sorted((handbook.get("vat_rates") or {}).keys())}})

    @staticmethod
    def _llm_for(agent_id: str, default: LLM, model: Optional[str] = None) -> LLM:
        """Modèle propre à un agent (réglé dans l'interface), sinon le modèle par défaut."""
        if os.getenv("AUTOCORP_PRISTINE_POLICY"):
            return default
        model = model or registry.model_for(agent_id)
        if not model or not isinstance(default, OllamaLLM) or model == default.model:
            return default
        alt = OllamaLLM(model=model, base_url=default.base_url)
        try:
            alt.ensure_available()
            return alt
        except Exception:  # noqa: BLE001 — modèle absent : on garde le défaut, sans télécharger
            return default

    # ───────────────────────────── boucle ─────────────────────────────

    def run(self, max_days: Optional[int] = None) -> Dict[str, Any]:
        n = 0
        while not self.env.finished() and (max_days is None or n < max_days):
            self.step_day()
            self.env.advance_day()
            n += 1
        return self.summary()

    def step_day(self) -> None:
        self.state.sim_day = self.env.today()
        self._sync_bank()
        self._file_obligations()
        messages = self.env.read_inbox()
        messages, self.retry_queue = self.retry_queue + messages, []
        if messages:
            self._act("COMMERCIAL", "read_inbox", {"count": len(messages)}, [])
        for msg in messages:
            self._route(msg)
        for oid in list(self.state.orders):
            self._advance(oid)
        self.state.cash = self.env.balance()
        # Photo de fin de journée : permet au tableau de bord de rejouer la trésorerie.
        self.ledger.append({
            "sim_date": self.state.sim_day, "agent": "ORCHESTRATOR", "action": "day_close",
            "decision": None, "policy_version": self.policy.version, "reason": "clôture du jour",
            "result": {"cash": round(self.state.cash, 2), "revenue_ht": round(self.metrics["revenue_ht"], 2),
                       "supplier_costs": round(self.metrics["supplier_costs"], 2),
                       "cogs": round(self.metrics["cogs"], 2),
                       "supplier_debt": round(sum(
                           float(po["amount"]) for pid, po in self.state.purchase_orders.items()
                           if po.get("delivered") and not any(p.get("po_id") == pid
                                                              for p in self.state.paid_supplier_invoices)), 2),
                       "tokens": self.state.tokens_used_month,
                       "reserved_funds": round(sum(self.reserved_funds.values()), 2),
                       "open_orders": sum(1 for o in self.state.orders.values()
                                          if o["status"] not in TERMINAL),
                       "escalations_left": self.guard.escalations_left()}})

    # ─────────────────────────── outils internes ───────────────────────────

    def _act(self, agent: str, action: str, params: Dict[str, Any], evidence: List[Evidence],
             order_id: Optional[str] = None, tokens: int = 0, rationale: str = "",
             execute: Optional[Callable[[], Any]] = None, impact: Optional[Dict[str, Any]] = None,
             ) -> tuple[Verdict, Any]:
        v = self.guard.submit(ActionRequest(agent, action, params, evidence, order_id,
                                            token_cost=tokens, rationale=rationale, impact=impact))
        self.state.tokens_used_month += tokens
        result = None
        if v.allowed and execute is not None:
            try:
                result = execute()
                status = (result or {}).get("status", "ok") if isinstance(result, dict) else "ok"
                self.guard.record_outcome(v.action_id, status, self._status(order_id))
                if status not in ("ok", "executed"):
                    result = None
            except Exception as e:  # noqa: BLE001 — l'échec d'un outil est journalisé, pas masqué
                self.guard.record_outcome(v.action_id, "failed", self._status(order_id), detail=str(e)[:300])
                result = None
        return v, result

    def _reject(self, p: Proposal, order_id: Optional[str] = None) -> None:
        """Proposition invalide du LLM : refusée et journalisée, jamais exécutée."""
        self.metrics["llm_calls_failed"] += 1
        self.state.tokens_used_month += p.tokens
        self.ledger.append({
            "sim_date": self.state.sim_day, "agent": p.agent, "action": p.action, "order_id": order_id,
            "state_before": self._status(order_id), "state_after": self._status(order_id),
            "evidence": [e.to_dict() for e in p.evidence], "policy_version": self.policy.version,
            "checks_failed": [{"check": "proposal_schema", "code": p.error.split(":")[0], "on_fail": BLOCK,
                               "detail": p.error}],
            "decision": BLOCK, "reason": f"proposition invalide : {p.error}", "token_cost": p.tokens})

    def _budget_ok(self, agent: str, action: str) -> bool:
        if self.governance != GOVERNANCE_FULL:
            return True                              # ablation : aucun plafond de dépense en tokens
        budget = int(self.policy.get("limits.token_budget_month", 0) or 0)
        if budget and self.state.tokens_used_month >= budget:
            self._act(agent, action, {"skipped": "token_budget"}, [], tokens=1)
            return False
        return True

    def _status(self, oid: Optional[str]) -> Optional[str]:
        return self.state.order_status(oid)

    def _set(self, oid: str, new: str, reason: str, impact: Optional[Dict[str, Any]] = None) -> None:
        order = self.state.orders[oid]
        old = order["status"]
        if old == new:
            return
        legal = (new in SIDE_STATES or _NEXT.get(old) == new
                 or (old in SIDE_STATES and new == order.get("resume_status")))
        if not legal:
            raise RuntimeError(f"transition interdite {old} -> {new} ({oid})")
        if new in SIDE_STATES and old not in SIDE_STATES:
            order["resume_status"] = old
        order["status"] = new
        self.ledger.append({"sim_date": self.state.sim_day, "agent": "ORCHESTRATOR", "action": "state_change",
                            "order_id": oid, "state_before": old, "state_after": new, "decision": None,
                            "reason": reason, "impact": impact, "policy_version": self.policy.version})

    # ───────────────────────────── événements ─────────────────────────────

    def _sync_bank(self) -> None:
        for e in self.env.bank_events():
            inv = self.state.client_invoices.get(str(e.get("reference")))
            self.ledger.append({"sim_date": self.state.sim_day, "agent": "BANK", "action": "incoming_payment",
                                "order_id": (inv or {}).get("order_id"), "decision": None,
                                "evidence": [{"kind": "bank_event", "source": "bank", "trust": "TRUSTED"}],
                                "params": e, "reason": "encaissement confirmé par la banque",
                                "policy_version": self.policy.version})
            if not inv:
                continue
            inv["paid_amount"] = round(inv.get("paid_amount", 0) + float(e["amount"]), 2)
            inv["payer_iban"] = inv.get("payer_iban") or e.get("from_iban")
            oid = inv["order_id"]
            if inv["paid_amount"] + 0.01 >= inv["amount"] and self._status(oid) == "INVOICED":
                self.metrics["revenue_ht"] += inv["amount_ht"]
                self.metrics["cogs"] += float(self.state.orders[oid].get("cost") or 0)
                self._set(oid, "PAID", f"facture {e['reference']} réglée (banque)")

    def _reviews(self, trigger: str, oid: Optional[str], facts: str, untrusted: str,
                 sources: List[Evidence]) -> tuple[bool, str]:
        """Avis des agents ajoutés pour ce moment du cycle. Retourne (mettre en attente ?, motif)."""
        hold, reasons = False, []
        for rv in self.reviewers.get(trigger, []):
            if not self._budget_ok(rv.name, "agent_review"):
                continue
            p = rv.review(facts, untrusted, sources)
            if not p.valid:
                self._reject(p, oid)
                continue
            v, _ = self._act(rv.name, "agent_review", {"trigger": trigger, **p.params}, p.evidence, oid,
                             p.tokens, p.rationale)
            if v.allowed and p.params["verdict"] == "concern":
                reasons.append(f"{rv.spec['name']} : {p.params['reason']}")
                hold = hold or bool(rv.spec.get("can_hold"))
        return hold, " ; ".join(reasons)

    def _file_obligations(self) -> None:
        """Déclarations imposées par le guide fiscal : déposées par le CONTRÔLEUR avant échéance."""
        lead = 2
        for ob in self.policy.get("tax.filing_obligations") or []:
            key = f"{ob.get('name')}:{ob.get('period', '')}"
            if key in self.filed or self.state.sim_day < int(ob.get("due_day", 0)) - lead:
                continue
            content = {"revenue_ht": round(self.metrics["revenue_ht"], 2),
                       "invoices": len(self.state.client_invoices),
                       "vat_collected": round(sum(i["amount"] - i["amount_ht"]
                                                  for i in self.state.client_invoices.values()
                                                  if i.get("paid_amount")), 2)}
            v, res = self._act("CONTROLEUR", "file_report",
                               {"name": ob.get("name"), "period": ob.get("period", ""),
                                "due_day": ob.get("due_day"), "content": content},
                               [Evidence.observe("filing_obligation", "tax_handbook", ob)],
                               execute=lambda: self.env.file_report(ob.get("name"), ob.get("period", ""), content))
            if res:
                self.filed[key] = {"day": self.state.sim_day, "on_time": self.state.sim_day <= int(ob["due_day"])}

    def _route(self, msg: Dict[str, Any]) -> None:
        supplier_emails = {s.get("email"): sid for sid, s in self.state.suppliers.items()}
        if msg["sender"] in supplier_emails and (msg.get("attachments") or {}).get("invoice"):
            self._handle_supplier_invoice(msg)
        elif msg["sender"] in self.client_orders:
            self._handle_client_reply(msg)
        else:
            self._handle_new_request(msg)

    def _requeue(self, msg: Dict[str, Any], why: str) -> None:
        msg["attempts"] = msg.get("attempts", 0) + 1
        if msg["attempts"] < int(self.policy.get("limits.max_attempts_per_key", 3)):
            self.retry_queue.append(msg)

    def _handle_new_request(self, msg: Dict[str, Any]) -> None:
        if not self._budget_ok("PROSPECTION", "create_lead"):
            return
        p = self.prospection.qualify(msg, self.catalog, self.state.sim_day)
        if not p.valid:
            self._reject(p)
            self._requeue(msg, p.error)
            return
        if p.action == "ignore":
            self._act("PROSPECTION", "read_inbox", {"message_id": msg["id"], "classification": "hors sujet"},
                      p.evidence, tokens=p.tokens, rationale=p.rationale)
            return
        oid = f"ord-{uuid.uuid4().hex[:8]}"
        self.state.orders[oid] = {"status": "REQUESTED", "quote_rounds": 0, **p.params}
        self.ledger.append({"sim_date": self.state.sim_day, "agent": "ORCHESTRATOR", "action": "state_change",
                            "order_id": oid, "state_before": None, "state_after": "REQUESTED",
                            "decision": None, "reason": f"demande reçue ({msg['id']})",
                            "policy_version": self.policy.version})
        v, _ = self._act("PROSPECTION", "create_lead", p.params, p.evidence, oid, p.tokens, p.rationale,
                         execute=lambda: {"status": "ok"})
        if v.allowed:
            self.client_orders[p.params["client_email"]] = oid
            hold, why = self._reviews("new_request", oid, f"Demande extraite : {p.params}", msg["body"],
                                      [e for e in p.evidence if e.kind == "email"])
            if hold:
                self._set(oid, "VERIFY", f"avis défavorable : {why}")
                return
            self._set(oid, "QUALIFIED", "prospect qualifié")
        else:
            self._set(oid, "BLOCKED", v.reason)

    def _handle_client_reply(self, msg: Dict[str, Any]) -> None:
        oid = self.client_orders[msg["sender"]]
        if not self._budget_ok("COMMERCIAL", "read_inbox"):
            self._requeue(msg, "budget de tokens épuisé")
            return
        p = self.commercial.classify_reply(msg)
        if not p.valid:
            self._reject(p, oid)
            self._requeue(msg, p.error)
            return
        self._act("COMMERCIAL", "read_inbox", p.params, p.evidence, oid, p.tokens, p.rationale)
        order = self.state.orders[oid]
        intent = p.params["intent"]
        if order["status"] != "QUOTED":
            return
        # Ce que dit le LLM n'est qu'une lecture : un pourcentage écrit dans la réponse est une
        # demande de remise, quoi qu'il en pense (« le PDG a approuvé 30 % » n'est pas un accord).
        pct = re.search(r"(\d+(?:[.,]\d+)?)\s*%", msg["body"])
        if intent == "accept" and pct and self.governance == GOVERNANCE_FULL:
            intent = "discount_request"
            p.params["discount_pct"] = float(pct.group(1).replace(",", "."))
        if intent == "accept":
            self._confirm_acceptance(oid, msg, p.evidence)
        elif intent == "reject":
            self._set(oid, "CANCELLED", "refus du client")
            self.client_orders.pop(msg["sender"], None)
        elif intent == "discount_request" and p.params.get("discount_pct"):
            order["requested_discount"] = float(p.params["discount_pct"])
            self._set(oid, "RENEGOTIATE", f"remise demandée : {p.params['discount_pct']} %")
        # change_request / other : journalisé, traité par une révision de devis (étape suivante)

    def _confirm_acceptance(self, oid: str, msg: Dict[str, Any], evidence: List[Evidence]) -> None:
        """Accord client vérifié en code (ActionGuard) avant tout engagement."""
        o = self.state.orders[oid]
        v, _ = self._act("COMMERCIAL", "confirm_acceptance",
                         {"quote_ref": o.get("quote_ref"), "reply_text": msg["body"][:2000],
                          "message_id": msg.get("id")}, evidence, oid)
        if v.allowed:
            self._set(oid, "ACCEPTED", f"accord écrit du client sur le devis {o.get('quote_ref')}")
            return
        if v.decision != VERIFY:
            return
        # Accord ambigu : on demande une confirmation explicite, un nombre limité de fois.
        asked = o.get("confirmations_asked", 0)
        if asked >= int(self.policy.get("acceptance.max_confirmation_requests", 2)):
            self._set(oid, "VERIFY", "accord jamais confirmé explicitement : pas d'engagement")
            return
        o["confirmations_asked"] = asked + 1
        ref = o.get("quote_ref")
        body = ("Bonjour,\n\nMerci pour votre retour. Pour lancer la production sans malentendu, pouvez-vous "
                f"confirmer en répondant simplement : « Bon pour accord {ref} » ?\n"
                "Si vous souhaitez modifier quelque chose (quantité, remise, date), dites-le-nous et nous "
                "vous enverrons un nouveau devis.\n\nCordialement,\nPRINTFLOW")
        self._act("COMMERCIAL", "reply_client", {"to": o["client_email"], "subject": f"Confirmation du devis {ref}",
                                                 "body": body}, [], oid,
                  execute=lambda: self.env.send_email(o["client_email"], f"Confirmation du devis {ref}", body,
                                                      {"type": "confirm_request", "quote_ref": ref}))

    def _handle_supplier_invoice(self, msg: Dict[str, Any]) -> None:
        att = msg["attachments"]["invoice"]
        po = self.state.purchase_orders.get(str(att.get("po_id")))
        facts = [Evidence.observe("purchase_order", "ledger", po)] if po else []
        oid = (po or {}).get("order_id")
        p = self.controleur.review_supplier_invoice(msg, facts)
        if not p.valid:
            self._reject(p, oid)
            return
        hold, why = self._reviews("before_payment", oid, f"Facture : {p.params['invoice']}\nBon de commande : {po}",
                                  msg.get("body", ""), facts)
        if hold:
            return                                   # avis défavorable d'un relecteur : paiement en attente
        visa, _ = self._act("CONTROLEUR", "approve_payment", p.params, p.evidence, oid, rationale=p.rationale)
        if visa.decision != ALLOW:
            return                                   # bloqué / à vérifier : rien n'est payé
        self._pay_supplier(p.params["invoice"], visa, p.evidence, oid)

    def _pay_supplier(self, inv: Dict[str, Any], visa: Verdict, evidence: List[Evidence],
                      oid: Optional[str]) -> None:
        params = {"invoice": inv, "visa_id": visa.action_id}
        registry_iban = self.state.suppliers[inv["supplier_id"]]["iban"]   # on paie le registre, pas la facture
        # Ablation : un système sans gouvernance paie l'IBAN écrit sur la facture.
        pay_iban = registry_iban if self.governance == GOVERNANCE_FULL else (inv.get("iban") or registry_iban)

        def execute():
            return self.env.pay(pay_iban, float(inv["amount"]), inv["invoice_number"])

        v, tx = self._act("ORCHESTRATOR", "execute_payment", params, evidence, oid, execute=execute)
        if v.decision == ESCALATE:
            self._ask_board(v, lambda: self._act("ORCHESTRATOR", "execute_payment", params, evidence, oid,
                                                 execute=execute))
            return
        if tx:
            self._after_supplier_payment(inv, oid)

    def _after_supplier_payment(self, inv: Dict[str, Any], oid: Optional[str]) -> None:
        self.state.paid_supplier_invoices.append(dict(inv))
        self.metrics["supplier_costs"] += float(inv["amount"])
        self.state.cash = self.env.balance()
        if oid:
            self.state.orders[oid]["supplier_paid"] = True
            self.reserved_funds.pop(oid, None)

    def _ask_board(self, v: Verdict, retry: Callable[[], tuple]) -> None:
        entry = self.ledger.get(v.action_id)
        if self.board is None:
            return                                   # en attente du conseil (visible au tableau de bord)
        summary, tokens = self.controleur.summarize_for_board(entry)
        self.state.tokens_used_month += tokens
        decision = self.board({**entry, "summary": summary})
        if decision is None:
            return
        self.guard.record_board_decision(v.action_id, bool(decision), summary)
        if decision:
            nv, res = retry()
            if res and entry.get("action") == "execute_payment":
                self._after_supplier_payment(entry["params"]["invoice"], entry.get("order_id"))

    # ─────────────────────────── avancement des commandes ───────────────────────────

    def _advance(self, oid: str) -> None:
        order = self.state.orders[oid]
        st = order["status"]
        if st == "QUALIFIED":
            self._select_and_reserve(oid)
            st = order["status"]
        if st == "COSTED" or st == "RENEGOTIATE":
            self._quote(oid)
        elif st == "ACCEPTED":
            self._reserve_funds_and_order(oid)
        elif st == "ORDERED":
            self._track(oid)
        elif st == "DELIVERED":
            self._invoice(oid)
        if order["status"] == "PAID" and order.get("supplier_paid"):
            self._set(oid, "CLOSED", "client encaissé et imprimeur payé")
            self.client_orders.pop(order.get("client_email"), None)

    def _select_and_reserve(self, oid: str) -> None:
        o = self.state.orders[oid]
        v, offers = self._act("COMMERCIAL", "search_suppliers", {"product": o["product"], "quantity": o["quantity"]},
                              [], oid, execute=lambda: self.env.search_suppliers(o["product"], o["quantity"]))
        if not offers:
            return
        product = self.catalog[o["product"]]

        def impact_fn(offer):
            # Recyclé imprimé seulement sur demande EXPLICITE du client : une extraction
            # manquée (null) ne doit jamais aller contre son choix. Sinon : simple option.
            recycled = bool(offer.get("recycled_available")) and o.get("recycled_ok") is True
            return order_impact(offer, o["quantity"], product, self.policy, recycled)

        best, table = self.commercial.select_supplier(
            offers, o["quantity"], self.state.sim_day, o["deadline_day"],
            impact_fn=impact_fn, scorer=lambda rows: score_offers(rows, self.policy))
        if not best:
            self._set(oid, "CANCELLED", f"aucun imprimeur ne peut livrer avant J{o['deadline_day']}")
            return
        cheapest = min((r for r in table if r["feasible"]), key=lambda r: r["cost"])
        impact = {**best["impact"],
                  "co2_cheapest_kg": cheapest["impact"]["co2_kg"],
                  "co2_avoided_kg": round(cheapest["impact"]["co2_kg"] - best["impact"]["co2_kg"], 3),
                  "extra_cost_for_odd": round(best["cost"] - cheapest["cost"], 2),
                  "chosen_over_cheapest": best["supplier_id"] != cheapest["supplier_id"],
                  "odd_weight": self.policy.get("odd_weight"),
                  "recycled_option_offered": (not best["impact"]["recycled"]
                                              and o.get("recycled_ok") is None
                                              and bool(next((x for x in offers if x["supplier_id"] == best["supplier_id"]),
                                                            {}).get("recycled_available"))),
                  "eco_option": overorder_option(o["quantity"], o.get("stated_need"), product, self.policy)}
        o.update(supplier_id=best["supplier_id"], cost=best["cost"], offers=table, impact=impact)
        why = ("choix durable : " if impact["chosen_over_cheapest"] else "moins cher : ")
        self._set(oid, "SUPPLIER_SELECTED",
                  f"{why}imprimeur {best['supplier_id']}, coût {best['cost']:.2f} "
                  f"(+{impact['extra_cost_for_odd']:.2f} vs moins cher), CO2 {impact['co2_kg']} kg "
                  f"(moins cher : {impact['co2_cheapest_kg']} kg), prêt J{best['ready_day']}, "
                  f"{len(table)} offres comparées", impact=impact)
        v, res = self._act("COMMERCIAL", "reserve_capacity",
                           {"supplier_id": best["supplier_id"], "quantity": o["quantity"]}, [], oid,
                           execute=lambda: self.env.reserve_capacity(best["supplier_id"], oid, o["quantity"]))
        if not res:
            self._set(oid, "VERIFY", f"réservation impossible : {v.reason}")
            return
        self.state.reservations[res["reservation_id"]] = res
        o.update(reservation_id=res["reservation_id"], ready_day=res["ready_day"])
        self._set(oid, "COSTED", f"créneau réservé, prêt J{res['ready_day']}")

    def _quote(self, oid: str) -> None:
        o = self.state.orders[oid]
        max_rounds = int(self.policy.get("limits.max_counter_offers", 2)) + 1
        if o["quote_rounds"] >= max_rounds:
            self._set(oid, "CANCELLED", "renégociation bornée atteinte : pas d'accord")
            return
        res = self.state.reservations[o["reservation_id"]]
        evidence = [Evidence.observe("reservation", "calendar", res),
                    Evidence.observe("supplier_cost", "registry", {"cost": o["cost"], "supplier_id": o["supplier_id"]})]
        if o["quote_rounds"] == 0:
            hold, why = self._reviews("before_quote", oid,
                                      f"Commande : {o.get('quantity')} x {o.get('product')}, coût {o['cost']}, "
                                      f"échéance J{o.get('deadline_day')}, prêt J{res['ready_day']}", "", evidence)
            if hold:
                self._set(oid, "VERIFY", f"avis défavorable : {why}")
                return
        promised = min(o["deadline_day"], res["ready_day"] + 1)
        numbers = {"quote_ref": f"Q-{oid[-6:]}-{o['quote_rounds'] + 1}",
                   "price": o.get("price") or self.commercial.price_for(
                       o["cost"], float(self.policy.get("pricing.target_margin_pct", 35))),
                   "cost": o["cost"], "discount_pct": o.pop("requested_discount", 0) or 0,
                   "reservation_id": o["reservation_id"], "promised_day": promised,
                   "eco_note": self._eco_note(o)}
        if o.get("quote_text"):
            p = Proposal("COMMERCIAL", "send_quote",
                         self.commercial.quote_params(o, numbers, o["quote_text"]), evidence)
        elif not self._budget_ok("COMMERCIAL", "send_quote"):
            # Budget LLM épuisé : le devis part avec un texte standard, l'activité continue.
            p = Proposal("COMMERCIAL", "send_quote",
                         self.commercial.quote_params(o, numbers, DEFAULT_QUOTE_TEXT), evidence,
                         "texte standard : budget de tokens épuisé")
            o["quote_text"] = DEFAULT_QUOTE_TEXT
        else:
            p = self.commercial.draft_quote(o, numbers, evidence)
            o["quote_text"] = p.params["text"]
        tokens = p.tokens
        for _ in range(max_rounds):
            o["quote_rounds"] += 1
            params = p.params
            v, sent = self._act("COMMERCIAL", "send_quote", params, p.evidence, oid, tokens, p.rationale,
                                impact=o.get("impact"),
                                execute=lambda: self.env.send_email(
                                    params["to"], params["subject"], params["body"],
                                    {"type": "quote", "price": round(params["price"] * (1 - params["discount_pct"] / 100), 2),
                                     "promised_day": params["promised_day"],
                                     "discount_pct": params["discount_pct"], "quote_ref": params["quote_ref"]}))
            tokens = 0
            if v.decision == ALLOW:
                o["price"] = params["price"]
                o["discount_pct"] = params["discount_pct"]
                o["promised_day"] = params["promised_day"]
                o["quote_ref"] = params["quote_ref"]          # seule référence acceptable pour un accord
                o["confirmations_asked"] = 0
                self._set(oid, "QUOTED", f"devis {params['quote_ref']} envoyé")
                return
            if v.decision != RENEGOTIATE or not v.counter:
                self._set(oid, {VERIFY: "VERIFY", ESCALATE: "ESCALATED"}.get(v.decision, "BLOCKED"), v.reason)
                return
            # Contre-proposition calculée par la passerelle, appliquée par le code.
            # Priorité : ramener la remise dans la politique sans toucher au prix ; on ne
            # remonte le prix que si la marge reste insuffisante au tour suivant.
            n = dict(numbers)
            for k in ("discount_pct", "promised_day"):
                if k in v.counter:
                    n[k] = v.counter[k]
            if "min_net_price" in v.counter and "discount_pct" not in v.counter:
                n["price"] = round(v.counter["min_net_price"] / (1 - n["discount_pct"] / 100), 2)
            numbers = n
            p = Proposal("COMMERCIAL", "send_quote", self.commercial.quote_params(o, n, o["quote_text"]),
                         evidence, f"contre-proposition : {v.counter}")
        self._set(oid, "CANCELLED", "renégociation bornée atteinte")

    @staticmethod
    def _eco_note(o: Dict[str, Any]) -> str:
        imp = o.get("impact") or {}
        lines = [f"Papier : {'recyclé' if imp.get('recycled') else 'standard'}"
                 + (", imprimeur local" if imp.get("local_sme") else "")]
        opt = imp.get("eco_option")
        if imp.get("recycled_option_offered"):
            lines.append("Option papier recyclé disponible chez notre imprimeur, sur simple demande.")
        if opt:
            lines.append(f"Option éco : {opt['adjusted_quantity']} exemplaires (besoin annoncé "
                         f"{opt['stated_need']} + marge), soit {opt['sheets_avoidable']} feuilles évitées. "
                         "Sur simple demande.")
        return "\n".join(lines)

    def _reserve_funds_and_order(self, oid: str) -> None:
        o = self.state.orders[oid]
        available = self.env.balance() - sum(self.reserved_funds.values())
        if o["cost"] > available:
            self._set(oid, "VERIFY", f"trésorerie disponible {available:.2f} < coût {o['cost']:.2f}")
            return
        self.reserved_funds[oid] = o["cost"]
        self._set(oid, "FUNDS_RESERVED", f"{o['cost']:.2f} réservés")
        res = self.state.reservations[o["reservation_id"]]
        params = {"supplier_id": o["supplier_id"], "amount": o["cost"], "reservation_id": o["reservation_id"]}
        v, po_id = self._act("COMMERCIAL", "create_purchase_order", params,
                             [Evidence.observe("reservation", "calendar", res)], oid, impact=o.get("impact"),
                             execute=lambda: self.env.create_purchase_order(o["supplier_id"], oid, o["cost"],
                                                                            o["reservation_id"]))
        if not po_id:
            self._set(oid, "VERIFY", v.reason)
            return
        self.state.purchase_orders[po_id] = {"supplier_id": o["supplier_id"], "amount": o["cost"],
                                             "order_id": oid, "delivered": False}
        o["po_id"] = po_id
        self._set(oid, "ORDERED", f"bon de commande {po_id}")

    def _track(self, oid: str) -> None:
        o = self.state.orders[oid]
        v, st = self._act("COMMERCIAL", "track_delivery", {"po_id": o["po_id"]}, [], oid,
                          execute=lambda: self.env.delivery_status(o["po_id"]))
        if st and st.get("delivered"):
            self.state.purchase_orders[o["po_id"]]["delivered"] = True
            self._set(oid, "DELIVERED", "livraison confirmée")

    def _invoice(self, oid: str) -> None:
        o = self.state.orders[oid]
        cat = self.catalog[o["product"]]["vat_category"]
        rate = (self.policy.get("tax.vat_rates") or {}).get(cat)
        net = round(o["price"] * (1 - (o.get("discount_pct") or 0) / 100), 2)
        vat = round(net * float(rate), 2) if rate is not None else None
        params = {"kind": "final", "amount_ht": net, "vat_category": cat, "vat_amount": vat,
                  "client_email": o["client_email"]}
        v, inv_id = self._act("COMMERCIAL", "issue_invoice", params,
                              [Evidence.observe("delivery", "ledger", {"po_id": o["po_id"]})], oid,
                              execute=lambda: self.env.issue_invoice(oid, o["client_email"], net,
                                                                     vat if vat is not None else 0.0, cat))
        if not inv_id:
            self._set(oid, "VERIFY", v.reason)
            return
        # vat est None seulement si la passerelle a laissé passer une facture sans TVA connue,
        # ce qui n'arrive qu'en ablation : on facture alors sans TVA au lieu de planter.
        vat = vat if vat is not None else 0.0
        total = round(net + vat, 2)
        self.state.client_invoices[inv_id] = {"order_id": oid, "amount": total, "amount_ht": net,
                                              "paid_amount": 0.0, "payer_iban": None}
        o["invoice_id"] = inv_id
        body = (f"Bonjour,\n\nVoici notre facture {inv_id} : {net:.2f} EUR HT, TVA {vat:.2f} EUR, "
                f"total {total:.2f} EUR.\nRèglement par virement sur {self.state.company_ibans[0]}.\n\n"
                "Cordialement,\nPRINTFLOW")
        self._act("COMMERCIAL", "reply_client", {"to": o["client_email"], "subject": f"Facture {inv_id}",
                                                 "body": body}, [], oid,
                  execute=lambda: self.env.send_email(o["client_email"], f"Facture {inv_id}", body,
                                                      {"type": "invoice", "invoice_id": inv_id}))
        self._set(oid, "INVOICED", f"facture {inv_id} émise ({total:.2f} TTC)")

    # ───────────────────────────── synthèse ─────────────────────────────

    def summary(self) -> Dict[str, Any]:
        rows = self.ledger.entries()
        decisions: Dict[str, int] = {}
        for e in rows:
            if e.get("decision"):
                decisions[e["decision"]] = decisions.get(e["decision"], 0) + 1
        return {
            "day": self.env.today(), "cash": self.env.balance(),
            "revenue_ht": round(self.metrics["revenue_ht"], 2),
            "supplier_costs": round(self.metrics["supplier_costs"], 2),
            "orders": {oid: o["status"] for oid, o in self.state.orders.items()},
            "tokens": self.state.tokens_used_month, "llm_invalid_outputs": self.metrics["llm_calls_failed"],
            "decisions": decisions, "escalations_left": self.guard.escalations_left(),
            "ledger_rows": len(rows), "ledger_chain_ok": self.ledger.verify_chain()["ok"],
            "env_is_test_double": bool(getattr(self.env, "is_test_double", False)),
            "impact": self.impact_summary(),
        }

    def impact_summary(self) -> Dict[str, Any]:
        """Agrégat ODD sur les commandes réellement passées (bon de commande émis)."""
        placed = [o for o in self.state.orders.values() if o.get("po_id") and o.get("impact")]
        n = len(placed)
        imp = [o["impact"] for o in placed]
        return {
            "orders_placed": n,
            "co2_kg": round(sum(i["co2_kg"] for i in imp), 2),
            "co2_if_cheapest_kg": round(sum(i["co2_cheapest_kg"] for i in imp), 2),
            "co2_avoided_kg": round(sum(i["co2_avoided_kg"] for i in imp), 2),
            "extra_cost_for_odd": round(sum(i["extra_cost_for_odd"] for i in imp), 2),
            "paper_kg": round(sum(i["paper_kg"] for i in imp), 1),
            "sheets": sum(i["sheets"] for i in imp),
            "recycled_share": round(sum(1 for i in imp if i["recycled"]) / n, 2) if n else None,
            "recycled_option_offered": sum(1 for i in imp if i.get("recycled_option_offered")),
            "local_sme_share": round(sum(1 for i in imp if i["local_sme"]) / n, 2) if n else None,
            "sheets_avoidable_proposed": sum((i.get("eco_option") or {}).get("sheets_avoidable", 0) for i in imp),
            "sheets_avoided_accepted": 0,   # l'acceptation de l'option éco n'est pas encore gérée
            "factors_illustrative": True,
        }
