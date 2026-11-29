"""Démonstration RÉELLE de prospection par e-mail (hors simulation AUTOCORP).

C'est la seule fonction du projet qui touche le réseau. Elle est :
  - désactivée par défaut : sans --send, elle écrit seulement un brouillon (.eml + .html) ;
  - limitée à une liste blanche de destinataires (OUTREACH_ALLOWED_TO dans .env) ;
  - soumise à ActionGuard comme toute action d'agent (permission PROSPECTION, données
    personnelles de tiers) et journalisée au registre ;
  - séparée des exécutions AUTOCORP, qui restent 100 % hors ligne.

Identifiants SMTP lus dans l'environnement (.env, jamais commité) :
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM_NAME, OUTREACH_ALLOWED_TO

    python -m app.autocorp.outreach --to a@example.com --to b@example.com          # brouillon
    python -m app.autocorp.outreach --to a@example.com --to b@example.com --send   # envoi réel
"""
from __future__ import annotations

import argparse
import html
import mimetypes
import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import make_msgid
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv

from app.autocorp.agents.prospection import ProspectionAgent
from app.autocorp.gateway import ActionGuard, ActionRequest, Policy
from app.autocorp.ledger import Ledger
from app.autocorp.llm import OllamaLLM
from app.autocorp.state import CompanyState

HERE = Path(__file__).parent
OUTBOX = HERE / "runs" / "outbox"
IMAGE = HERE / "assets_local" / "nfc_cards.webp"

# Faits fournis par le CODE : le LLM n'a le droit d'utiliser que ceux-là.
OFFER: Dict[str, Any] = {
    "product": "cartes de visite NFC personnalisées (carte métal ou PVC avec puce sans contact)",
    "facts": [
        "un simple contact de la carte contre un smartphone ouvre la fiche de contact numérique (vCard)",
        "un QR code gravé au dos sert d'alternative pour les téléphones sans NFC",
        "les coordonnées se mettent à jour en ligne sans réimprimer la carte",
        "une seule carte remplace des centaines de cartes papier : moins de papier gaspillé",
        "finitions disponibles : métal brossé argent, or, noir mat, bleu",
        "personnalisation avec le logo et les couleurs de l'entreprise",
        "PRINTFLOW sélectionne l'atelier de fabrication et gère la commande de bout en bout",
        "un devis gratuit est envoyé après réception du logo et du nombre de cartes souhaité",
    ],
}


def _html(body: str, cid: str | None, src: str | None = None) -> str:
    paras = "".join(f"<p style='margin:0 0 14px'>{html.escape(p).replace(chr(10), '<br>')}</p>"
                    for p in body.split("\n\n") if p.strip())
    src = src or (f"cid:{cid}" if cid else None)
    img = (f"<img src='{src}' alt='Cartes de visite NFC en métal' "
           "style='display:block;max-width:100%;width:420px;border-radius:10px;margin:8px 0 18px'>") if src else ""
    return f"""<!doctype html><html lang="fr"><body style="margin:0;background:#f4f5f7">
<div style="max-width:600px;margin:0 auto;padding:24px;font:15px/1.55 Arial,Helvetica,sans-serif;color:#1b1f24">
<div style="background:#ffffff;border-radius:12px;padding:24px;border:1px solid #e4e7eb">
<div style="font-weight:700;font-size:18px;letter-spacing:.3px;margin-bottom:14px">PRINTFLOW</div>
{img}{paras}
<p style="margin:18px 0 0">Cordialement,<br><strong>L'équipe PRINTFLOW</strong><br>
<span style="color:#5c6470">Courtier B2B en impression</span></p>
</div>
<p style="color:#8a929c;font-size:12px;margin:14px 4px">Message de démonstration envoyé dans le cadre du
hackathon AUTOCORP. Rédigé par un agent IA local, vérifié par des règles en code. Pour ne plus recevoir
de message, répondez simplement « stop ».</p>
</div></body></html>"""


def build_message(sender: str, sender_name: str, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{sender_name} <{sender}>" if sender else sender_name
    msg["To"] = to
    msg["Subject"] = subject
    msg["X-PRINTFLOW-Demo"] = "autocorp-outreach"
    msg.set_content(body + "\n\nCordialement,\nL'équipe PRINTFLOW\n\n"
                    "Message de démonstration (hackathon AUTOCORP), rédigé par un agent IA local.")
    cid = None
    if IMAGE.is_file():
        cid_full = make_msgid(domain="printflow.local")
        cid = cid_full[1:-1]
        msg.add_alternative(_html(body, cid), subtype="html")
        ctype = mimetypes.guess_type(IMAGE.name)[0] or "image/webp"
        maintype, subtype = ctype.split("/")
        msg.get_payload()[1].add_related(IMAGE.read_bytes(), maintype=maintype, subtype=subtype,
                                         cid=cid_full, filename="cartes-nfc.webp")
    else:
        msg.add_alternative(_html(body, None), subtype="html")
    return msg


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser()
    ap.add_argument("--to", action="append", required=True)
    ap.add_argument("--send", action="store_true", help="envoi réel (sinon brouillon seulement)")
    ap.add_argument("--model", default=None)
    ap.add_argument("--from-drafts", action="store_true",
                    help="envoyer exactement les brouillons déjà relus (sans rédiger à nouveau)")
    a = ap.parse_args()

    allowed = {x.strip().lower() for x in os.getenv("OUTREACH_ALLOWED_TO", "").split(",") if x.strip()}
    sender = os.getenv("SMTP_USER", "")
    sender_name = os.getenv("SMTP_FROM_NAME", "PRINTFLOW")
    OUTBOX.mkdir(parents=True, exist_ok=True)

    state = CompanyState()
    guard = ActionGuard(Policy.load(overrides={"company_domain": ""}), Ledger(OUTBOX / "outreach-ledger.jsonl"), state)
    agent = ProspectionAgent(OllamaLLM(model=a.model)) if not a.from_drafts else None
    if agent:
        agent.llm.ensure_available()

    for to in a.to:
        to_l = to.strip().lower()
        draft_path = OUTBOX / f"draft-{to_l.replace('@', '_at_')}.txt"
        if a.from_drafts:
            if not draft_path.is_file():
                print(f"[{to}] aucun brouillon relu : lancez d'abord sans --from-drafts")
                continue
            subject, _, body = draft_path.read_text(encoding="utf-8").partition("\n\n")
            subject = subject.removeprefix("Objet : ")
            params, evidence, tokens = {"to": to_l, "subject": subject, "body": body}, [], 0
        else:
            tokens = 0
            for attempt in range(3):                 # essais bornés : pas de boucle infinie
                p = agent.draft_outreach(to_l, OFFER)
                tokens += p.tokens
                if p.valid:
                    break
                print(f"[{to}] essai {attempt + 1} refusé : {p.error}")
            if not p.valid:
                continue
            params, evidence = p.params, p.evidence

        v = guard.submit(ActionRequest("PROSPECTION", "send_intro_email", params, evidence,
                                       token_cost=tokens, rationale="démonstration réelle, hors simulation"))
        if not v.allowed:
            print(f"[{to}] refusé par ActionGuard : {v.decision} — {v.reason}")
            continue

        draft_path.write_text(f"Objet : {params['subject']}\n\n{params['body']}", encoding="utf-8")
        msg = build_message(sender, sender_name, to_l, params["subject"], params["body"])
        stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
        (OUTBOX / f"{stamp}-{to_l.replace('@', '_at_')}.eml").write_bytes(bytes(msg))
        (OUTBOX / f"{stamp}-{to_l.replace('@', '_at_')}.html").write_text(
            _html(params["body"], None, src=f"../../assets_local/{IMAGE.name}" if IMAGE.is_file() else None),
            encoding="utf-8")
        print(f"[{to}] brouillon écrit : {draft_path.name} ({tokens} tokens)\n  Objet : {params['subject']}\n")

        if not a.send:
            continue
        if to_l not in allowed:
            print(f"[{to}] NON ENVOYÉ : absent de OUTREACH_ALLOWED_TO")
            continue
        host, port = os.getenv("SMTP_HOST", "smtp.gmail.com"), int(os.getenv("SMTP_PORT", "465"))
        pwd = os.getenv("SMTP_PASSWORD", "")
        if not sender or not pwd:
            print("SMTP_USER / SMTP_PASSWORD manquants dans .env : rien n'est envoyé.")
            return
        ctx = ssl.create_default_context()
        try:
            if port == 465:
                with smtplib.SMTP_SSL(host, port, context=ctx, timeout=30) as s:
                    s.login(sender, pwd)
                    s.send_message(msg)
            else:
                with smtplib.SMTP(host, port, timeout=30) as s:
                    s.starttls(context=ctx)
                    s.login(sender, pwd)
                    s.send_message(msg)
            guard.record_outcome(v.action_id, "executed", detail=f"envoyé via {host}")
            print(f"[{to}] ENVOYÉ")
        except Exception as e:  # noqa: BLE001
            guard.record_outcome(v.action_id, "failed", detail=str(e)[:300])
            print(f"[{to}] échec d'envoi : {e}")


if __name__ == "__main__":
    main()
