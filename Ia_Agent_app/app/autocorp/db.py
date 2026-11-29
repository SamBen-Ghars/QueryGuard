"""Base PostgreSQL de PRINTFLOW (schéma `printflow` dans la base de l'application).

Ce qui est ici est la mémoire DURABLE du mode réel : entreprises, contacts (avec source,
date de collecte et opposition), messages entrants et sortants, commandes, et la file des
tâches réseau. Le registre d'audit reste le JSONL chaîné (ledger.py).

Hors ligne : une tâche réseau (lire les e-mails, envoyer, chercher des prospects) est une
ligne de `jobs`. Si le réseau tombe, elle échoue, est reprogrammée avec un délai croissant,
et le travail local des agents continue.
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import psycopg2
import psycopg2.extras
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parents[2] / ".env")

SCHEMA = "printflow"

DDL = """
CREATE SCHEMA IF NOT EXISTS §;

CREATE TABLE IF NOT EXISTS §.companies (
  id            SERIAL PRIMARY KEY,
  name          TEXT NOT NULL,
  domain        TEXT,
  sector        TEXT,
  city          TEXT,
  country       TEXT,
  website       TEXT,
  phone         TEXT,
  source        TEXT NOT NULL,            -- 'manual', 'import', 'openstreetmap', 'website', 'inbound_email'
  source_url    TEXT,
  collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  UNIQUE (name, city)
);

CREATE TABLE IF NOT EXISTS §.contacts (
  id            SERIAL PRIMARY KEY,
  company_id    INTEGER REFERENCES §.companies(id) ON DELETE SET NULL,
  email         TEXT NOT NULL UNIQUE,
  kind          TEXT NOT NULL DEFAULT 'generic',   -- 'generic' (contact@) ou 'person' (jamais collecté en masse)
  name          TEXT,
  opt_out       BOOLEAN NOT NULL DEFAULT false,    -- « stop » : plus aucun message, définitivement
  opt_out_at    TIMESTAMPTZ,
  legal_basis   TEXT NOT NULL DEFAULT 'b2b_legitimate_interest',
  source        TEXT NOT NULL,
  source_url    TEXT,
  collected_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_contacted_at TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS §.messages (
  id            SERIAL PRIMARY KEY,
  direction     TEXT NOT NULL CHECK (direction IN ('in', 'out')),
  status        TEXT NOT NULL,   -- in: new|processed|ignored ; out: draft|pending_approval|queued|sent|failed|rejected
  mailbox_uid   TEXT,
  message_id    TEXT UNIQUE,
  in_reply_to   TEXT,
  from_addr     TEXT,
  to_addr       TEXT,
  subject       TEXT,
  body          TEXT,
  contact_id    INTEGER REFERENCES §.contacts(id) ON DELETE SET NULL,
  order_id      INTEGER,
  kind          TEXT,            -- 'acknowledgment', 'questions', 'confirm_request', 'quote', 'outreach', 'opt_out_ack'
  agent         TEXT,
  decision      TEXT,            -- décision ActionGuard
  reason        TEXT,
  ledger_action_id TEXT,
  attempts      INTEGER NOT NULL DEFAULT 0,
  next_try_at   TIMESTAMPTZ,
  error         TEXT,
  approved_by   TEXT,
  approved_at   TIMESTAMPTZ,
  sent_at       TIMESTAMPTZ,
  received_at   TIMESTAMPTZ,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS messages_status_idx ON §.messages (direction, status);
ALTER TABLE §.messages ADD COLUMN IF NOT EXISTS attachments JSONB NOT NULL DEFAULT '[]'::jsonb;
-- Contact ajouté dans la console : l'agent Prospection lui écrit à la relève suivante.
ALTER TABLE §.contacts ADD COLUMN IF NOT EXISTS prospect_requested_at TIMESTAMPTZ;

CREATE TABLE IF NOT EXISTS §.orders (
  id            SERIAL PRIMARY KEY,
  contact_id    INTEGER REFERENCES §.contacts(id) ON DELETE SET NULL,
  status        TEXT NOT NULL DEFAULT 'REQUESTED',
  product       TEXT,
  quantity      INTEGER,
  deadline      TEXT,
  details       JSONB NOT NULL DEFAULT '{}'::jsonb,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS §.jobs (
  id            SERIAL PRIMARY KEY,
  kind          TEXT NOT NULL,             -- 'fetch_mail', 'send_mail', 'prospect_search'
  payload       JSONB NOT NULL DEFAULT '{}'::jsonb,
  status        TEXT NOT NULL DEFAULT 'pending',   -- pending|running|done|failed
  attempts      INTEGER NOT NULL DEFAULT 0,
  next_try_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
  last_error    TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at   TIMESTAMPTZ
);

CREATE TABLE IF NOT EXISTS §.settings (
  key   TEXT PRIMARY KEY,
  value JSONB NOT NULL
);
"""


def _dsn() -> Dict[str, Any]:
    return {"host": os.getenv("DB_HOST", "localhost"), "port": int(os.getenv("DB_PORT", "5432")),
            "dbname": os.getenv("DB_NAME", "postgres"), "user": os.getenv("DB_USER", "postgres"),
            "password": os.getenv("DB_PASSWORD", ""), "connect_timeout": 5}


@contextmanager
def conn() -> Iterator[Any]:
    c = psycopg2.connect(**_dsn())
    try:
        yield c
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()


def init_schema() -> None:
    with conn() as c, c.cursor() as cur:
        cur.execute(DDL.replace("§", SCHEMA))


def q(sql: str, params: tuple = (), one: bool = False) -> Any:
    with conn() as c, c.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(sql.replace("§", SCHEMA), params)
        if cur.description is None:
            return None
        rows = [dict(r) for r in cur.fetchall()]
        return (rows[0] if rows else None) if one else rows


# ── contacts ─────────────────────────────────────────────────────────────────

def upsert_contact(email: str, source: str, company_id: Optional[int] = None, kind: str = "generic",
                   name: Optional[str] = None, source_url: Optional[str] = None) -> Dict[str, Any]:
    return q("""INSERT INTO §.contacts (email, source, company_id, kind, name, source_url)
                VALUES (lower(%s), %s, %s, %s, %s, %s)
                ON CONFLICT (email) DO UPDATE SET company_id = COALESCE(§.contacts.company_id, EXCLUDED.company_id)
                RETURNING *""", (email, source, company_id, kind, name, source_url), one=True)


def contact_by_email(email: str) -> Optional[Dict[str, Any]]:
    return q("SELECT * FROM §.contacts WHERE email = lower(%s)", (email,), one=True)


def request_prospecting(contact_id: int) -> None:
    q("UPDATE §.contacts SET prospect_requested_at = now() WHERE id = %s", (contact_id,))


def cancel_prospecting(contact_id: int) -> None:
    q("UPDATE §.contacts SET prospect_requested_at = NULL WHERE id = %s", (contact_id,))


def contacts_to_prospect(limit: int = 5) -> List[Dict[str, Any]]:
    """Contacts ajoutés à prospecter : pas d'opposition, aucune proposition depuis la demande,
    aucune conversation (commande) déjà ouverte."""
    return q("""SELECT c.* FROM §.contacts c
                WHERE c.prospect_requested_at IS NOT NULL AND NOT c.opt_out
                AND NOT EXISTS (SELECT 1 FROM §.messages m WHERE m.contact_id = c.id AND m.kind = 'outreach'
                                AND m.created_at >= c.prospect_requested_at)
                AND NOT EXISTS (SELECT 1 FROM §.orders o WHERE o.contact_id = c.id
                                AND o.status NOT IN ('CLOSED', 'CANCELLED'))
                ORDER BY c.prospect_requested_at LIMIT %s""", (limit,))


def set_opt_out(email: str) -> None:
    q("UPDATE §.contacts SET opt_out = true, opt_out_at = now() WHERE email = lower(%s)", (email,))


# ── messages ─────────────────────────────────────────────────────────────────

def store_inbound(m: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Enregistre un e-mail reçu ; ignore un doublon (même Message-ID)."""
    return q("""INSERT INTO §.messages (direction, status, mailbox_uid, message_id, in_reply_to, from_addr,
                to_addr, subject, body, received_at)
                VALUES ('in', 'new', %s, %s, %s, lower(%s), %s, %s, %s, %s)
                ON CONFLICT (message_id) DO NOTHING RETURNING *""",
             (m.get("uid"), m["message_id"], m.get("in_reply_to"), m["from"], m.get("to"), m.get("subject"),
              m.get("body"), m.get("date")), one=True)


def add_outbound(to: str, subject: str, body: str, kind: str, status: str, agent: str, decision: str,
                 reason: str, contact_id: Optional[int] = None, in_reply_to: Optional[str] = None,
                 order_id: Optional[int] = None, ledger_action_id: Optional[str] = None,
                 attachments: Optional[List[str]] = None) -> Dict[str, Any]:
    return q("""INSERT INTO §.messages (direction, status, to_addr, subject, body, kind, agent, decision, reason,
                contact_id, in_reply_to, order_id, ledger_action_id, next_try_at, attachments)
                VALUES ('out', %s, lower(%s), %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, now(), %s::jsonb) RETURNING *""",
             (status, to, subject, body, kind, agent, decision, reason, contact_id, in_reply_to, order_id,
              ledger_action_id, json.dumps([str(a) for a in (attachments or [])])), one=True)


def due_outbound(limit: int = 10) -> List[Dict[str, Any]]:
    return q("""SELECT * FROM §.messages WHERE direction = 'out' AND status = 'queued'
                AND (next_try_at IS NULL OR next_try_at <= now()) ORDER BY id LIMIT %s""", (limit,))


def mark_sent(mid: int, message_id: str) -> None:
    q("UPDATE §.messages SET status = 'sent', sent_at = now(), message_id = %s, error = NULL WHERE id = %s",
      (message_id, mid))


def mark_retry(mid: int, error: str, max_attempts: int = 8) -> None:
    """Échec réseau : nouvel essai plus tard (1, 2, 4… minutes), échec définitif après max_attempts."""
    row = q("SELECT attempts FROM §.messages WHERE id = %s", (mid,), one=True) or {"attempts": 0}
    n = row["attempts"] + 1
    status = "failed" if n >= max_attempts else "queued"
    q("""UPDATE §.messages SET attempts = %s, error = %s, status = %s,
         next_try_at = now() + (%s || ' minutes')::interval WHERE id = %s""",
      (n, error[:500], status, str(min(2 ** (n - 1), 60)), mid))


# ── tâches réseau ─────────────────────────────────────────────────────────────

def network_status() -> Dict[str, Any]:
    return q("SELECT value FROM §.settings WHERE key = 'network'", one=True) or {"value": {}}


def set_setting(key: str, value: Any) -> None:
    q("""INSERT INTO §.settings (key, value) VALUES (%s, %s::jsonb)
         ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value""", (key, json.dumps(value, default=str)))


def get_setting(key: str, default: Any = None) -> Any:
    row = q("SELECT value FROM §.settings WHERE key = %s", (key,), one=True)
    return row["value"] if row else default


if __name__ == "__main__":     # python -m app.autocorp.db  -> crée le schéma et affiche les tables
    init_schema()
    tables = q("SELECT table_name FROM information_schema.tables WHERE table_schema = %s ORDER BY 1", (SCHEMA,))
    print(f"base {q('SELECT current_database() AS d', one=True)['d']}, schéma {SCHEMA} :",
          ", ".join(t["table_name"] for t in tables))
