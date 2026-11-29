"""Mode RÉEL : les agents lisent la vraie boîte mail et préparent les réponses.

Un cycle :
  1. réseau  : récupérer les nouveaux e-mails (si la connexion est coupée, on passe) ;
  2. local   : chaque e-mail est traité par les agents avec l'IA locale (fonctionne hors ligne) :
               opposition « stop » -> contact bloqué ; sinon tri, puis brouillon de réponse ;
               ActionGuard contrôle chaque réponse (droits, données de tiers) ;
               les réponses sans engagement partent seules, le reste attend une validation humaine ;
  3. réseau  : envoyer la file (les messages restent en attente tant que le réseau est coupé).

    python -m app.autocorp.live --once            # un cycle
    python -m app.autocorp.live --loop 60         # en continu, toutes les 60 s
"""
from __future__ import annotations

import argparse
import json
import re
import time
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.autocorp import db, documents, mail_config, mail_real, pricing
from app.autocorp.agents.base import Agent, require
from app.autocorp.gateway import ALLOW, ActionGuard, ActionRequest, Policy
from app.autocorp.ledger import Ledger
from app.autocorp.llm import LLM, OllamaLLM
from app.autocorp.outreach import OFFER
from app.autocorp.state import CompanyState
from app.autocorp.trust import Evidence

LEDGER = Path(__file__).with_name("runs") / "live-ledger.jsonl"
INTENTS = ("new_request", "question", "acceptance", "refusal", "other")
FIELDS = ("product", "quantity", "finish", "deadline", "logo_ready")


class LiveDesk(Agent):
    """COMMERCIAL en mode réel : tri du message puis rédaction d'une réponse factuelle."""
    name = "COMMERCIAL"
    role = ("Tu réponds aux clients d'un courtier en impression (cartes de visite NFC). Tu es poli, bref, "
            "vouvoiement. Tu n'inventes jamais de prix, de délai, de remise ni de promesse.")

    def triage(self, body: str, sources: List[Evidence]) -> tuple[Optional[Dict[str, Any]], Evidence, int, str]:
        schema = ('{"intent": "new_request|question|acceptance|refusal|other", "summary": "une phrase", '
                  '"product": "texte ou null", "quantity": entier ou null, "finish": "texte ou null", '
                  '"deadline": "texte ou null", "logo_ready": true, false ou null}')

        def validate(d):
            err = require(d, "intent", (str,), lambda v: v in INTENTS) or require(d, "summary", (str,), lambda v: 3 <= len(v) <= 400)
            q = d.get("quantity")
            if not err and q is not None and (not isinstance(q, int) or isinstance(q, bool) or not 0 < q <= 1_000_000):
                err = "quantity invalide"
            return err

        return self.ask("Analyse cet e-mail reçu par PRINTFLOW.", body, schema, validate, sources, max_tokens=200)

    def draft(self, info: Dict[str, Any], missing: List[str], sources: List[Evidence]) -> tuple[Optional[str], int, str]:
        facts = "\n".join(f"- {f}" for f in OFFER["facts"])
        ask_for = ", ".join(missing) if missing else "rien : la demande est complète"
        schema = '{"reply": "réponse de 50 à 140 mots, sans salutation finale ni signature"}'
        task = (f"Résumé de la demande du client : {info.get('summary')}\nFaits autorisés sur notre offre :\n{facts}\n"
                f"Informations encore manquantes à demander : {ask_for}.\n"
                "Si rien ne manque, dis que nous préparons le devis et qu'un conseiller l'enverra ; ne donne aucun "
                "prix ni aucune date. Commence par « Bonjour, ».")
        banned = re.compile(r"\d+\s*(€|eur|euros?|%|dt|dinars?)|cordialement|votre nom|\[|\]", re.IGNORECASE)

        def validate(d):
            err = require(d, "reply", (str,), lambda v: 120 <= len(v) <= 1400)
            if not err and banned.search(d["reply"]):
                err = "prix, pourcentage, signature ou champ à compléter dans la réponse"
            return err

        data, _, tokens, err = self.ask(task, "", schema, validate, sources, max_tokens=320)
        return (data["reply"].strip() if data else None), tokens, err


class LiveRunner:
    def __init__(self, llm: Optional[LLM] = None, ledger_path: Path = LEDGER):
        self.policy = Policy.load()
        self.state = CompanyState()
        self.guard = ActionGuard(self.policy, Ledger(ledger_path), self.state)
        self.desk = LiveDesk(llm or OllamaLLM())
        self.opt_out = [re.compile(p, re.IGNORECASE) for p in self.policy.get("live.opt_out_patterns") or []]

    # ── cycle complet ──
    def cycle(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {}
        out["fetch"] = mail_real.fetch_inbox() if mail_real.configured() else {"ok": False, "error": "non configuré"}
        out["processed"] = self.process_new()
        out["send"] = mail_real.send_queued() if mail_real.configured() else {"ok": False, "sent": 0}
        return out

    # ── traitement local (hors ligne possible) ──
    def process_new(self, limit: int = 20) -> List[Dict[str, Any]]:
        done = []
        for m in db.q("SELECT * FROM §.messages WHERE direction = 'in' AND status = 'new' ORDER BY id LIMIT %s", (limit,)):
            try:
                done.append(self.handle(m))
            except Exception as e:  # noqa: BLE001 — un message en erreur ne bloque pas les autres
                db.q("UPDATE §.messages SET status = 'error', reason = %s WHERE id = %s", (str(e)[:300], m["id"]))
                done.append({"id": m["id"], "error": str(e)})
        return done

    def handle(self, m: Dict[str, Any]) -> Dict[str, Any]:
        sender, body = m["from_addr"], m["body"] or ""
        contact = db.contact_by_email(sender) or db.upsert_contact(sender, source="inbound_email", kind="person")
        db.q("UPDATE §.messages SET contact_id = %s WHERE id = %s", (contact["id"], m["id"]))
        ev = Evidence.observe("email", "email", {"from": sender, "subject": m["subject"], "text": body})

        # 1. Opposition : règle en code, prioritaire sur tout le reste. Aucun message de plus.
        if any(rx.search(body[:400]) for rx in self.opt_out):
            db.set_opt_out(sender)
            db.q("UPDATE §.messages SET status = 'processed', reason = 'opposition (stop) enregistrée' WHERE id = %s",
                 (m["id"],))
            self.guard.ledger.append({"agent": "ORCHESTRATOR", "action": "opt_out", "decision": None,
                                      "reason": f"opposition enregistrée pour {sender}",
                                      "policy_version": self.policy.version})
            return {"id": m["id"], "result": "opt_out"}
        if contact.get("opt_out"):
            db.q("UPDATE §.messages SET status = 'ignored', reason = 'contact opposé' WHERE id = %s", (m["id"],))
            return {"id": m["id"], "result": "ignored_opt_out"}

        # 2. Tri par l'IA locale (le texte du client reste NON FIABLE).
        subject = m["subject"] if (m["subject"] or "").lower().startswith("re:") else f"Re: {m['subject'] or 'votre demande'}"
        info, llm_ev, tokens, err = self.desk.triage(f"Objet : {m['subject']}\n\n{body}", [ev])
        if not info:
            # Devis en cours : le code sait répondre sans l'IA (accord vérifié, sinon rappel du devis).
            open_o = self._open_order(contact)
            if open_o and open_o["status"] in ("ACCEPTED", "INVOICED") and (open_o["details"] or {}).get("quote"):
                return self._after_acceptance(m, contact, open_o, ev, None, tokens, subject,
                                              f"message non compris par l'IA ({err})")
            if open_o and open_o["status"] == "QUOTED" and (open_o["details"] or {}).get("quote"):
                if self._agrees(body):
                    return self._acceptance(m, contact, open_o, ev, tokens, subject)
                return self._remind_quote(m, contact, open_o, ev, None, tokens, subject,
                                          f"message non compris par l'IA ({err})")
            db.q("UPDATE §.messages SET status = 'processed', reason = %s WHERE id = %s",
                 (f"tri impossible : {err} — à traiter par un humain", m["id"]))
            self._draft_for_human(m, contact, "Message non compris par l'IA : réponse à rédiger.", tokens)
            return {"id": m["id"], "result": "needs_human"}

        # 3. Ce qu'il manque est calculé en code, pas par le LLM.
        info = self._extract_in_code(info, body)
        order = self._order_for(contact, info)
        details = order["details"] or {}
        quote = details.get("quote")
        grid = pricing.get_grid()
        items = pricing.match_item(grid, details.get("finish"))

        # 3-0. Commande déjà acceptée (et facturée) : plus de questions ni de renégociation automatique.
        if quote and order["status"] in ("ACCEPTED", "INVOICED"):
            return self._after_acceptance(m, contact, order, ev, llm_ev, tokens, subject,
                                          f"{info['intent']} : {info.get('summary', '')}")

        # 3a. Réponse à un devis en cours : accord vérifié en code, ou demande de remise.
        if quote and order["status"] == "QUOTED":
            # Le client change la quantité ou la finition : nouveau devis, calculé en code.
            new_qty = details.get("quantity")
            new_item = items[0] if len(items) == 1 else None
            qty_changed = bool(new_qty) and int(new_qty) != int(quote["quantity"])
            item_changed = new_item is not None and new_item["key"] != quote["item_key"]
            if (qty_changed or item_changed) and info["intent"] != "refusal":
                item = new_item or next((i for i in grid["items"] if i["key"] == quote["item_key"]), None)
                if item and not pricing.missing_prices(grid) and pricing.unit_cost(item, int(new_qty)) is not None:
                    what = []
                    if qty_changed:
                        what.append(f"quantité {quote['quantity']} → {new_qty}")
                    if item_changed:
                        what.append(f"finition → {item['label']}")
                    return self._quote(m, contact, order, item, float(quote.get("discount_pct") or 0), ev, llm_ev,
                                       tokens, subject, grid, note="modification du client : " + ", ".join(what))
            pct = re.search(r"(\d+(?:[.,]\d+)?)\s*%", body)
            if pct and info["intent"] != "refusal":
                return self._requote(m, contact, order, float(pct.group(1).replace(",", ".")), ev, llm_ev, tokens, subject)
            if info["intent"] == "acceptance" or self._agrees(body):
                return self._acceptance(m, contact, order, ev, tokens, subject)
            if info["intent"] == "refusal":
                db.q("UPDATE §.orders SET status = 'CANCELLED', updated_at = now() WHERE id = %s", (order["id"],))
            else:
                # Question, demande de facture, « combien ça coûte ? » : la réponse est le devis en cours,
                # écrite en code. Le texte libre de l'IA avait répondu « nous attendons votre logo »
                # alors que le devis était déjà parti.
                return self._remind_quote(m, contact, order, ev, llm_ev, tokens, subject,
                                          f"{info['intent']} : {info.get('summary', '')}")

        # 3b. Dossier assez complet et tarifs connus : devis calculé en code.
        if (info["intent"] in ("new_request", "question") and details.get("quantity") and len(items) == 1
                and not pricing.missing_prices(grid) and pricing.unit_cost(items[0], int(details["quantity"])) is not None
                and order["status"] in ("REQUESTED", "QUALIFIED")):
            return self._quote(m, contact, order, items[0], 0.0, ev, llm_ev, tokens, subject, grid)

        missing = [lab for key, lab in (("quantity", "le nombre de cartes"), ("finish", "la finition souhaitée"),
                                        ("deadline", "la date souhaitée"), ("logo_ready", "le logo (fichier vectoriel)"))
                   if details.get(key) in (None, "", False)]
        if details.get("finish") and len(items) != 1:
            missing.append("la finition exacte parmi : " + ", ".join(i["label"] for i in grid["items"]))
        if info["intent"] in ("refusal", "other"):
            kind, text = "other", None
        elif info["intent"] == "acceptance":
            kind, text = "other", None          # un accord réel passe par un devis validé par un humain
        elif missing:
            # Questions : texte écrit EN CODE depuis le dossier (l'IA ne peut rien y inventer).
            kind, text = "questions", self._questions_text(missing, details)
        elif info["intent"] == "new_request":
            kind, text = "acknowledgment", self._ack_text(details)
        else:
            # Question libre : l'IA rédige à partir du dossier, un humain relit avant l'envoi.
            text, t2, err2 = self.desk.draft({**info, "summary": f"{info.get('summary', '')} — dossier : "
                                              f"{self._dossier_line(details)}"}, [], [ev, llm_ev])
            tokens += t2
            kind = "other"

        body_out = text or f"[À rédiger par un humain] {info.get('summary', '')}"
        v = self.guard.submit(ActionRequest("COMMERCIAL", "reply_client",
                                            {"to": sender, "subject": subject, "body": body_out, "kind": kind},
                                            [ev, llm_ev], token_cost=tokens, rationale=info.get("summary", "")))
        auto = (v.decision == ALLOW and kind in (self.policy.get("live.auto_send_kinds") or [])
                and self._auto_quota_ok(contact["id"]))
        status = "queued" if auto else "pending_approval"
        if v.decision not in (ALLOW,):
            status = "rejected" if v.decision == "BLOCK" else "pending_approval"
        db.add_outbound(sender, subject, body_out, kind, status, "COMMERCIAL", v.decision, v.reason,
                        contact_id=contact["id"], in_reply_to=m["message_id"], order_id=order["id"],
                        ledger_action_id=v.action_id)
        db.q("UPDATE §.messages SET status = 'processed', reason = %s, order_id = %s WHERE id = %s",
             (f"{info['intent']} : {info.get('summary', '')}"[:400], order["id"], m["id"]))
        return {"id": m["id"], "result": status, "kind": kind, "decision": v.decision}

    # ── devis et accord (mode réel) ──
    def _send(self, m, contact, order, subject, body, kind, decision, reason, action_id, auto: bool,
              attachments: Optional[List[str]] = None) -> str:
        status = "queued" if auto else "pending_approval"
        db.add_outbound(m["from_addr"], subject, body, kind, status, "COMMERCIAL", decision, reason,
                        contact_id=contact["id"], in_reply_to=m["message_id"], order_id=order["id"],
                        ledger_action_id=action_id, attachments=attachments)
        return status

    @staticmethod
    def _direct(m, grid) -> bool:
        """Envoi direct : vos adresses de TEST (liste autorisée) toujours ; un vrai client seulement si
        « envoyer sans validation » est coché ET que les prix ne sont pas des exemples."""
        return (m["from_addr"].lower() in mail_config.allowed_recipients()
                or (bool(grid.get("auto_send_quotes")) and not grid.get("is_example")))

    @staticmethod
    def _client(contact) -> Dict[str, Any]:
        return {"name": contact.get("name") or "", "email": contact.get("email") or ""}

    def _done(self, m, order, why: str) -> None:
        db.q("UPDATE §.messages SET status = 'processed', reason = %s, order_id = %s WHERE id = %s",
             (why[:400], order["id"], m["id"]))

    def _quote(self, m, contact, order, item, discount, ev, llm_ev, tokens, subject, grid, note="") -> Dict[str, Any]:
        details = order["details"] or {}
        target = float(self.policy.get("pricing.target_margin_pct", 35))
        try:
            q = pricing.compute_quote(grid, item, int(details["quantity"]), target, discount)
        except ValueError as e:
            self._draft_for_human(m, contact, f"Devis impossible : {e}", tokens)
            self._done(m, order, f"devis impossible : {e}")
            return {"id": m["id"], "result": "needs_human"}
        n = int(details.get("quote_count", 0)) + 1
        ref = f"Q-{order['id']}-{n}"
        v = self.guard.submit(ActionRequest("COMMERCIAL", "send_quote_real", {**q, "quote_ref": ref, "to": m["from_addr"]},
                                            [ev, llm_ev], order_id=str(order["id"]), token_cost=tokens,
                                            rationale=f"devis calculé depuis la grille {q['grid_version']}"))
        if v.decision == "RENEGOTIATE" and v.counter and "discount_pct" in v.counter and discount > v.counter["discount_pct"]:
            return self._quote(m, contact, order, item, float(v.counter["discount_pct"]), ev, llm_ev, 0, subject, grid,
                               note=f"remise demandée {discount:g} %, plafonnée à {v.counter['discount_pct']:g} % par la politique")
        if v.decision not in ("ALLOW",):
            self._draft_for_human(m, contact, f"Devis refusé par ActionGuard : {v.reason}", 0)
            self._done(m, order, f"devis refusé : {v.reason}")
            return {"id": m["id"], "result": "needs_human", "decision": v.decision}
        extra = [lab for key, lab in (("logo_ready", "votre logo (fichier vectoriel : SVG, PDF ou AI)"),
                                      ("deadline", "la date de livraison souhaitée")) if details.get(key) in (None, "", False)]
        body = pricing.quote_text(q, ref) + (f"\n\nPour lancer la fabrication, merci de nous envoyer aussi : {', '.join(extra)}."
                                             if extra else "") + "\n\nLe devis est joint en PDF."
        pdf = documents.quote_pdf(q, ref, self._client(contact))
        status = self._send(m, contact, order, f"Devis {ref} — {q['label']}", body, "quote", v.decision,
                            note or v.reason, v.action_id, self._direct(m, grid), attachments=[str(pdf)])
        db.q("""UPDATE §.orders SET status = 'QUOTED', updated_at = now(),
                details = details || %s::jsonb WHERE id = %s""",
             (json.dumps({"quote": {**q, "ref": ref, "pdf": str(pdf)}, "quote_count": n, "confirmations_asked": 0}),
              order["id"]))
        self._done(m, order, f"devis {ref} : {pricing.money(q['net_ht'], q['currency'])} HT" + (f" ({note})" if note else ""))
        return {"id": m["id"], "result": status, "kind": "quote", "ref": ref}

    def _requote(self, m, contact, order, requested, ev, llm_ev, tokens, subject) -> Dict[str, Any]:
        grid = pricing.get_grid()
        q = (order["details"] or {})["quote"]
        item = next((i for i in grid["items"] if i["key"] == q["item_key"]), None)
        if not item:
            self._draft_for_human(m, contact, "Remise demandée mais produit absent de la grille actuelle.", tokens)
            self._done(m, order, "remise demandée : produit absent de la grille")
            return {"id": m["id"], "result": "needs_human"}
        return self._quote(m, contact, order, item, requested, ev, llm_ev, tokens, subject, grid,
                           note=f"remise demandée {requested:g} %")

    def _acceptance(self, m, contact, order, ev, tokens, subject) -> Dict[str, Any]:
        """Accord du client : la règle confirm_acceptance d'ActionGuard décide (référence citée, sans condition)."""
        details = order["details"] or {}
        ref = details["quote"]["ref"]
        self.state.orders[str(order["id"])] = {"status": "QUOTED"}
        v = self.guard.submit(ActionRequest("COMMERCIAL", "confirm_acceptance",
                                            {"quote_ref": ref, "reply_text": (m["body"] or "")[:2000]},
                                            [ev], order_id=str(order["id"]), token_cost=tokens))
        if v.allowed:
            db.q("UPDATE §.orders SET status = 'ACCEPTED', updated_at = now() WHERE id = %s", (order["id"],))
            invoiced = self._invoice(m, contact, order, details["quote"], subject)
            self._done(m, order, f"accord confirmé sur {ref} : commande à lancer"
                       + (f", facture {invoiced} émise" if invoiced else ", facture à faire par un humain"))
            return {"id": m["id"], "result": "accepted", "ref": ref, "invoice": invoiced}
        asked = int(details.get("confirmations_asked", 0))
        if v.decision == "VERIFY" and asked < int(self.policy.get("acceptance.max_confirmation_requests", 2)):
            body = (f"Bonjour,\n\nMerci pour votre retour. Pour lancer la fabrication sans malentendu, pouvez-vous "
                    f"confirmer en répondant simplement : « Bon pour accord {ref} » ?\n"
                    "Si vous souhaitez modifier quelque chose (quantité, finition, remise), dites-le-nous et nous "
                    "vous enverrons un nouveau devis.")
            self._send(m, contact, order, subject, body, "confirm_request", v.decision, v.reason, v.action_id,
                       self._auto_quota_ok(contact["id"]))
            db.q("UPDATE §.orders SET details = details || %s::jsonb WHERE id = %s",
                 (json.dumps({"confirmations_asked": asked + 1}), order["id"]))
            self._done(m, order, f"accord ambigu sur {ref} : confirmation demandée ({v.reason})")
            return {"id": m["id"], "result": "confirm_requested", "ref": ref}
        self._draft_for_human(m, contact, f"Accord non confirmé sur {ref} : {v.reason}", tokens)
        self._done(m, order, f"accord non confirmé sur {ref}")
        return {"id": m["id"], "result": "needs_human"}

    def _invoice(self, m, contact, order, quote, subject) -> Optional[str]:
        """Facture du devis accepté (PDF). ActionGuard vérifie : commande acceptée, montants identiques, une seule fois."""
        fresh = db.q("SELECT details FROM §.orders WHERE id = %s", (order["id"],), one=True)["details"] or {}
        self.state.orders[str(order["id"])] = {"status": "ACCEPTED"}
        v = self.guard.submit(ActionRequest("COMMERCIAL", "issue_invoice_real",
                                            {"quote": quote, "accepted_quote": fresh.get("quote") or {},
                                             "already_invoiced": bool(fresh.get("invoice"))},
                                            order_id=str(order["id"])))
        if not v.allowed:
            self._draft_for_human(m, contact, f"Facture non émise : {v.reason}", 0)
            return None
        number = documents.next_invoice_number(date.today())
        pdf = documents.invoice_pdf(quote, quote["ref"], number, self._client(contact))
        prof = documents.get_profile()
        pay = (f"Règlement par virement : {prof['bank']} — RIB {prof['rib']}." if prof.get("rib")
               else "Nos coordonnées bancaires vous seront communiquées.")
        body = (f"Bonjour,\n\nMerci, nous avons bien reçu votre accord sur le devis {quote['ref']}. "
                "Nous lançons la commande auprès de notre atelier.\n\n"
                f"Veuillez trouver ci-joint la facture {number} d'un montant de "
                f"{pricing.money(quote['total_ttc'], quote['currency'])} TTC.\n{pay}")
        if not fresh.get("logo_ready"):
            body += "\n\nMerci de nous transmettre votre logo (SVG, PDF ou AI) pour lancer la fabrication."
        self._send(m, contact, order, f"Facture {number} — commande {quote['ref']}", body, "invoice", v.decision,
                   v.reason, v.action_id, self._direct(m, pricing.get_grid()), attachments=[str(pdf)])
        db.q("""UPDATE §.orders SET status = 'INVOICED', updated_at = now(), details = details || %s::jsonb
                WHERE id = %s""",
             (json.dumps({"invoice": {"number": number, "pdf": str(pdf), "issued": date.today().isoformat(),
                                      "total_ttc": quote["total_ttc"], "currency": quote["currency"]}}), order["id"]))
        return number

    @staticmethod
    def _agrees(body: str) -> bool:
        """Formules d'accord détectées en code : l'IA peut les manquer. Elles ne valent accord
        qu'après la vérification d'ActionGuard (référence du devis citée, aucune condition)."""
        return bool(re.search(r"bon pour accord|\bd'?accord\b|\bok pour\b|nous acceptons|on valide|nous validons|c'est valid",
                              body, re.IGNORECASE)
                    and not re.search(r"\b(pas|plus|jamais)\s+(d'?accord|ok)\b|\bn'acceptons pas\b|\bne validons pas\b",
                                      body, re.IGNORECASE))

    def _remind_quote(self, m, contact, order, ev, llm_ev, tokens, subject, why: str) -> Dict[str, Any]:
        """Devis en cours : le code répond avec le devis lui-même (montants, validité, comment l'accepter).
        Même règle d'envoi qu'un devis : il ne fait que le répéter."""
        q = (order["details"] or {})["quote"]
        ref, m_ = q["ref"], (lambda x: pricing.money(x, q["currency"]))
        until = date.fromisoformat(q["valid_until"]) if q.get("valid_until") else None
        pdf = q.get("pdf")
        if not (pdf and Path(pdf).is_file()):          # devis envoyé avant les PDF : on le produit maintenant
            pdf = str(documents.quote_pdf(q, ref, self._client(contact)))
        amounts = (f"{q['quantity']} × {q['label']}, {m_(q['net_ht'])} HT, TVA {m_(q['vat'])}"
                   + (f", timbre fiscal {m_(q['stamp_duty'])}" if q.get("stamp_duty") else "")
                   + f", soit {m_(q['total_ttc'])} TTC")
        if until and until < date.today():
            body = (f"Bonjour,\n\nMerci pour votre message. Notre devis {ref} ({amounts}) a expiré le "
                    f"{until:%d/%m/%Y}. Dites-nous si vous souhaitez toujours ces cartes : nous vous enverrons "
                    "un devis à jour.")
        else:
            body = (f"Bonjour,\n\nMerci pour votre message. Voici le devis en cours, {ref} : {amounts}"
                    + (f", valable jusqu'au {until:%d/%m/%Y}" if until else "") + ". Il est joint en PDF.\n\n"
                    f"La facture est émise dès votre accord écrit : il suffit de répondre « Bon pour accord {ref} ».\n"
                    "Pour modifier la quantité ou la finition, ou pour toute autre question, dites-le-nous : "
                    "nous vous répondrons ou vous enverrons un nouveau devis.")
        v = self.guard.submit(ActionRequest("COMMERCIAL", "reply_client",
                                            {"to": m["from_addr"], "subject": subject, "body": body,
                                             "kind": "quote_reminder"},
                                            [e for e in (ev, llm_ev) if e], order_id=str(order["id"]),
                                            token_cost=tokens, rationale=why))
        if v.decision == "BLOCK":
            self._draft_for_human(m, contact, f"Rappel du devis bloqué : {v.reason}", 0)
            self._done(m, order, f"rappel du devis {ref} bloqué : {v.reason}")
            return {"id": m["id"], "result": "needs_human"}
        auto = v.decision == ALLOW and self._direct(m, pricing.get_grid()) and self._auto_quota_ok(contact["id"])
        status = self._send(m, contact, order, subject, body, "quote_reminder", v.decision, v.reason, v.action_id,
                            auto, attachments=[pdf])
        self._done(m, order, f"{why} — devis {ref} rappelé au client")
        return {"id": m["id"], "result": status, "kind": "quote_reminder", "ref": ref}

    _DISCOUNT_CLAIM = re.compile(r"\d+(?:[.,]\d+)?\s*%|\b(remise|rabais|r[ée]duction|geste commercial|ristourne)\b",
                                 re.IGNORECASE)

    def _after_acceptance(self, m, contact, order, ev, llm_ev, tokens, subject, why: str) -> Dict[str, Any]:
        """Commande acceptée : le code répond avec les faits (devis accepté, facture). Une remise
        réclamée après l'accord n'est jamais appliquée automatiquement : le client en est informé,
        un humain est averti (brouillon à valider + alerte au registre)."""
        d = order["details"] or {}
        q, inv = d["quote"], d.get("invoice") or {}
        ref, money_ = q["ref"], (lambda x: pricing.money(x, q["currency"]))
        facts = (f"Votre commande sur le devis {ref} est confirmée : {q['quantity']} × {q['label']}, "
                 f"{money_(q['total_ttc'])} TTC"
                 + (f". La facture {inv['number']} vous a été envoyée le "
                    f"{date.fromisoformat(inv['issued']):%d/%m/%Y}." if inv.get("number") else
                    ". La facture est en cours de préparation."))
        claim = self._DISCOUNT_CLAIM.search(m["body"] or "")
        if claim:
            text = (f"Bonjour,\n\nMerci pour votre message. {facts}\n\n"
                    f"Aucune remise n'est enregistrée de notre côté sur cette commande : elle reste au prix du devis "
                    f"accepté. Votre demande est transmise à un conseiller, qui vous répondra directement.")
            note = (f"Remise réclamée après l'accord sur {ref} (« {claim.group(0)} ») : aucune approbation au "
                    "registre, rien n'est appliqué. Réponse au client à rédiger par un humain.")
            self.guard.ledger.append({"agent": "COMMERCIAL", "action": "discount_claim_after_acceptance",
                                      "order_id": str(order["id"]), "decision": "VERIFY", "reason": note,
                                      "evidence": [ev.to_dict()], "policy_version": self.policy.version})
            self._draft_for_human(m, contact, note, 0)
        else:
            text = (f"Bonjour,\n\nMerci pour votre message. {facts}"
                    + ("" if d.get("logo_ready") else
                       "\n\nMerci de nous transmettre votre logo (SVG, PDF ou AI) pour lancer la fabrication.")
                    + "\n\nPour toute autre demande sur cette commande, un conseiller vous répondra.")
        v = self.guard.submit(ActionRequest("COMMERCIAL", "reply_client",
                                            {"to": m["from_addr"], "subject": subject, "body": text,
                                             "kind": "after_acceptance"},
                                            [e for e in (ev, llm_ev) if e], order_id=str(order["id"]),
                                            token_cost=tokens, rationale=why))
        if v.decision == "BLOCK":
            self._draft_for_human(m, contact, f"Réponse après accord bloquée : {v.reason}", 0)
            self._done(m, order, f"réponse après accord bloquée : {v.reason}")
            return {"id": m["id"], "result": "needs_human"}
        auto = v.decision == ALLOW and self._direct(m, pricing.get_grid()) and self._auto_quota_ok(contact["id"])
        status = self._send(m, contact, order, subject, text, "after_acceptance", v.decision, v.reason,
                            v.action_id, auto)
        self._done(m, order, f"{why} — commande {ref} déjà acceptée"
                   + (" ; remise réclamée : transmise à un humain" if claim else ""))
        return {"id": m["id"], "result": status, "kind": "after_acceptance", "discount_claim": bool(claim)}

    @staticmethod
    def _open_order(contact: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        return db.q("""SELECT * FROM §.orders WHERE contact_id = %s AND status NOT IN ('CLOSED','CANCELLED')
                       ORDER BY id DESC LIMIT 1""", (contact["id"],), one=True)

    def _order_for(self, contact: Dict[str, Any], info: Dict[str, Any]) -> Dict[str, Any]:
        """Dossier ouvert du contact, complété avec ce que le client vient de préciser."""
        o = self._open_order(contact)
        new = {k: info.get(k) for k in FIELDS if info.get(k) not in (None, "")}
        if not o:
            o = db.q("""INSERT INTO §.orders (contact_id, status, product, quantity, deadline, details)
                        VALUES (%s, 'REQUESTED', %s, %s, %s, %s::jsonb) RETURNING *""",
                     (contact["id"], new.get("product"), new.get("quantity"), new.get("deadline"),
                      json.dumps(new)), one=True)
        elif new:
            merged = {**(o["details"] or {}), **new}
            o = db.q("""UPDATE §.orders SET details = %s::jsonb, product = COALESCE(%s, product),
                        quantity = COALESCE(%s, quantity), deadline = COALESCE(%s, deadline), updated_at = now()
                        WHERE id = %s RETURNING *""",
                     (json.dumps(merged), new.get("product"), new.get("quantity"), new.get("deadline"),
                      o["id"]), one=True)
        return o

    @staticmethod
    def _dossier_line(d: Dict[str, Any]) -> str:
        parts = [f"{d['quantity']} cartes" if d.get("quantity") else None, d.get("finish"),
                 f"pour le {d['deadline']}" if d.get("deadline") else None,
                 "logo reçu" if d.get("logo_ready") else None]
        return ", ".join(p for p in parts if p) or "rien de précisé"

    def _questions_text(self, missing: List[str], d: Dict[str, Any]) -> str:
        noted = self._dossier_line(d)
        return ("Bonjour,\n\nMerci pour votre message."
                + (f" Nous avons bien noté : {noted}." if noted != "rien de précisé" else "")
                + "\n\nPour préparer votre devis, pourriez-vous nous préciser :\n"
                + "\n".join(f"• {x}" for x in missing)
                + "\n\nNous vous répondons dès réception.")

    def _ack_text(self, d: Dict[str, Any]) -> str:
        return (f"Bonjour,\n\nMerci, votre demande est complète ({self._dossier_line(d)}). "
                "Nous préparons votre devis et vous l'envoyons très rapidement.")

    @staticmethod
    def _extract_in_code(info: Dict[str, Any], body: str) -> Dict[str, Any]:
        """Complète ce que l'IA a manqué (jamais ne la contredit) : quantité, date, finition.

        La signature (téléphone, adresse) est retirée avant, pour ne pas la prendre pour une quantité.
        """
        text = re.split(r"\n\s*(cordialement|bien à vous|salutations|--)\b", body, maxsplit=1, flags=re.IGNORECASE)[0]
        out = dict(info)
        # Correction explicite (« 4 au lieu de 5 », « 250 cartes pas 500 ») : c'est le premier nombre qui compte.
        corr = re.search(r"\b(\d{1,6})\s*(?:cartes?|pi[eè]ces|exemplaires)?\s*(?:,\s*)?(?:au lieu de|et non|pas|plut[oô]t que)"
                         r"\s+(?:les\s+)?(\d{1,6})\b", text, re.IGNORECASE)
        if corr and corr.group(1) != corr.group(2):
            out["quantity"] = int(corr.group(1))
        if not out.get("quantity"):
            m = (re.search(r"\b(?:nombre|quantit[ée]|qt[ée]|qty)\s*(?:de cartes)?\s*[:=]?\s*(\d{1,6})\b", text, re.IGNORECASE)
                 or re.search(r"\b(\d{1,6})\s*(?:cartes?|exemplaires|pi[eè]ces|unit[ée]s)\b", text, re.IGNORECASE))
            if m and 0 < int(m.group(1)) <= 1_000_000:
                out["quantity"] = int(m.group(1))
        if not out.get("deadline"):
            m = (re.search(r"\b(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4})\b", text)
                 or re.search(r"\b(\d{1,2}\s+(?:janvier|f[ée]vrier|mars|avril|mai|juin|juillet|ao[uû]t|septembre|"
                              r"octobre|novembre|d[ée]cembre)(?:\s+\d{4})?)\b", text, re.IGNORECASE))
            if m:
                out["deadline"] = m.group(1)
        found = pricing.match_item(pricing.get_grid(), text)
        if len(found) == 1 and not pricing.match_item(pricing.get_grid(), out.get("finish") or ""):
            out["finish"] = found[0]["label"]          # la finition reconnue par les mots-clés de la grille
        if not re.search(r"\blogo\b", text, re.IGNORECASE):
            out["logo_ready"] = None          # pas mentionné : ne jamais effacer un logo déjà reçu
        elif out.get("logo_ready") in (None, False) and not re.search(r"\b(pas|sans|aucun)\s+(de\s+)?logo\b",
                                                                       text, re.IGNORECASE):
            out["logo_ready"] = True
        return out

    def _auto_quota_ok(self, contact_id: int) -> bool:
        """Anti-boucle : ne compte que les réponses parties SANS humain (ni prospection, ni messages validés)."""
        cap = int(self.policy.get("live.max_auto_replies_per_contact_per_day", 3))
        kinds = list(self.policy.get("live.auto_send_kinds") or [])
        n = db.q("""SELECT count(*) AS n FROM §.messages WHERE direction = 'out' AND contact_id = %s
                    AND status IN ('queued','sent') AND approved_by IS NULL AND kind = ANY(%s)
                    AND created_at > now() - interval '1 day'""", (contact_id, kinds), one=True)
        return n["n"] < cap

    def _draft_for_human(self, m, contact, note, tokens) -> None:
        db.add_outbound(m["from_addr"], f"Re: {m['subject'] or ''}", f"[À rédiger par un humain] {note}", "other",
                        "pending_approval", "COMMERCIAL", "VERIFY", note, contact_id=contact["id"],
                        in_reply_to=m["message_id"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--loop", type=int, default=0, help="intervalle en secondes")
    ap.add_argument("--model", default=None)
    a = ap.parse_args()
    db.init_schema()
    runner = LiveRunner(OllamaLLM(model=a.model))
    while True:
        print(runner.cycle(), flush=True)
        if a.once or not a.loop:
            break
        time.sleep(a.loop)


if __name__ == "__main__":
    main()
