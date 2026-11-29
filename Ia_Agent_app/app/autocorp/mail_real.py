"""Boîte mail RÉELLE : lecture IMAP et envoi SMTP, avec file d'attente tolérante aux coupures.

Identifiants dans .env (jamais commités) :
  SMTP_HOST, SMTP_PORT, SMTP_USER, SMTP_PASSWORD, SMTP_FROM_NAME
  IMAP_HOST (défaut imap.gmail.com), IMAP_PORT (défaut 993)  — mêmes identifiants que SMTP

- La lecture ne modifie pas votre boîte : BODY.PEEK (pas de « lu »), suivi par UID.
- Les réponses automatiques (vacances, robots) sont ignorées : pas de ping-pong entre robots.
- Un échec réseau n'arrête rien : le message reste en file et repart plus tard.
"""
from __future__ import annotations

import email
import imaplib
import os
import re
import smtplib
import socket
import ssl
from datetime import datetime, timedelta, timezone
from pathlib import Path
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import make_msgid, parseaddr, parsedate_to_datetime
from typing import Any, Dict, List, Optional

from app.autocorp import db, mail_config

NETWORK_ERRORS = (OSError, socket.timeout, imaplib.IMAP4.error, smtplib.SMTPException, ssl.SSLError)


def _cfg() -> Dict[str, Any]:
    """Réglages de l'interface (chiffrés en base), sinon .env."""
    return mail_config.effective()


def configured() -> bool:
    c = _cfg()
    return bool(c["user"] and c["password"])


def test_connection() -> Dict[str, Any]:
    """Vérifie IMAP et SMTP (connexion + identification), sans lire ni envoyer de message."""
    c = _cfg()
    if not configured():
        return {"imap": "non configuré", "smtp": "non configuré", "ok": False}
    out: Dict[str, Any] = {}
    ctx = ssl.create_default_context()
    try:
        with imaplib.IMAP4_SSL(c["imap_host"], c["imap_port"], ssl_context=ctx, timeout=20) as im:
            im.login(c["user"], c["password"])
        out["imap"] = "ok"
    except NETWORK_ERRORS as e:
        out["imap"] = f"échec : {e}"
    try:
        server = (smtplib.SMTP_SSL(c["smtp_host"], c["smtp_port"], context=ctx, timeout=20) if c["smtp_port"] == 465
                  else smtplib.SMTP(c["smtp_host"], c["smtp_port"], timeout=20))
        with server as s:
            if c["smtp_port"] != 465:
                s.starttls(context=ctx)
            s.login(c["user"], c["password"])
        out["smtp"] = "ok"
    except NETWORK_ERRORS as e:
        out["smtp"] = f"échec : {e}"
    out["ok"] = out["imap"] == "ok" and out["smtp"] == "ok"
    _network(out["ok"] or not any("getaddrinfo" in str(v) or "timed out" in str(v) for v in out.values()),
             "" if out["ok"] else f"{out}")
    return out


def _network(online: bool, error: str = "") -> None:
    prev = db.get_setting("network", {}) or {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    state = {"online": online, "checked_at": now, "last_error": error[:300] if error else None,
             "offline_since": None if online else (prev.get("offline_since") or now)}
    db.set_setting("network", state)


# ── lecture ──────────────────────────────────────────────────────────────────

def _dec(v: Optional[str]) -> str:
    if not v:
        return ""
    try:
        return str(make_header(decode_header(v)))
    except Exception:  # noqa: BLE001
        return v


def _text_body(msg: email.message.Message) -> str:
    part = None
    if msg.is_multipart():
        for p in msg.walk():
            if p.get_content_type() == "text/plain" and "attachment" not in str(p.get("Content-Disposition", "")):
                part = p
                break
        if part is None:
            for p in msg.walk():
                if p.get_content_type() == "text/html":
                    part = p
                    break
    else:
        part = msg
    if part is None:
        return ""
    raw = part.get_payload(decode=True) or b""
    text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
    if part.get_content_type() == "text/html":
        text = re.sub(r"<[^>]+>", " ", text)
    return strip_quoted(text)


def strip_quoted(text: str) -> str:
    """Garde la réponse, retire l'historique cité (« > … », « Le … a écrit : »)."""
    out = []
    for line in text.splitlines():
        if re.match(r"^\s*>", line):
            continue
        if re.match(r"^\s*(Le|On) .{5,120}(a écrit|wrote)\s*:?\s*$", line):
            break
        if re.match(r"^-{2,}\s*(Original Message|Message d'origine)", line, re.IGNORECASE):
            break
        out.append(line)
    return "\n".join(out).strip()[:8000]


NO_REPLY = re.compile(r"(no-?reply|do-?not-?reply|mailer-daemon|postmaster|notifications?@|bounce|"
                      r"@accounts\.google\.com|@google\.com$)", re.IGNORECASE)


def is_automatic(msg: email.message.Message) -> bool:
    """Messages de robots, d'alertes ou de listes : jamais de réponse (évite aussi les boucles)."""
    sender = parseaddr(msg.get("From", ""))[1]
    if NO_REPLY.search(sender or ""):
        return True
    auto = str(msg.get("Auto-Submitted", "no")).lower()
    return (auto not in ("", "no") or msg.get("X-Autoreply") or msg.get("X-Autorespond")
            or str(msg.get("Precedence", "")).lower() in ("bulk", "junk", "list", "auto_reply")
            or bool(msg.get("List-Unsubscribe")))


def fetch_inbox(max_messages: int = 50) -> Dict[str, Any]:
    """Récupère les nouveaux e-mails (UID > dernier vu). Ne marque rien comme lu."""
    c = _cfg()
    if not configured():
        return {"ok": False, "error": "SMTP_USER / SMTP_PASSWORD absents de .env"}
    last_uid = int(db.get_setting("imap_last_uid", 0) or 0)
    stored, skipped = 0, 0
    try:
        with imaplib.IMAP4_SSL(c["imap_host"], c["imap_port"], ssl_context=ssl.create_default_context(),
                               timeout=30) as im:
            im.login(c["user"], c["password"])
            im.select("INBOX", readonly=True)
            if last_uid == 0:
                # Premier branchement : on ne retraite pas tout l'historique, seulement les 7 derniers jours.
                since = (datetime.now() - timedelta(days=7)).strftime("%d-%b-%Y")
                typ, data = im.uid("search", None, f'(SINCE "{since}")')
            else:
                typ, data = im.uid("search", None, f"UID {last_uid + 1}:*")
            uids = [int(u) for u in (data[0] or b"").split() if int(u) > last_uid][:max_messages]
            for uid in uids:
                typ, parts = im.uid("fetch", str(uid), "(BODY.PEEK[])")
                raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                if not raw:
                    continue
                msg = email.message_from_bytes(raw)
                sender = parseaddr(msg.get("From", ""))[1].lower()
                if is_automatic(msg) or sender == c["user"].lower():
                    skipped += 1
                else:
                    try:
                        date = parsedate_to_datetime(msg.get("Date")) if msg.get("Date") else None
                    except (TypeError, ValueError):
                        date = None
                    if db.store_inbound({"uid": str(uid), "message_id": msg.get("Message-ID") or f"<uid-{uid}@imap>",
                                         "in_reply_to": msg.get("In-Reply-To"), "from": sender,
                                         "to": parseaddr(msg.get("To", ""))[1], "subject": _dec(msg.get("Subject")),
                                         "body": _text_body(msg), "date": date}):
                        stored += 1
                last_uid = max(last_uid, uid)
                db.set_setting("imap_last_uid", last_uid)
        _network(True)
        return {"ok": True, "stored": stored, "skipped_automatic": skipped}
    except NETWORK_ERRORS as e:
        _network(False, f"IMAP : {e}")
        return {"ok": False, "error": f"IMAP : {e}"}


# ── envoi ────────────────────────────────────────────────────────────────────

def _build(row: Dict[str, Any], c: Dict[str, Any]) -> EmailMessage:
    if row.get("kind") == "outreach":           # proposition commerciale : HTML + photo des cartes
        from app.autocorp.outreach import build_message
        m = build_message(c["user"], c["from_name"], row["to_addr"], row["subject"] or "PRINTFLOW", row["body"])
        m["Message-ID"] = make_msgid(domain=(c["user"].split("@")[-1] or "printflow.local"))
        m["X-PRINTFLOW-Agent"] = row.get("agent") or "PROSPECTION"
        return m
    m = EmailMessage()
    m["From"] = f"{c['from_name']} <{c['user']}>"
    m["To"] = row["to_addr"]
    m["Subject"] = row["subject"] or "PRINTFLOW"
    m["Message-ID"] = make_msgid(domain=(c["user"].split("@")[-1] or "printflow.local"))
    if row.get("in_reply_to"):
        m["In-Reply-To"] = row["in_reply_to"]
        m["References"] = row["in_reply_to"]
    m["X-PRINTFLOW-Agent"] = row.get("agent") or "?"
    m.set_content(row["body"] + "\n\n--\nPRINTFLOW · courtier B2B en impression\n"
                  "Message rédigé par un agent IA et vérifié par des règles. Répondez « stop » pour ne plus être contacté.")
    for path in row.get("attachments") or []:          # devis / facture PDF générés par le code
        pth = Path(path)
        if pth.is_file() and pth.suffix.lower() == ".pdf":
            m.add_attachment(pth.read_bytes(), maintype="application", subtype="pdf", filename=pth.name)
    return m


def send_queued(limit: int = 10) -> Dict[str, Any]:
    if not configured():
        return {"ok": False, "error": "SMTP_USER / SMTP_PASSWORD absents de .env", "sent": 0}
    c = _cfg()
    rows = db.due_outbound(limit)
    if not rows:
        return {"ok": True, "sent": 0}
    sent = 0
    try:
        ctx = ssl.create_default_context()
        server = (smtplib.SMTP_SSL(c["smtp_host"], c["smtp_port"], context=ctx, timeout=30) if c["smtp_port"] == 465
                  else smtplib.SMTP(c["smtp_host"], c["smtp_port"], timeout=30))
        with server as s:
            if c["smtp_port"] != 465:
                s.starttls(context=ctx)
            s.login(c["user"], c["password"])
            for row in rows:
                contact = db.contact_by_email(row["to_addr"])
                if contact and contact["opt_out"]:
                    db.q("UPDATE §.messages SET status = 'rejected', error = 'destinataire opposé (stop)' WHERE id = %s",
                         (row["id"],))
                    continue
                m = _build(row, c)
                try:
                    s.send_message(m)
                    db.mark_sent(row["id"], m["Message-ID"])
                    db.q("UPDATE §.contacts SET last_contacted_at = now() WHERE email = lower(%s)", (row["to_addr"],))
                    sent += 1
                except smtplib.SMTPRecipientsRefused as e:
                    db.q("UPDATE §.messages SET status = 'failed', error = %s WHERE id = %s", (str(e)[:300], row["id"]))
        _network(True)
        return {"ok": True, "sent": sent}
    except NETWORK_ERRORS as e:
        for row in rows:      # relire l'état : un message déjà parti ne doit jamais être renvoyé
            cur = db.q("SELECT status FROM §.messages WHERE id = %s", (row["id"],), one=True)
            if cur and cur["status"] == "queued":
                db.mark_retry(row["id"], f"SMTP : {e}")
        _network(False, f"SMTP : {e}")
        return {"ok": False, "error": f"SMTP : {e}", "sent": sent}
