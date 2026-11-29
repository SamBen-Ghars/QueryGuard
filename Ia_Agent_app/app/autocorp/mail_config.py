"""Réglages de la boîte mail, modifiables depuis l'interface.

Stockés dans PostgreSQL (printflow.settings, clé `mail_config`). Le mot de passe est
CHIFFRÉ (Fernet) avec une clé dérivée de JWT_SECRET_KEY (.env) : il n'est jamais renvoyé
au navigateur, ni écrit en clair en base ou dans les journaux.
Les variables .env (SMTP_USER, …) restent un repli si rien n'est configuré dans l'interface.
"""
from __future__ import annotations

import base64
import hashlib
import os
import re
from typing import Any, Dict, List

from cryptography.fernet import Fernet, InvalidToken

from app.autocorp import db

KEY = "mail_config"
DEFAULTS = {"user": "", "from_name": "PRINTFLOW", "smtp_host": "smtp.gmail.com", "smtp_port": 465,
            "imap_host": "imap.gmail.com", "imap_port": 993, "allowed_to": []}
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}")
_HOST = re.compile(r"[A-Za-z0-9.-]{3,253}")


def _fernet() -> Fernet:
    secret = os.getenv("JWT_SECRET_KEY") or os.getenv("DB_PASSWORD") or ""
    if not secret:
        raise RuntimeError("JWT_SECRET_KEY absent de .env : impossible de chiffrer le mot de passe")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("printflow-mail:" + secret).encode()).digest()))


def _stored() -> Dict[str, Any]:
    try:
        return db.get_setting(KEY, {}) or {}
    except Exception:  # noqa: BLE001 — base indisponible : on retombe sur .env
        return {}


def effective() -> Dict[str, Any]:
    """Configuration utilisée par le code (mot de passe déchiffré). Interface > .env > défauts."""
    s = _stored()
    env = {"user": os.getenv("SMTP_USER", ""), "from_name": os.getenv("SMTP_FROM_NAME", ""),
           "smtp_host": os.getenv("SMTP_HOST", ""), "smtp_port": os.getenv("SMTP_PORT", ""),
           "imap_host": os.getenv("IMAP_HOST", ""), "imap_port": os.getenv("IMAP_PORT", ""),
           "allowed_to": [x.strip() for x in os.getenv("OUTREACH_ALLOWED_TO", "").split(",") if x.strip()]}
    out = dict(DEFAULTS)
    for src in (env, s):
        out.update({k: v for k, v in src.items() if k in DEFAULTS and v not in ("", None, [])})
    out["smtp_port"], out["imap_port"] = int(out["smtp_port"]), int(out["imap_port"])
    pwd = ""
    if s.get("password_enc"):
        try:
            pwd = _fernet().decrypt(s["password_enc"].encode()).decode()
        except (InvalidToken, RuntimeError):
            pwd = ""
    out["password"] = pwd or os.getenv("SMTP_PASSWORD", "")
    out["source"] = "interface" if s.get("user") else ("fichier .env" if env["user"] else "aucune")
    return out


def public() -> Dict[str, Any]:
    """Ce que voit le navigateur : tout sauf le mot de passe."""
    e = effective()
    pwd = e.pop("password")
    return {**e, "has_password": bool(pwd)}


def save(changes: Dict[str, Any]) -> Dict[str, Any]:
    s = _stored()
    user = str(changes.get("user", s.get("user", ""))).strip().lower()
    if user and not _EMAIL.fullmatch(user):
        raise ValueError("adresse de la boîte invalide")
    new: Dict[str, Any] = {"user": user}
    new["from_name"] = str(changes.get("from_name", s.get("from_name", "PRINTFLOW")) or "PRINTFLOW").strip()[:60]
    for h in ("smtp_host", "imap_host"):
        v = str(changes.get(h, s.get(h, DEFAULTS[h])) or DEFAULTS[h]).strip()
        if not _HOST.fullmatch(v):
            raise ValueError(f"{h} invalide")
        new[h] = v
    for p in ("smtp_port", "imap_port"):
        try:
            v = int(changes.get(p, s.get(p, DEFAULTS[p])) or DEFAULTS[p])
        except (TypeError, ValueError):
            raise ValueError(f"{p} invalide")
        if not 1 <= v <= 65535:
            raise ValueError(f"{p} invalide")
        new[p] = v
    allowed = changes.get("allowed_to", s.get("allowed_to", []))
    if isinstance(allowed, str):
        allowed = [x.strip() for x in re.split(r"[,\n;]", allowed) if x.strip()]
    bad = [a for a in allowed if not _EMAIL.fullmatch(a)]
    if bad:
        raise ValueError(f"adresse invalide dans la liste autorisée : {bad[0]}")
    new["allowed_to"] = sorted({a.lower() for a in allowed})
    pwd = str(changes.get("password") or "").replace(" ", "")   # les mots de passe Gmail s'affichent avec espaces
    if pwd:
        new["password_enc"] = _fernet().encrypt(pwd.encode()).decode()
    elif s.get("password_enc") and not changes.get("clear_password"):
        new["password_enc"] = s["password_enc"]
    db.set_setting(KEY, new)
    return public()


def allowed_recipients() -> List[str]:
    return [a.lower() for a in effective().get("allowed_to", [])]
