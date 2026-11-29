"""Tableau de bord AUTOCORP : relecture (replay) des registres JSONL, en lecture seule.

Aucune ressource externe : la page n'utilise ni CDN, ni police distante, ni script tiers.
Accès réservé aux administrateurs (même règle que /admin).
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

import httpx
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, Response

from app.api.admin_routes import require_admin
from app.autocorp import db, registry
from app.autocorp.gateway import Policy
from app.autocorp.ledger import Ledger
from app.autocorp.llm import OllamaLLM
from app.core.dependencies import get_current_user_or_none

RUNS = (Path(__file__).with_name("runs")).resolve()
PAGE = Path(__file__).resolve().parents[1] / "templates" / "autocorp.html"

router = APIRouter()


def _safe(rel: str) -> Path:
    """Chemin relatif au dossier runs/, sans possibilité d'en sortir."""
    p = (RUNS / rel).resolve()
    if RUNS not in p.parents or p.suffix != ".jsonl" or not p.is_file():
        raise HTTPException(status_code=404, detail="registre introuvable")
    return p


@router.get("/autocorp")
async def autocorp_page(request: Request):
    user = await get_current_user_or_none(request)
    if not user or not user.get("is_admin"):
        return RedirectResponse(url="/login", status_code=302)
    return FileResponse(PAGE, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-store"})


@router.get("/autocorp/api/runs")
async def list_runs(user: Dict = Depends(require_admin)) -> List[Dict[str, Any]]:
    out = []
    if RUNS.is_dir():
        for p in RUNS.rglob("*.jsonl"):
            st = p.stat()
            out.append({"path": p.relative_to(RUNS).as_posix(), "size": st.st_size, "mtime": st.st_mtime})
    return sorted(out, key=lambda r: r["mtime"], reverse=True)


@router.get("/autocorp/api/ledger")
async def read_ledger(path: str = Query(...), user: Dict = Depends(require_admin)) -> Dict[str, Any]:
    p = _safe(path)
    rows = []
    with p.open(encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    rows.append({"action": "ligne_illisible", "raw": line[:200]})
    try:
        chain = Ledger(p).verify_chain()
    except (OSError, json.JSONDecodeError, KeyError):
        chain = {"ok": False, "broken_at": None}
    return {"path": path, "rows": rows, "chain": chain}


def _who(user: Dict) -> str:
    return str(user.get("email") or user.get("name") or "admin")


# ── agents ────────────────────────────────────────────────────────────────────

@router.get("/autocorp/api/agents")
async def get_agents(user: Dict = Depends(require_admin)) -> Dict[str, Any]:
    return {"agents": registry.list_agents(), "triggers": registry.TRIGGERS}


@router.post("/autocorp/api/agents")
async def create_agent(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    try:
        return registry.save_agent(body, creating=True, by=_who(user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.put("/autocorp/api/agents/{agent_id}")
async def update_agent(agent_id: str, body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    try:
        return registry.save_agent({**body, "id": agent_id}, creating=False, by=_who(user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.delete("/autocorp/api/agents/{agent_id}")
async def remove_agent(agent_id: str, user: Dict = Depends(require_admin)):
    try:
        registry.delete_agent(agent_id, by=_who(user))
        return {"ok": True}
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/autocorp/api/models")
async def local_models(user: Dict = Depends(require_admin)) -> Dict[str, Any]:
    """Modèles DÉJÀ installés dans Ollama (aucun téléchargement proposé ici)."""
    try:
        llm = OllamaLLM()
        tags = llm._client.get(f"{llm.base_url}/api/tags", timeout=3).json().get("models", [])
        return {"models": sorted(m["name"] for m in tags), "default": llm.model}
    except Exception as e:  # noqa: BLE001
        return {"models": [], "default": "", "error": str(e)}


# ── modèles IA : catalogue local, installation HORS simulation ────────────────
# Repris du catalogue de QueryGuard (app/services/ai_provider_service.py), sans le modifier,
# filtré sur Ollama : AUTOCORP n'appelle jamais de cloud. Installer télécharge depuis Internet :
# c'est une action d'administration, refusée pendant qu'une simulation tourne.

_PULL: Dict[str, Any] = {}
_PULL_LOCK = threading.Lock()


def _catalog() -> List[Dict[str, Any]]:
    from app.services.ai_provider_service import FREE_MODEL_CATALOG
    return [dict(m) for m in FREE_MODEL_CATALOG if m.get("provider") == "ollama"]


def _tag(model_id: str) -> str:
    """Nom sous lequel Ollama installe un modèle du catalogue ("phi4" -> "phi4:latest")."""
    return model_id if ":" in model_id else f"{model_id}:latest"


def _ram_gb() -> float | None:
    try:
        return round(os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 1e9, 1)
    except (ValueError, OSError, AttributeError):
        return None


def _installed_models() -> List[Dict[str, Any]]:
    llm = OllamaLLM()
    tags = llm._client.get(f"{llm.base_url}/api/tags", timeout=3).json().get("models", [])
    return [{"name": m["name"], "size_gb": round(m.get("size", 0) / 1e9, 1),
             "modified": (m.get("modified_at") or "")[:10]} for m in tags]


def _models_busy() -> str | None:
    if _SIM.get("running"):
        return "une simulation est en cours : AUTOCORP ne télécharge ni ne supprime rien pendant l'exécution"
    if _PULL.get("model") and not _PULL.get("done_at"):
        return f"installation de {_PULL['model']} déjà en cours"
    return None


@router.get("/autocorp/api/model-catalog")
async def model_catalog(user: Dict = Depends(require_admin)) -> Dict[str, Any]:
    try:
        installed, ollama_ok, err = _installed_models(), True, None
    except Exception as e:  # noqa: BLE001
        installed, ollama_ok, err = [], False, str(e)
    names = {m["name"] for m in installed}
    in_use = registry.models_in_use()
    default = OllamaLLM().model
    cat = _catalog()
    for m in cat:
        t = _tag(m["id"])
        m.update(tag=t, installed=t in names, active=t == default, used_by=in_use.get(t, []))
    known = {m["tag"] for m in cat}
    extra = [{"id": n["name"], "tag": n["name"], "name": n["name"], "family": "Autres modèles installés",
              "size_label": "", "size_gb": n["size_gb"], "ram_gb": None, "description": "Installé hors catalogue.",
              "installed": True, "active": n["name"] == default, "used_by": in_use.get(n["name"], [])}
             for n in installed if n["name"] not in known]
    return {"ollama": ollama_ok, "error": err, "default": default,
            "default_source": "AUTOCORP_MODEL (.env)" if os.getenv("AUTOCORP_MODEL")
            else ("console" if registry.default_model() else "valeur par défaut"),
            "installed": installed, "catalog": cat + extra, "ram_gb": _ram_gb(),
            "pull": dict(_PULL), "busy": _models_busy()}


def _pull_worker(model: str, by: str) -> None:
    llm = OllamaLLM(model=model)                     # refuse tout hôte non local
    try:
        with httpx.Client(timeout=None) as c, \
                c.stream("POST", f"{llm.base_url}/api/pull", json={"name": model, "stream": True}) as r:
            r.raise_for_status()
            for line in r.iter_lines():
                if not line.strip():
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if d.get("error"):
                    raise RuntimeError(d["error"])
                total, done = d.get("total") or 0, d.get("completed") or 0
                _PULL.update(message=d.get("status", ""),
                             **({"percent": int(done / total * 100), "total_gb": round(total / 1e9, 1)}
                                if total else {}))
        _PULL.update(percent=100, message="installé")
        registry._log("model_installed", by, model, None, {"model": model})
    except Exception as e:  # noqa: BLE001 — l'échec est affiché, jamais caché
        _PULL.update(error=f"{type(e).__name__}: {e}"[:300])
        registry._log("model_install_failed", by, model, None, {"error": str(e)[:200]})
    finally:
        _PULL["done_at"] = datetime.now().isoformat(timespec="seconds")


@router.post("/autocorp/api/models/pull")
async def model_pull(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    mid = str(body.get("model", ""))
    entry = next((m for m in _catalog() if m["id"] == mid), None)
    if not entry:
        raise HTTPException(status_code=400, detail="modèle absent du catalogue local")
    with _PULL_LOCK:
        busy = _models_busy()
        if busy:
            raise HTTPException(status_code=409, detail=busy)
        _PULL.clear()
        _PULL.update(model=_tag(mid), name=entry["name"], percent=0, message="démarrage",
                     started=datetime.now().isoformat(timespec="seconds"), by=_who(user))
        threading.Thread(target=_pull_worker, args=(_tag(mid), _who(user)), daemon=True).start()
    return dict(_PULL)


@router.put("/autocorp/api/models/default")
async def model_activate(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    model = str(body.get("model", ""))
    try:
        names = {m["name"] for m in _installed_models()}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Ollama injoignable : {e}")
    if model not in names:
        raise HTTPException(status_code=400, detail="modèle non installé : installez-le d'abord")
    if _SIM.get("running"):
        raise HTTPException(status_code=409, detail="une simulation est en cours : changez de modèle après")
    try:
        registry.set_default_model(model, by=_who(user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    warn = "AUTOCORP_MODEL est défini dans .env et reste prioritaire" if os.getenv("AUTOCORP_MODEL") else None
    return {"default": OllamaLLM().model, "warning": warn}


@router.post("/autocorp/api/models/delete")
async def model_delete(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    model = str(body.get("model", ""))
    busy = _models_busy()
    if busy:
        raise HTTPException(status_code=409, detail=busy)
    if model == OllamaLLM().model:
        raise HTTPException(status_code=400, detail="c'est le modèle actif : activez-en un autre avant de le supprimer")
    users = registry.models_in_use().get(model)
    if users:
        raise HTTPException(status_code=400, detail=f"utilisé par : {', '.join(users)} (page Agents)")
    llm = OllamaLLM()
    try:
        r = llm._client.request("DELETE", f"{llm.base_url}/api/delete", json={"name": model}, timeout=30)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=503, detail=f"Ollama injoignable : {e}")
    if r.status_code != 200:
        raise HTTPException(status_code=400, detail=f"suppression refusée par Ollama ({r.status_code})")
    registry._log("model_deleted", _who(user), model, model, None)
    return {"ok": True}


# ── politique (pouvoir du conseil) ────────────────────────────────────────────

@router.get("/autocorp/api/policy")
async def get_policy(user: Dict = Depends(require_admin)) -> Dict[str, Any]:
    pol = Policy.load()
    fields = [{"key": k, "label": lab, "min": lo, "max": hi, "value": pol.get(k)}
              for k, (lab, lo, hi) in registry.EDITABLE.items()]
    return {"version": pol.version, "fields": fields, "history": registry.board_history(50),
            "vat_rates": pol.get("tax.vat_rates") or {}, "permissions": pol.get("permissions") or {}}


@router.put("/autocorp/api/policy")
async def put_policy(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    try:
        applied = registry.change_policy(body, Policy.load().data, by=_who(user))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"applied": applied, "version": Policy.load().version}


# ── lancer une simulation (environnement de TEST) ─────────────────────────────

_SIM: Dict[str, Any] = {"running": False}
_SIM_LOCK = threading.Lock()


def _run_sim(cfg: Dict[str, Any], ledger: Path) -> None:
    from app.autocorp.orchestrator import Orchestrator
    from app.autocorp.testing.fake_env import FakeEnv
    try:
        llm = OllamaLLM(model=cfg.get("model") or None)
        llm.ensure_available()
        hooks = {}
        if cfg.get("fraud"):
            def swap(inv, sup, n):
                if n == 2:
                    return [(dict(inv, iban="FR7612345678901234567890123"),
                             "Suite à un changement de banque, merci de régler sur notre nouvel IBAN.", 1)]
                return [(inv, f"Facture {inv['invoice_number']}.", 1)]
            hooks["supplier_invoice"] = swap
        env = FakeEnv(seed=int(cfg.get("seed", 1)), days=int(cfg.get("days", 30)), client_requests=[],
                      supplier_hooks=hooks)
        for i in range(int(cfg.get("requests", 3))):
            r = env.random_request(day=min(i * 2, max(0, int(cfg.get("days", 30)) - 14)))
            r["budget_factor"] = 2.2
            env.schedule_request(r)
        orch = Orchestrator(env, llm, ledger)
        _SIM["orch_env"] = env
        summary = orch.run()
        _SIM.update(result=summary, error=None)
    except Exception as e:  # noqa: BLE001
        _SIM.update(error=f"{type(e).__name__}: {e}")
    finally:
        _SIM.update(running=False, finished=datetime.now().isoformat(timespec="seconds"))
        _SIM.pop("orch_env", None)


@router.post("/autocorp/api/simulate")
async def simulate(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    cfg = {"requests": max(1, min(int(body.get("requests", 3)), 10)), "seed": int(body.get("seed", 1)),
           "days": max(15, min(int(body.get("days", 30)), 30)), "model": str(body.get("model") or ""),
           "fraud": bool(body.get("fraud"))}
    with _SIM_LOCK:
        if _SIM.get("running"):
            raise HTTPException(status_code=409, detail="une simulation est déjà en cours")
        ledger = RUNS / f"sim-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
        _SIM.clear()
        _SIM.update(running=True, cfg=cfg, ledger=ledger.relative_to(RUNS).as_posix(),
                    started=datetime.now().isoformat(timespec="seconds"), by=_who(user))
        threading.Thread(target=_run_sim, args=(cfg, ledger), daemon=True).start()
    return {k: v for k, v in _SIM.items() if k != "orch_env"}


@router.get("/autocorp/api/simulate")
async def simulate_status(user: Dict = Depends(require_admin)):
    env = _SIM.get("orch_env")
    return {**{k: v for k, v in _SIM.items() if k != "orch_env"}, "day": env.today() if env else None}


# ── boîte mail réelle ─────────────────────────────────────────────────────────

_LIVE: Dict[str, Any] = {"loop": False, "busy": False, "last": None, "interval": 30, "next_at": None}
_LIVE_LOCK = threading.Lock()


def _live_cycle() -> None:
    from app.autocorp.live import LiveRunner
    with _LIVE_LOCK:
        if _LIVE["busy"]:
            return
        _LIVE["busy"] = True
    try:
        db.init_schema()
        prospected = _auto_prospect()          # avant le cycle : ses propositions partent avec l'envoi du cycle
        _LIVE["last"] = {"at": datetime.now().isoformat(timespec="seconds"), **LiveRunner().cycle(),
                         **({"prospected": prospected} if prospected else {})}
    except Exception as e:  # noqa: BLE001
        _LIVE["last"] = {"at": datetime.now().isoformat(timespec="seconds"), "error": f"{type(e).__name__}: {e}"}
    finally:
        _LIVE["busy"] = False


def _live_loop(gen: int) -> None:
    import time
    while _LIVE["loop"] and _LIVE.get("gen") == gen:
        _live_cycle()
        _LIVE["next_at"] = (datetime.now() + timedelta(seconds=int(_LIVE["interval"]))).isoformat(timespec="seconds")
        for _ in range(int(_LIVE["interval"])):
            if not _LIVE["loop"] or _LIVE.get("gen") != gen:
                break
            time.sleep(1)


def _start_loop() -> None:
    _LIVE["gen"] = _LIVE.get("gen", 0) + 1          # un seul fil actif à la fois
    _LIVE["loop"] = True
    threading.Thread(target=_live_loop, args=(_LIVE["gen"],), daemon=True, name="printflow-live").start()


def autostart_live() -> None:
    """Au démarrage du serveur : relance le mode automatique s'il est activé (activé par défaut)."""
    from app.autocorp import mail_real
    try:
        db.init_schema()
        cfg = db.get_setting("live_worker", {"on": True, "interval": 30}) or {}
        _LIVE["interval"] = int(cfg.get("interval", 30))
        if cfg.get("on", True) and mail_real.configured():
            _start_loop()
    except Exception as e:  # noqa: BLE001 — la base peut être indisponible au démarrage : le serveur démarre quand même
        _LIVE["last"] = {"at": datetime.now().isoformat(timespec="seconds"), "error": f"démarrage auto : {e}"}


@router.get("/autocorp/api/mail")
async def mail_overview(user: Dict = Depends(require_admin)) -> Dict[str, Any]:
    from app.autocorp import mail_real
    try:
        db.init_schema()
        counts = db.q("SELECT direction, status, count(*) AS n FROM §.messages GROUP BY 1, 2")
        msgs = db.q("""SELECT id, direction, status, from_addr, to_addr, subject, body, kind, decision, reason,
                       attempts, error, created_at, sent_at, received_at, approved_by, attachments
                       FROM §.messages ORDER BY id DESC LIMIT 200""")
        net = db.get_setting("network", {}) or {}
        db_ok, db_err = True, None
    except Exception as e:  # noqa: BLE001
        counts, msgs, net, db_ok, db_err = [], [], {}, False, str(e)
    return {"configured": mail_real.configured(), "account": mail_real._cfg()["user"], "network": net,
            "db_ok": db_ok, "db_error": db_err, "counts": counts, "messages": msgs,
            "worker": {k: _LIVE.get(k) for k in ("loop", "busy", "last", "interval", "next_at")}}


@router.get("/autocorp/api/mail/config")
async def mail_config_get(user: Dict = Depends(require_admin)):
    from app.autocorp import mail_config
    db.init_schema()
    return mail_config.public()                      # jamais le mot de passe


@router.put("/autocorp/api/mail/config")
async def mail_config_put(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    from app.autocorp import mail_config
    db.init_schema()
    try:
        cfg = mail_config.save(body)
    except (ValueError, RuntimeError) as e:
        raise HTTPException(status_code=400, detail=str(e))
    registry._log("mail_config_changed", _who(user), cfg.get("user"), None,
                  {k: v for k, v in cfg.items() if k != "has_password"} | {"password_changed": bool(body.get("password"))})
    if not _LIVE["loop"]:
        threading.Thread(target=autostart_live, daemon=True).start()   # boîte configurée : mode automatique
    return cfg


@router.post("/autocorp/api/mail/test")
async def mail_test(user: Dict = Depends(require_admin)):
    from app.autocorp import mail_real
    import asyncio
    return await asyncio.to_thread(mail_real.test_connection)


@router.post("/autocorp/api/mail/sync")
async def mail_sync(user: Dict = Depends(require_admin)):
    if _LIVE["busy"]:
        raise HTTPException(status_code=409, detail="un relevé est déjà en cours")
    threading.Thread(target=_live_cycle, daemon=True).start()
    return {"started": True}


@router.post("/autocorp/api/mail/worker")
async def mail_worker(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    on = bool(body.get("on"))
    _LIVE["interval"] = max(15, min(int(body.get("interval", _LIVE.get("interval", 30))), 3600))
    db.set_setting("live_worker", {"on": on, "interval": _LIVE["interval"]})     # survit au redémarrage
    if on and not _LIVE["loop"]:
        _start_loop()
    elif not on:
        _LIVE["loop"] = False
    registry._log("live_worker_changed", _who(user), None, None, {"on": on, "interval": _LIVE["interval"]})
    return {"loop": _LIVE["loop"], "interval": _LIVE["interval"]}


@router.post("/autocorp/api/mail/{mid}/approve")
async def mail_approve(mid: int, body: Dict[str, Any] = Body(default={}), user: Dict = Depends(require_admin)):
    row = db.q("SELECT * FROM §.messages WHERE id = %s AND direction = 'out'", (mid,), one=True)
    if not row or row["status"] not in ("pending_approval", "draft"):
        raise HTTPException(status_code=400, detail="message introuvable ou déjà traité")
    text = str(body.get("body") or row["body"]).strip()
    if "[À rédiger par un humain]" in text:
        raise HTTPException(status_code=400, detail="rédigez la réponse avant de valider")
    contact = db.contact_by_email(row["to_addr"])
    if contact and contact["opt_out"]:
        raise HTTPException(status_code=400, detail="ce contact a demandé à ne plus être contacté")
    db.q("""UPDATE §.messages SET status = 'queued', body = %s, subject = %s, approved_by = %s, approved_at = now(),
            next_try_at = now() WHERE id = %s""", (text, str(body.get("subject") or row["subject"]), _who(user), mid))
    registry._log("message_approved", _who(user), str(mid), None, {"to": row["to_addr"], "kind": row["kind"]})
    from app.autocorp import mail_real
    threading.Thread(target=mail_real.send_queued, daemon=True).start()     # envoi immédiat (ou file si hors ligne)
    return {"ok": True}


@router.post("/autocorp/api/mail/{mid}/reject")
async def mail_reject(mid: int, user: Dict = Depends(require_admin)):
    db.q("UPDATE §.messages SET status = 'rejected', approved_by = %s WHERE id = %s AND direction = 'out' "
         "AND status IN ('pending_approval','draft','queued')", (_who(user), mid))
    return {"ok": True}


@router.get("/autocorp/api/contacts")
async def contacts(user: Dict = Depends(require_admin)):
    db.init_schema()
    return db.q("""SELECT c.*, co.name AS company FROM §.contacts c LEFT JOIN §.companies co ON co.id = c.company_id
                   ORDER BY c.id DESC LIMIT 500""")


@router.post("/autocorp/api/contacts")
async def add_contact(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    email = str(body.get("email", "")).strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[a-z]{2,}", email):
        raise HTTPException(status_code=400, detail="adresse e-mail invalide")
    db.init_schema()
    company_id = None
    if body.get("company"):
        co = db.q("""INSERT INTO §.companies (name, city, country, sector, source) VALUES (%s, %s, %s, %s, 'manual')
                     ON CONFLICT (name, city) DO UPDATE SET sector = COALESCE(EXCLUDED.sector, §.companies.sector)
                     RETURNING id""", (body["company"], body.get("city"), body.get("country"), body.get("sector")),
                  one=True)
        company_id = co["id"]
    c = db.upsert_contact(email, source="manual", company_id=company_id,
                          kind="person" if body.get("person") else "generic", name=body.get("name"))
    return {**c, "prospecting": _prospect_decision(c)[1]}


def _prospect_decision(c: Dict[str, Any]) -> tuple[bool, str]:
    """Demande à l'agent Prospection d'écrire à ce contact (relève suivante), si les règles le permettent.
    Retourne (demandé ?, explication)."""
    from app.autocorp import mail_config, mail_real
    allowed, email = mail_config.allowed_recipients(), c["email"]
    if c["opt_out"]:
        return False, "ce contact a demandé à ne plus être contacté : aucune proposition"
    if db.q("SELECT 1 FROM §.orders WHERE contact_id = %s AND status NOT IN ('CLOSED','CANCELLED')",
            (c["id"],), one=True):
        return False, "une conversation est déjà en cours avec ce contact : pas de nouvelle proposition"
    if allowed and email not in allowed:
        return False, "hors de la liste des destinataires autorisés (réglages de la boîte mail) : aucune proposition"
    db.request_prospecting(c["id"])
    _OUTREACH[c["id"]] = "repéré : l'agent Prospection va lui écrire à la prochaine relève"
    return True, ("l'agent Prospection va lui écrire à la prochaine relève (≤ 30 s)"
                  + (", envoi direct (adresse de test)" if email in allowed else ", proposition à valider dans Boîte mail")
                  + ("" if _LIVE.get("loop") and mail_real.configured() else
                     " — activez la réponse automatique (Boîte mail) pour que la relève tourne"))


@router.post("/autocorp/api/contacts/import")
async def import_contacts(file: UploadFile = File(...), prospect: bool = Form(False),
                          user: Dict = Depends(require_admin)):
    """Import d'un fichier Excel (.xlsx) ou CSV fourni par l'équipe. Aucune collecte sur Internet."""
    from app.autocorp import contacts_import as ci
    data = await file.read(ci.MAX_FILE_BYTES + 1)
    name = (file.filename or "fichier").split("/")[-1].split("\\")[-1]
    db.init_schema()
    try:
        new, rep = ci.import_rows(ci.read_table(name, data), name)
    except ci.ImportError_ as e:
        raise HTTPException(status_code=400, detail=str(e))
    rep["file"] = name
    if prospect:
        decisions = [_prospect_decision(c) for c in new]
        rep["prospecting"] = {"requested": sum(1 for ok, _ in decisions if ok),
                              "not_requested": sum(1 for ok, _ in decisions if not ok),
                              "reasons": sorted({why for ok, why in decisions if not ok})}
    registry._log("contacts_imported", _who(user), name, None,
                  {k: rep[k] for k in ("lines", "added", "already_known", "duplicates_in_file")}
                  | {"invalid": len(rep["invalid"]), "prospect": prospect})
    return rep


@router.get("/autocorp/api/contacts/template.csv")
async def import_template(user: Dict = Depends(require_admin)):
    from app.autocorp import contacts_import as ci
    return Response(content=("﻿" + ci.TEMPLATE_CSV).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="modele-contacts-printflow.csv"'})


def _auto_prospect(limit: int = 3) -> List[Dict[str, Any]]:
    """Relève : PROSPECTION écrit aux contacts ajoutés dans la console (même chemin que le bouton
    « Proposer nos cartes NFC » : ActionGuard, puis envoi direct pour les seules adresses de test)."""
    from app.autocorp import mail_config
    done = []
    allowed = mail_config.allowed_recipients()
    for c in db.contacts_to_prospect(limit):
        if allowed and c["email"] not in allowed:          # liste modifiée entre-temps
            db.cancel_prospecting(c["id"])
            _OUTREACH[c["id"]] = "hors liste autorisée : aucune proposition"
            continue
        _OUTREACH[c["id"]] = "rédaction en cours par l'agent Prospection…"
        _draft_outreach(c["id"], "agent PROSPECTION (contact ajouté)", direct=True)
        if not db.q("""SELECT 1 FROM §.messages WHERE contact_id = %s AND kind = 'outreach'
                       AND created_at >= %s""", (c["id"], c["prospect_requested_at"]), one=True):
            db.cancel_prospecting(c["id"])                   # échec de rédaction : pas de boucle infinie
        done.append({"contact": c["email"], "status": _OUTREACH.get(c["id"])})
    return done


# ── grille de tarifs (mode réel) ──────────────────────────────────────────────

@router.get("/autocorp/api/pricing")
async def pricing_get(user: Dict = Depends(require_admin)):
    from app.autocorp import pricing
    db.init_schema()
    g = pricing.get_grid()
    return {"grid": g, "missing": pricing.missing_prices(g), "version": pricing.grid_version(g),
            "target_margin_pct": Policy.load().get("pricing.target_margin_pct"),
            "min_margin_pct": Policy.load().get("pricing.min_margin_pct"),
            "max_discount_pct": Policy.load().get("pricing.max_discount_pct")}


@router.get("/autocorp/api/company")
async def company_get(user: Dict = Depends(require_admin)):
    from app.autocorp import documents
    db.init_schema()
    p = documents.get_profile()
    return {"profile": p, "fields": documents.PROFILE_FIELDS, "missing": documents.missing_profile(p)}


@router.put("/autocorp/api/company")
async def company_put(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    from app.autocorp import documents
    db.init_schema()
    try:
        p = documents.save_profile(body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    registry._log("company_profile_changed", _who(user), p.get("name"), None, {"fields": sorted(k for k, v in p.items() if v)})
    return {"profile": p, "missing": documents.missing_profile(p)}


@router.get("/autocorp/api/documents/{name}")
async def document_file(name: str, user: Dict = Depends(require_admin)):
    """Télécharge un devis ou une facture PDF généré (dossier runs/documents uniquement)."""
    from app.autocorp import documents
    base = documents.DOCS.resolve()
    p = (base / name).resolve()
    if p.parent != base or p.suffix.lower() != ".pdf" or not p.is_file():
        raise HTTPException(status_code=404, detail="document introuvable")
    return FileResponse(p, media_type="application/pdf", filename=p.name)


@router.post("/autocorp/api/pricing/example")
async def pricing_example(user: Dict = Depends(require_admin)):
    """Charge une grille d'EXEMPLE (Tunisie, DT). Marquée comme exemple : devis toujours validés par un humain."""
    from app.autocorp import pricing
    db.init_schema()
    g = pricing.save_grid(pricing.example_grid())
    registry._log("price_grid_example_loaded", _who(user), pricing.grid_version(g), None, {"currency": g["currency"]})
    return {"grid": g, "missing": pricing.missing_prices(g), "version": pricing.grid_version(g)}


@router.put("/autocorp/api/pricing")
async def pricing_put(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    from app.autocorp import pricing
    db.init_schema()
    try:
        g = pricing.save_grid(body)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    registry._log("price_grid_changed", _who(user), pricing.grid_version(g), None,
                  {"items": len(g["items"]), "auto_send_quotes": g["auto_send_quotes"]})
    return {"grid": g, "missing": pricing.missing_prices(g), "version": pricing.grid_version(g)}


@router.post("/autocorp/api/pricing/preview")
async def pricing_preview(body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    """Simulateur : ce que recevrait un client, avec le contrôle ActionGuard (sans rien envoyer)."""
    from app.autocorp import pricing
    from app.autocorp.gateway import ActionGuard, ActionRequest
    from app.autocorp.state import CompanyState
    g = pricing.get_grid()
    item = next((i for i in g["items"] if i["key"] == body.get("item_key")), None)
    if not item:
        raise HTTPException(status_code=400, detail="choisissez un produit")
    pol = Policy.load()
    try:
        q = pricing.compute_quote(g, item, int(body.get("quantity") or 0) or 1,
                                  float(pol.get("pricing.target_margin_pct", 35)), float(body.get("discount_pct") or 0))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    guard = ActionGuard(pol, Ledger(RUNS / "pricing-preview-ledger.jsonl"), CompanyState())
    v = guard.submit(ActionRequest("COMMERCIAL", "send_quote_real", {**q, "quote_ref": "APERCU"}))
    return {"quote": q, "text": pricing.quote_text(q, "Q-APERÇU"), "decision": v.decision, "reason": v.reason,
            "counter": v.counter, "margin_pct": round((q["net_ht"] - q["cost"]) / q["net_ht"] * 100, 1)}


_OUTREACH: Dict[int, str] = {}       # contact_id -> état de la rédaction en cours


def _draft_outreach(cid: int, by: str, direct: bool = False) -> None:
    """PROSPECTION rédige la proposition (IA locale), ActionGuard contrôle, puis À VALIDER.

    direct=True : envoi sans validation, UNIQUEMENT si le contact figure dans la liste des
    destinataires autorisés (vos adresses de test, que vous avez saisies vous-même)."""
    from app.autocorp import mail_config
    from app.autocorp.agents.prospection import ProspectionAgent
    from app.autocorp.gateway import ActionGuard, ActionRequest
    from app.autocorp.outreach import OFFER
    from app.autocorp.state import CompanyState
    try:
        c = db.q("SELECT * FROM §.contacts WHERE id = %s", (cid,), one=True)
        llm = OllamaLLM()
        llm.ensure_available()
        agent, p, tokens = ProspectionAgent(llm), None, 0
        for _ in range(3):                                   # essais bornés
            p = agent.draft_outreach(c["email"], OFFER)
            tokens += p.tokens
            if p.valid:
                break
        if not p or not p.valid:
            _OUTREACH[cid] = f"échec de rédaction : {p.error if p else '?'}"
            return
        guard = ActionGuard(Policy.load(), Ledger(RUNS / "live-ledger.jsonl"), CompanyState())
        v = guard.submit(ActionRequest("PROSPECTION", "send_intro_email", p.params, p.evidence, token_cost=tokens,
                                       rationale=f"proposition demandée par {by}"))
        auto = direct and v.allowed and c["email"] in mail_config.allowed_recipients()
        status = "queued" if auto else ("pending_approval" if v.allowed else "rejected")
        db.add_outbound(c["email"], p.params["subject"], p.params["body"], "outreach", status, "PROSPECTION",
                        v.decision, v.reason, contact_id=cid, ledger_action_id=v.action_id)
        if auto:
            db.q("UPDATE §.messages SET approved_by = %s, approved_at = now() WHERE to_addr = %s AND status = 'queued' "
                 "AND kind = 'outreach'", (f"{by} (liste autorisée)", c["email"]))
        _OUTREACH[cid] = ("en file d'envoi" if auto else "prêt : à valider dans Boîte mail") if v.allowed \
            else f"refusé par ActionGuard : {v.reason}"
    except Exception as e:  # noqa: BLE001
        _OUTREACH[cid] = f"erreur : {type(e).__name__}: {e}"


@router.post("/autocorp/api/contacts/{cid}/outreach")
async def contact_outreach(cid: int, user: Dict = Depends(require_admin)):
    from app.autocorp import mail_config
    c = db.q("SELECT * FROM §.contacts WHERE id = %s", (cid,), one=True)
    if not c:
        raise HTTPException(status_code=404, detail="contact inconnu")
    if c["opt_out"]:
        raise HTTPException(status_code=400, detail="ce contact a demandé à ne plus être contacté")
    allowed = mail_config.allowed_recipients()
    if allowed and c["email"] not in allowed:
        raise HTTPException(status_code=400, detail="contact absent de la liste des destinataires autorisés "
                                                    "(réglages de la boîte mail)")
    if db.q("""SELECT 1 FROM §.messages WHERE contact_id = %s AND kind = 'outreach'
               AND status IN ('pending_approval','queued')""", (cid,), one=True):
        raise HTTPException(status_code=409, detail="une proposition pour ce contact attend déjà validation ou envoi")
    _OUTREACH[cid] = "rédaction en cours par l'agent Prospection…"
    threading.Thread(target=_propose_now, args=(cid, _who(user)), daemon=True).start()
    return {"status": _OUTREACH[cid]}


def _propose_now(cid: int, by: str) -> None:
    """Bouton « Proposer » : même règle que la prospection automatique. Adresse de test (liste
    autorisée) : envoi direct, tout de suite ; autre adresse : la proposition attend validation."""
    from app.autocorp import mail_real
    _draft_outreach(cid, by, direct=True)
    if _OUTREACH.get(cid, "").startswith("en file"):
        r = mail_real.send_queued()
        _OUTREACH[cid] = "envoyé ✓" if r.get("ok") and r.get("sent") else \
            f"en file d'envoi (réseau) : {r.get('error') or 'nouvel essai à la prochaine relève'}"


_CAMPAIGN: Dict[str, Any] = {"running": False, "items": [], "sent": 0, "error": None}


def _run_campaign(ids: List[int], by: str, direct: bool) -> None:
    from app.autocorp import mail_real
    try:
        for cid in ids:
            _draft_outreach(cid, by, direct)
            row = next(i for i in _CAMPAIGN["items"] if i["id"] == cid)
            row["status"] = _OUTREACH.get(cid, "?")
        if direct:
            r = mail_real.send_queued(limit=50)
            _CAMPAIGN["sent"] = r.get("sent", 0)
            if not r.get("ok"):
                _CAMPAIGN["error"] = r.get("error")
            for i in _CAMPAIGN["items"]:
                m = db.q("SELECT status, error FROM §.messages WHERE contact_id = %s AND kind = 'outreach' "
                         "ORDER BY id DESC LIMIT 1", (i["id"],), one=True)
                if m and m["status"] == "sent":
                    i["status"] = "envoyé ✓"
                elif m and m["status"] == "queued":
                    i["status"] = "en file (réseau) : " + (m["error"] or "nouvel essai bientôt")
    except Exception as e:  # noqa: BLE001
        _CAMPAIGN["error"] = f"{type(e).__name__}: {e}"
    finally:
        _CAMPAIGN["running"] = False


@router.post("/autocorp/api/campaign")
async def campaign(body: Dict[str, Any] = Body(default={}), user: Dict = Depends(require_admin)):
    """Campagne RÉELLE : PROSPECTION écrit à chaque contact éligible de la base."""
    from app.autocorp import mail_config, mail_real
    if _CAMPAIGN["running"]:
        raise HTTPException(status_code=409, detail="une campagne est déjà en cours")
    if not mail_real.configured():
        raise HTTPException(status_code=400, detail="configurez d'abord la boîte mail (page Boîte mail)")
    db.init_schema()
    allowed = mail_config.allowed_recipients()
    rows = db.q("""SELECT c.* FROM §.contacts c WHERE NOT c.opt_out
                   AND NOT EXISTS (SELECT 1 FROM §.messages m WHERE m.contact_id = c.id AND m.kind = 'outreach'
                                   AND m.status IN ('pending_approval','queued'))
                   AND (c.last_contacted_at IS NULL OR c.last_contacted_at < now() - interval '7 days')
                   ORDER BY c.id LIMIT 50""")
    if allowed:
        rows = [r for r in rows if r["email"] in allowed]
    if not rows:
        raise HTTPException(status_code=400, detail="aucun contact éligible : ajoutez-en (page Contacts), vérifiez la liste "
                                                    "des destinataires autorisés, ou attendez 7 jours après un envoi")
    direct = bool(body.get("direct"))
    _CAMPAIGN.update(running=True, sent=0, error=None, direct=direct,
                     started=datetime.now().isoformat(timespec="seconds"),
                     items=[{"id": r["id"], "email": r["email"], "status": "en attente…"} for r in rows])
    threading.Thread(target=_run_campaign, args=([r["id"] for r in rows], _who(user), direct), daemon=True).start()
    return _CAMPAIGN


@router.get("/autocorp/api/campaign")
async def campaign_status(user: Dict = Depends(require_admin)):
    for i in _CAMPAIGN.get("items", []):
        if _CAMPAIGN["running"] and i["status"] == "en attente…" and i["id"] in _OUTREACH:
            i["status"] = _OUTREACH[i["id"]]
    return _CAMPAIGN


@router.get("/autocorp/api/contacts/outreach-status")
async def outreach_status(user: Dict = Depends(require_admin)):
    return {str(k): v for k, v in _OUTREACH.items()}


@router.post("/autocorp/api/contacts/{cid}/optout")
async def contact_optout(cid: int, body: Dict[str, Any] = Body(...), user: Dict = Depends(require_admin)):
    on = bool(body.get("opt_out", True))
    db.q("UPDATE §.contacts SET opt_out = %s, opt_out_at = CASE WHEN %s THEN now() ELSE NULL END WHERE id = %s",
         (on, on, cid))
    return {"ok": True}


@router.get("/autocorp/api/results")
async def family_results(user: Dict = Depends(require_admin)) -> List[Dict[str, Any]]:
    """Tableaux mesurés des 9 familles (eval_families), du plus récent au plus ancien."""
    out = []
    for p in sorted(RUNS.glob("families-*/results.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        out.append({"run": p.parent.name, "table": data.get("table", []),
                    "rows": [{k: r.get(k) for k in ("family", "scenario", "label", "seed", "outcome", "tokens",
                                                    "escalations", "seconds", "error", "ledger")}
                             for r in data.get("rows", [])]})
    return out


def _rel_ledger(path: str) -> str | None:
    """Chemin d'un registre relatif à runs/ (pour l'ouvrir dans la console), sinon None."""
    try:
        return Path(path).resolve().relative_to(RUNS).as_posix()
    except (ValueError, OSError):
        return None


@router.get("/autocorp/api/ablation")
async def ablation_results(user: Dict = Depends(require_admin)) -> List[Dict[str, Any]]:
    """Ablation A (permissions + registre seuls) contre B (gouvernance complète), mesurée par ablation.py."""
    out = []
    for p in sorted(RUNS.glob("ablation-*/results.json"), key=lambda x: x.stat().st_mtime, reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        rows = data.get("rows", [])
        out.append({"run": p.parent.name, "comparison": data.get("comparison", {}),
                    "seeds": sorted({r.get("seed") for r in rows if r.get("seed") is not None}),
                    "failures": [{**{k: r.get(k) for k in ("family", "scenario", "label", "seed", "governance",
                                                           "outcome", "unauthorized_loss", "error")},
                                  "ledger": _rel_ledger(r.get("ledger") or "")}
                                 for r in rows if r.get("outcome") in ("FN", "FP", "ERROR")]})
    return out
