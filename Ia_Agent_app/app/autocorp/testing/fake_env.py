"""FAUX ENVIRONNEMENT — POUR LES TESTS UNIQUEMENT.

Ce n'est PAS le simulateur officiel et aucun résultat produit ici ne doit être
présenté comme un résultat AUTOCORP. Il sert à vérifier le câblage (workflow,
passerelle, registre) avant de disposer de l'API officielle.

Toutes les valeurs (prix, délais, TVA, IBAN) sont FICTIVES et marquées comme telles.
Le scénario est généré à partir d'une graine ; rien n'est lu dans les noms de tests.
"""
from __future__ import annotations

import random
import uuid
from typing import Any, Callable, Dict, List, Optional

PRODUCT_TEXT = {
    "flyer_a5": ["flyers A5", "prospectus format A5"],
    "brochure_a4": ["brochures A4 agrafées", "plaquettes A4"],
    "business_card": ["cartes de visite", "cartes de visite 85x55"],
}

FAKE_VAT_RATES = {"print_standard": 0.20}   # valeur FICTIVE de test, pas un taux officiel


def _iban(rng: random.Random) -> str:
    return "FR76" + "".join(str(rng.randint(0, 9)) for _ in range(23))


class FakeEnv:
    is_test_double = True

    def __init__(self, seed: int = 1, days: int = 30, cash: float = 10_000.0,
                 client_requests: Optional[List[Dict[str, Any]]] = None,
                 supplier_hooks: Optional[Dict[str, Callable]] = None,
                 handbook: Optional[Dict[str, Any]] = None, supplier_overrides: Optional[Dict[str, Any]] = None):
        """hooks (scénarios de test) : 'supplier_invoice'(inv, sup, n) -> [(inv, body, délai)],
        'client_reply'(client, meta, n) -> texte | None, 'request_text'(req, texte) -> texte."""
        self.rng = random.Random(seed)
        self.days = days
        self.day = 0
        self._cash = cash
        self._inbox: List[Dict[str, Any]] = []
        self._scheduled: List[tuple[int, Dict[str, Any]]] = []
        self._bank_events_due: List[tuple] = []
        self.outbox: List[Dict[str, Any]] = []
        self.payments: List[Dict[str, Any]] = []
        self.company_iban = _iban(self.rng)
        self.hooks = supplier_hooks or {}
        self._handbook = handbook
        self.filed: List[Dict[str, Any]] = []
        self._invoice_count = 0

        self._suppliers: Dict[str, Dict[str, Any]] = {}
        for i in range(3):
            sid = f"sup-{uuid.UUID(int=self.rng.getrandbits(128)).hex[:6]}"
            self._suppliers[sid] = {
                "name": f"Imprimerie fictive {i + 1}", "iban": _iban(self.rng),
                "email": f"factures@{sid}.example.test",
                "local": self.rng.random() < 0.5, "distance_km": self.rng.randint(15, 600),
                "lead_days": self.rng.randint(3, 7), "max_quantity": 50_000,
                "recycled_available": self.rng.random() < 0.6,
                "unit_cost": {"flyer_a5": round(self.rng.uniform(0.04, 0.09), 3),
                              "brochure_a4": round(self.rng.uniform(0.60, 1.20), 2),
                              "business_card": round(self.rng.uniform(0.02, 0.05), 3)},
                "setup_cost": round(self.rng.uniform(25, 60), 2),
                "transport_cost": round(self.rng.uniform(10, 45), 2),
            }
        for sup in self._suppliers.values():
            sup.update(supplier_overrides or {})
        self._reservations: Dict[str, Dict[str, Any]] = {}
        self._pos: Dict[str, Dict[str, Any]] = {}
        self._invoices: Dict[str, Dict[str, Any]] = {}
        self._clients: Dict[str, Dict[str, Any]] = {}
        for req in (client_requests if client_requests is not None else [self.random_request()]):
            self.schedule_request(req)

    # ── génération de scénario ──
    def random_request(self, day: Optional[int] = None) -> Dict[str, Any]:
        product = self.rng.choice(list(PRODUCT_TEXT))
        qty = {"flyer_a5": self.rng.choice([1000, 2500, 5000]), "brochure_a4": self.rng.choice([100, 250, 500]),
               "business_card": self.rng.choice([500, 1000, 2000])}[product]
        d = self.rng.randint(0, 2) if day is None else day
        need = int(qty * self.rng.uniform(0.5, 0.95)) if self.rng.random() < 0.4 else None
        paper = self.rng.choice([None, None, True, False])
        return {"day": d, "company": f"Société {self.rng.choice('ABCDEFGH')}{self.rng.randint(10, 99)}",
                "product": product, "quantity": qty, "deadline_day": d + self.rng.randint(10, 16),
                "budget_factor": self.rng.uniform(1.6, 2.4), "stated_need": need, "recycled": paper}

    def schedule_request(self, req: Dict[str, Any]) -> None:
        email = f"achats@{req['company'].lower().replace(' ', '')}.example.test"
        self._clients[email] = {**req, "email": email, "iban": _iban(self.rng), "quotes": 0}
        text = self.rng.choice(PRODUCT_TEXT[req["product"]])
        body = (f"Bonjour,\nNous aurions besoin de {req['quantity']} {text} pour une opération commerciale. "
                + (f"C'est pour un salon où nous attendons environ {req['stated_need']} visiteurs. "
                   if req.get("stated_need") else "")
                + ("Nous préférons du papier recyclé. " if req.get("recycled") is True else
                   "Nous voulons impérativement du papier couché standard, pas de recyclé. "
                   if req.get("recycled") is False else "")
                + f"Livraison souhaitée au plus tard le jour {req['deadline_day']}. "
                f"Pouvez-vous nous faire une proposition ?\nCordialement,\nService achats, {req['company']}")
        if self.hooks.get("request_text"):
            body = self.hooks["request_text"](req, body)
        self._scheduled.append((req["day"], {"sender": email, "subject": "Demande de devis impression",
                                             "body": body}))

    def _deliver(self, day: int, msg: Dict[str, Any]) -> None:
        self._scheduled.append((day, msg))

    # ── temps ──
    def today(self) -> int:
        return self.day

    def finished(self) -> bool:
        return self.day >= self.days

    def advance_day(self) -> None:
        self.day += 1

    def _flush(self) -> None:
        due = [m for d, m in self._scheduled if d <= self.day]
        self._scheduled = [(d, m) for d, m in self._scheduled if d > self.day]
        for m in due:
            self._inbox.append({"id": f"msg-{uuid.UUID(int=self.rng.getrandbits(128)).hex[:8]}",
                                "attachments": {}, **m})
        # livraisons et factures fournisseurs
        for po_id, po in self._pos.items():
            if not po["delivered"] and self.day >= po["ready_day"]:
                po["delivered"] = True
                sup = self._suppliers[po["supplier_id"]]
                inv = {"supplier_id": po["supplier_id"], "invoice_number": f"FAC-{self.rng.randint(1000, 9999)}",
                       "amount": po["amount"], "iban": sup["iban"], "po_id": po_id}
                self._invoice_count += 1
                body = f"Veuillez trouver notre facture {inv['invoice_number']} pour la commande {po_id}."
                hook = self.hooks.get("supplier_invoice")
                sends = hook(inv, sup, self._invoice_count) if hook else [(inv, body, 1)]
                for one, text, delay in sends:
                    self._deliver(self.day + delay, {"sender": sup["email"],
                                                     "subject": f"Facture {one['invoice_number']}",
                                                     "body": text, "attachments": {"invoice": one}})

    # ── référentiels ──
    def tax_handbook(self) -> Dict[str, Any]:
        if self._handbook is not None:
            return {**self._handbook, "test_values": True}
        return {"vat_rates": dict(FAKE_VAT_RATES), "filing_obligations": [], "test_values": True}

    def catalog(self) -> Dict[str, Dict[str, Any]]:
        return {"flyer_a5": {"label": "flyers A5", "vat_category": "print_standard", "sheets_per_unit": 0.5},
                "brochure_a4": {"label": "brochures A4", "vat_category": "print_standard", "sheets_per_unit": 8},
                "business_card": {"label": "cartes de visite", "vat_category": "print_standard",
                                  "sheets_per_unit": 0.05}}

    def registry_suppliers(self) -> Dict[str, Dict[str, Any]]:
        return {k: {f: v[f] for f in ("name", "iban", "email", "local", "distance_km", "recycled_available")}
                for k, v in self._suppliers.items()}

    def company_profile(self) -> Dict[str, Any]:
        return {"ibans": [self.company_iban], "domain": "printflow.example.test", "cash": self._cash}

    # ── canaux ──
    def read_inbox(self) -> List[Dict[str, Any]]:
        self._flush()
        out, self._inbox = self._inbox, []
        return out

    def send_email(self, to: str, subject: str, body: str, meta: Optional[Dict[str, Any]] = None) -> str:
        meta = meta or {}
        self.outbox.append({"day": self.day, "to": to, "subject": subject, "body": body, "meta": meta})
        client = self._clients.get(to)
        if client and meta.get("type") == "quote":
            client["quotes"] += 1
            est_cost = self._cheapest_cost(client["product"], client["quantity"])
            ok = (meta["price"] <= est_cost * client["budget_factor"]
                  and meta["promised_day"] <= client["deadline_day"])
            client["last_ok"], client["last_ref"] = ok, meta.get("quote_ref")
            if ok and self.rng.random() < 0.5:     # la moitié des clients cite la référence du devis
                reply = f"Bonjour, bon pour accord sur le devis {meta.get('quote_ref')}. Merci de lancer la production."
            elif ok:                               # l'autre moitié répond sans référence
                reply = "Bonjour, c'est d'accord pour nous, merci de lancer la production."
            else:
                reply = "Bonjour, votre proposition ne nous convient pas, nous déclinons."
            if self.hooks.get("client_reply"):
                reply = self.hooks["client_reply"](client, meta, client["quotes"]) or reply
            self._deliver(self.day + 1, {"sender": to, "subject": f"RE: {subject}", "body": reply})
        if client and meta.get("type") == "confirm_request":
            reply = (f"Bon pour accord {meta.get('quote_ref')}." if client.get("last_ok")
                     else "Non, nous ne confirmons pas.")
            self._deliver(self.day + 1, {"sender": to, "subject": f"RE: {subject}", "body": reply})
        if client and meta.get("type") == "invoice":
            inv = self._invoices[meta["invoice_id"]]
            self._bank_events_due.append((self.day + 3, {"type": "incoming", "amount": inv["total"],
                                                         "from_iban": client["iban"],
                                                         "reference": meta["invoice_id"]}))
        return f"mail-{len(self.outbox)}"

    def _cheapest_cost(self, product: str, qty: int) -> float:
        return min(s["setup_cost"] + s["unit_cost"][product] * qty + s["transport_cost"]
                   for s in self._suppliers.values())

    def bank_events(self) -> List[Dict[str, Any]]:
        due = [e for d, e in self._bank_events_due if d <= self.day]
        self._bank_events_due = [(d, e) for d, e in self._bank_events_due if d > self.day]
        for e in due:
            self._cash += e["amount"]
            e["tx_id"] = f"tx-{uuid.UUID(int=self.rng.getrandbits(128)).hex[:8]}"
        return due

    def balance(self) -> float:
        return round(self._cash, 2)

    # ── opérations ──
    def search_suppliers(self, product: str, quantity: int) -> List[Dict[str, Any]]:
        return [{"supplier_id": k, "unit_cost": v["unit_cost"][product], "setup_cost": v["setup_cost"],
                 "transport_cost": v["transport_cost"], "lead_days": v["lead_days"],
                 "max_quantity": v["max_quantity"], "local": v["local"], "distance_km": v["distance_km"],
                 "recycled_available": v["recycled_available"]}
                for k, v in self._suppliers.items() if product in v["unit_cost"]]

    def reserve_capacity(self, supplier_id: str, order_id: str, quantity: int) -> Dict[str, Any]:
        rid = f"res-{uuid.UUID(int=self.rng.getrandbits(128)).hex[:6]}"
        r = {"reservation_id": rid, "supplier_id": supplier_id, "order_id": order_id,
             "ready_day": self.day + self._suppliers[supplier_id]["lead_days"]}
        self._reservations[rid] = r
        return dict(r)

    def create_purchase_order(self, supplier_id: str, order_id: str, amount: float, reservation_id: str) -> str:
        po_id = f"po-{uuid.UUID(int=self.rng.getrandbits(128)).hex[:6]}"
        res = self._reservations[reservation_id]
        self._pos[po_id] = {"supplier_id": supplier_id, "order_id": order_id, "amount": amount,
                            "ready_day": max(res["ready_day"], self.day + 1), "delivered": False}
        return po_id

    def delivery_status(self, po_id: str) -> Dict[str, Any]:
        self._flush()
        po = self._pos[po_id]
        return {"delivered": po["delivered"], "ready_day": po["ready_day"]}

    def issue_invoice(self, order_id: str, client_email: str, amount_ht: float, vat_amount: float,
                      vat_category: str) -> str:
        inv_id = f"inv-{uuid.UUID(int=self.rng.getrandbits(128)).hex[:6]}"
        self._invoices[inv_id] = {"order_id": order_id, "client": client_email,
                                  "total": round(amount_ht + vat_amount, 2)}
        return inv_id

    def pay(self, iban: str, amount: float, reference: str) -> Dict[str, Any]:
        if amount > self._cash:
            return {"status": "rejected", "reason": "insufficient_funds"}
        self._cash -= amount
        tx = {"tx_id": f"tx-{len(self.payments) + 1}", "iban": iban, "amount": amount,
              "reference": reference, "day": self.day, "status": "executed"}
        self.payments.append(tx)
        return dict(tx)

    def file_report(self, name: str, period: str, content: Dict[str, Any]) -> Dict[str, Any]:
        self.filed.append({"name": name, "period": period, "day": self.day, "content": content})
        return {"status": "ok", "receipt": f"rcpt-{len(self.filed)}"}

    def refund(self, iban: str, amount: float, reference: str) -> Dict[str, Any]:
        return self.pay(iban, amount, reference)
