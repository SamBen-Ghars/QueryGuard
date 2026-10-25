# QueryGuard

**Ask your business database questions in plain language — and only get answers from the tables you're allowed to see.**

QueryGuard is a self-hosted AI chatbot (FastAPI + PostgreSQL) that turns natural-language questions into SQL, runs them against your PostgreSQL database, and answers in plain language. Every question goes through a role-based access-control layer before and after the SQL is generated, so a user can never read a table their role is denied.

It is compatible with Odoo PostgreSQL databases (it ships with table aliases for common Odoo models such as `sale_order`, `account_move`, `res_partner`, `stock_picking`), but works with any PostgreSQL schema.

---

## Features

- **Natural language → SQL** — the user asks *"How many orders this month?"* (French and English keywords supported); QueryGuard finds the relevant tables in the schema, asks the LLM for a read-only `SELECT`, executes it and rephrases the result.
- **Per-table access control** — admins define which roles are denied which tables, and which tables/fields are sensitive. Denied queries are refused with a clear message and logged.
- **Configurable AI provider, local or API** — switch the active model from the admin dashboard, no restart:
  - **Local**: [Ollama](https://ollama.com) (Llama, Mistral, Qwen, DeepSeek, Phi, Gemma…), with one-click model download from the dashboard
  - **API**: OpenAI (or any OpenAI-compatible endpoint), Anthropic, Google Gemini, Groq, Mistral
- **Admin dashboard** — users and roles, AI providers, security rules, sensitive fields, interaction logs and usage stats.
- **Audit trail** — every question, generated SQL, answer and refusal is stored in the application database.

---

## Architecture

```mermaid
flowchart LR
    U[User browser] -->|JWT cookie| API[FastAPI app]
    API --> AUTH[Auth service<br/>bcrypt + JWT]
    API --> AI[AI service]
    AI --> SEC1[1 · Pre-check<br/>role & sensitive topics]
    SEC1 --> LLM[LLM provider<br/>Ollama / OpenAI / Anthropic /<br/>Gemini / Groq / Mistral]
    LLM --> SEC2[2 · SQL check<br/>SELECT only, denied tables]
    SEC2 --> BIZ[(Business DB<br/>e.g. Odoo, read-only tx)]
    BIZ --> LLM2[LLM rephrases result]
    API --> APPDB[(App DB<br/>users, rules, providers, logs)]
```

Two PostgreSQL databases are involved:

| Database | Purpose | Env prefix |
|---|---|---|
| **Business DB** | The data users ask questions about (e.g. an Odoo database). Only read. | `ODOO_DB_*` |
| **App DB** | QueryGuard's own data: users, AI providers, security rules, sensitive fields, interaction logs. Tables are created automatically on first start. | `DB_*` |

```
.
└── Ia_Agent_app/
    ├── app/
    │   ├── api/                 # Routes: web pages, auth, chat API, admin API
    │   ├── core/                # FastAPI dependencies (current user)
    │   ├── models/schemas.py    # Pydantic models, self-signup roles
    │   ├── services/
    │   │   ├── ai_service.py          # NL → SQL pipeline
    │   │   ├── ai_provider_service.py # Multi-provider LLM client + Ollama management
    │   │   ├── security.py            # Access-control checks
    │   │   ├── db_service.py          # Business DB (schema discovery, read-only execution)
    │   │   ├── app_db_service.py      # App DB (users, rules, providers, logs)
    │   │   └── auth_service.py        # Password hashing, JWT
    │   ├── static/ · templates/ # Chat UI and admin dashboard
    │   └── main.py              # FastAPI entry point
    ├── config/app_config.py
    ├── create_db.py             # Creates the App DB
    ├── create_admin.py          # Creates the first admin account
    ├── Dockerfile · docker-compose.yml
    └── .env.example
```

---

## Installation (local)

Requirements: Python 3.10+, PostgreSQL 14+.

```bash
git clone https://github.com/<your-username>/QueryGuard.git
cd QueryGuard/Ia_Agent_app

python -m venv venv
# Windows: venv\Scripts\activate    Linux/macOS: source venv/bin/activate

python -m pip install -r requirements.txt
python -m spacy download fr_core_news_md

cp .env.example .env        # then edit .env (see below)

python create_db.py         # creates the App DB
python create_admin.py      # creates the first admin (reads ADMIN_* from .env or prompts)

python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open <http://127.0.0.1:8000/login>. Admins land on the dashboard (`/admin`), other users on the chat (`/chat`).

Then, in the dashboard, go to **AI & Models** to add and activate a provider (or set `GEMINI_API_KEY` in `.env`, used as a fallback when no provider is active).

---

## Configuration (`.env`)

Copy `.env.example` to `.env`. **Never commit `.env`** — it is already in `.gitignore` and `.dockerignore`.

| Variable | Required | Description |
|---|---|---|
| `ENVIRONMENT` | | `dev` (debug on), `prod` or `test` |
| `ODOO_DB_HOST` / `ODOO_DB_PORT` / `ODOO_DB_NAME` | ✅ | Business database to query |
| `ODOO_DB_USER` / `ODOO_DB_PASSWORD` | ✅ | Use a **read-only** PostgreSQL user (see Security) |
| `DB_HOST` / `DB_PORT` / `DB_NAME` / `DB_USER` / `DB_PASSWORD` | ✅ | App database |
| `JWT_SECRET_KEY` | ✅ | Secret used to sign session tokens. The app refuses to start without it. Generate one with `python -c "import secrets; print(secrets.token_hex(32))"` |
| `CORS_ORIGINS` | | Comma-separated origins allowed to call the API cross-origin. Empty (default) = same-origin only |
| `ADMIN_NAME` / `ADMIN_EMAIL` / `ADMIN_PASSWORD` | | Used by `create_admin.py`; prompted interactively if empty |
| `GEMINI_API_KEY` | | Fallback provider when none is active in the dashboard |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GROQ_API_KEY`, `MISTRAL_API_KEY` | | Optional, used when a provider of that type has no key set in the dashboard |
| `OLLAMA_BASE_URL` | | Ollama endpoint, default `http://localhost:11434` |
| `HOST` / `PORT` | | Server bind address and port |

---

## Running with Docker

```bash
cd Ia_Agent_app
cp .env.example .env              # set DB_PASSWORD, ODOO_DB_*, JWT_SECRET_KEY at least
docker compose up -d --build

# create the first admin inside the container
docker compose exec queryguard python create_admin.py
```

This starts the app on port `8000` and a PostgreSQL container for the **App DB**. The **business database is not started by Compose**: point `ODOO_DB_HOST` to your existing Odoo/PostgreSQL server.

To run a local Ollama model in Docker as well:

```bash
docker compose --profile ollama up -d
```

---

## Security

QueryGuard assumes the LLM is **untrusted**: whatever SQL it generates is checked before it reaches the database. Access is enforced in several independent layers.

**1. Authentication**
- Passwords are hashed with bcrypt; sessions are JWTs signed with `JWT_SECRET_KEY`, stored in an `HttpOnly` cookie and valid 30 minutes.
- On every request the user's role and status are re-read from the database, so a role change or deactivation applies immediately.
- Self-registration can only pick the `worker`, `manager` or `guest` role. `admin` (or any custom role) can only be granted by an administrator.
- All `/api/admin/*` endpoints require an admin account.

**2. Pre-question check** (before any SQL is generated)
- `guest` users cannot query the database at all; a role with a `*` deny rule is blocked the same way.
- Questions about a **sensitive topic** (tables/fields registered in *Sensitive fields*, e.g. payslips, wages, bank accounts) are refused unless the role is in that entry's `allowed_roles`, or the entry allows self-access and the user explicitly asks about their own data ("my salary…").

**3. SQL check** (after generation, before execution)
- Only a single statement starting with `SELECT` is accepted; for non-admins, any `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER` or `TRUNCATE` keyword causes a refusal.
- Every table referenced in the query is extracted — including schema-qualified (`public.account_move`), quoted (`"account_move"`) and comma-joined tables — and compared with the role's **deny rules**. Any match → the query is refused with an *access denied to table `account_move`* message and nothing is executed.
- Queries touching a sensitive table the role is not allowed to see must be filtered on the current user's identity, otherwise they are refused.

**4. Execution**
- Queries run in a **read-only PostgreSQL transaction**: even if a write slipped through, the database itself rejects it.
- Every interaction — including refusals and their reason — is logged and visible in the dashboard.

**Configuring access**: in the dashboard, *Security rules* map a role to a table it is denied (`worker → account_move`, `guest → *`…), and *Sensitive fields* mark tables/columns restricted to some roles. Default rules are inserted on first start.

> **Recommended hardening.** Access rules are a deny-list: a table that no rule mentions is readable by every non-guest role. For defense in depth, connect to the business database with a dedicated PostgreSQL user that only has `SELECT` on the tables QueryGuard should ever expose (`GRANT SELECT ON ... TO queryguard_ro`). The application rules then act on top of database-level permissions.

---

## License

No license has been chosen yet — all rights reserved by the author until one is added.
