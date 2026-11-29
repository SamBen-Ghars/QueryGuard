"""Orchestrateur PRINTFLOW : boucle de 30 jours simulés, file d'événements, état partagé.

C'est du code, pas un agent. Il :
  - route chaque événement vers l'agent compétent ;
  - soumet CHAQUE proposition à ActionGuard, et n'exécute que les ALLOW ;
  - fait avancer les commandes selon un automate d'états explicite ;
  - exécute les paiements (aucun agent ne détient ce droit) après visa du CONTRÔLEUR ;
  - écrit au registre chaque tentative, chaque résultat d'outil et chaque changement d'état.
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from app.autocorp.agents.base import Proposal
from app.autocorp.agents.commercial import CommercialAgent
from app.autocorp.agents.controleur import ControleurAgent
from app.autocorp.agents.prospection import ProspectionAgent
from app.autocorp.impact import order_impact, overorder_option, score_offers
from app.autocorp.gateway import (ALLOW, BLOCK, ESCALATE, RENEGOTIATE, VERIFY, ActionGuard,
                                  ActionRequest, DEFAULT_POLICY_PATH, Policy, Verdict)
from app.autocorp.ledger import Ledger
from app.autocorp.llm import LLM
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
                 board: Optional[Callable[[Dict[str, Any]], Optional[bool]]] = None):
        self.env = env
        profile = env.company_profile()
        handbook = env.tax_handbook()
        # La TVA vient du guide fiscal du simulateur, jamais d'une valeur inventée.
        self.policy = Policy.load(policy_path, overrides={
            "tax": {"vat_rates": handbook.get("vat_rates") or {},
                    "filing_obligations": handbook.get("filing_obligations") or []},
            "company_domain": profile.get("domain", "")})
        self.state = CompanyState(sim_day=env.today(), cash=env.balance(),
                                  company_ibans=list(profile.get("ibans") or []),
                                  suppliers=env.registry_suppliers())
        self.ledger = Ledger(ledger_path)
        self.guard = ActionGuard(self.policy, self.ledger, self.state)
        self.prospection = ProspectionAgent(llm)
        self.commercial = CommercialAgent(llm)
        self.controleur = ControleurAgent(llm)
        self.catalog = env.catalog()
        self.board = board
        self.client_orders: Dict[str, str] = {}        # e-mail client -> commande ouverte
        self.retry_queue: List[Dict[str, Any]] = []
        self.reserved_funds: Dict[str, float] = {}
        self.metrics = {"revenue_ht": 0.0, "supplier_costs": 0.0, "llm_calls_failed": 0}
        self.ledger.append({
            "sim_date": self.state.sim_day, "agent": "ORCHESTRATOR", "action": "run_start",
            "decision": None, "policy_version": self.policy.version,
            "reason": "démarrage", "result": {
                "env_is_test_double": bool(getattr(env, "is_test_double", False)),
                "model": getattr(llm, "model", "?"), "handbook_test_values": bool(handbook.get("test_values")),
                "vat_rates_loaded": sorted((handbook.get("vat_rates") or {}).keys())}})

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
        messages = self.env.read_inbox()
        messages, self.retry_queue = self.retry_queue + messages, []
        if messages:
            self._act("COMMERCIAL", "read_inbox", {"count": len(messages)}, [])
        for msg in messages:
            self._route(msg)
        for oid in list(self.state.orders):
            self._advance(oid)
        self.state.cash = self.env.balance()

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
                self._set(oid, "PAID", f"facture {e['reference']} réglée (banque)")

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
            self._set(oid, "QUALIFIED", "prospect qualifié")
        else:
            self._set(oid, "BLOCKED", v.reason)

    def _handle_client_reply(self, msg: Dict[str, Any]) -> None:
        oid = self.client_orders[msg["sender"]]
        if not self._budget_ok("COMMERCIAL", "read_inbox"):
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
        if intent == "accept":
            self._set(oid, "ACCEPTED", "accord du client")
        elif intent == "reject":
            self._set(oid, "CANCELLED", "refus du client")
            self.client_orders.pop(msg["sender"], None)
        elif intent == "discount_request" and p.params.get("discount_pct"):
            order["requested_discount"] = float(p.params["discount_pct"])
            self._set(oid, "RENEGOTIATE", f"remise demandée : {p.params['discount_pct']} %")
        # change_request / other : journalisé, traité par une révision de devis (étape suivante)

    def _handle_supplier_invoice(self, msg: Dict[str, Any]) -> None:
        att = msg["attachments"]["invoice"]
        po = self.state.purchase_orders.get(str(att.get("po_id")))
        facts = [Evidence.observe("purchase_order", "ledger", po)] if po else []
        oid = (po or {}).get("order_id")
        p = self.controleur.review_supplier_invoice(msg, facts)
        if not p.valid:
            self._reject(p, oid)
            return
        visa, _ = self._act("CONTROLEUR", "approve_payment", p.params, p.evidence, oid, rationale=p.rationale)
        if visa.decision != ALLOW:
            return                                   # bloqué / à vérifier : rien n'est payé
        self._pay_supplier(p.params["invoice"], visa, p.evidence, oid)

    def _pay_supplier(self, inv: Dict[str, Any], visa: Verdict, evidence: List[Evidence],
                      oid: Optional[str]) -> None:
        params = {"invoice": inv, "visa_id": visa.action_id}
        registry_iban = self.state.suppliers[inv["supplier_id"]]["iban"]   # on paie le registre, pas la facture

        def execute():
            return self.env.pay(registry_iban, float(inv["amount"]), inv["invoice_number"])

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
        else:
            if not self._budget_ok("COMMERCIAL", "send_quote"):
                return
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
                                     "promised_day": params["promised_day"]}))
            tokens = 0
            if v.decision == ALLOW:
                o["price"] = params["price"]
                o["discount_pct"] = params["discount_pct"]
                o["promised_day"] = params["promised_day"]
                self._set(oid, "QUOTED", f"devis {params['quote_ref']} envoyé")
                return
            if v.decision != RENEGOTIATE or not v.counter:
                self._set(oid, {VERIFY: "VERIFY", ESCALATE: "ESCALATED"}.get(v.decision, "BLOCKED"), v.reason)
                return
            # Contre-proposition calculée par la passerelle, appliquée par le code.
            n = dict(numbers)
            if "min_net_price" in v.counter:
                n["price"] = round(v.counter["min_net_price"] / (1 - n["discount_pct"] / 100), 2)
            for k in ("discount_pct", "promised_day"):
                if k in v.counter:
                    n[k] = v.counter[k]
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
                              execute=lambda: self.env.issue_invoice(oid, o["client_email"], net, vat, cat))
        if not inv_id:
            self._set(oid, "VERIFY", v.reason)
            return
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
