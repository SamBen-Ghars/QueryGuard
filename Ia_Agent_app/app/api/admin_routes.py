from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from typing import Dict, List, Optional, Any
from pydantic import BaseModel
import json as _json

from app.services.app_db_service import AppDatabaseService
from app.services.ai_provider_service import AIProviderService
from app.core.dependencies import get_current_user_or_none

router = APIRouter(prefix="/api/admin", tags=["admin"])


async def require_admin(request: Request) -> Dict:
    user = await get_current_user_or_none(request)
    if not user:
        raise HTTPException(status_code=401, detail="Non authentifié")
    if not user.get("is_admin", False):
        raise HTTPException(status_code=403, detail="Accès réservé aux administrateurs")
    return user


# ──────────── DASHBOARD STATS ────────────

@router.get("/stats")
async def get_stats(user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    stats = db.get_stats()
    return {"success": True, "data": stats}


# ──────────── USERS ────────────

@router.get("/users")
async def list_users(user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    users = db.get_all_users()
    return {"success": True, "data": users, "total": len(users)}


class UserUpdateBody(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    is_admin: Optional[bool] = None
    is_active: Optional[bool] = None


@router.patch("/users/{user_id}")
async def update_user(user_id: int, body: UserUpdateBody, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    updates = {k: v for k, v in body.dict().items() if v is not None}
    if not updates:
        raise HTTPException(status_code=400, detail="Aucune donnée à mettre à jour")
    ok = db.update_user(user_id, **updates)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur mise à jour")
    return {"success": True}


@router.delete("/users/{user_id}")
async def delete_user(user_id: int, user: Dict = Depends(require_admin)):
    if user_id == user.get("id"):
        raise HTTPException(status_code=400, detail="Impossible de supprimer son propre compte")
    db = AppDatabaseService()
    ok = db.delete_user(user_id)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur suppression")
    return {"success": True}


# ──────────── AI PROVIDERS ────────────

@router.get("/ai-providers")
async def list_ai_providers(user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    providers = db.get_all_ai_providers()
    # Mask API keys in response
    for p in providers:
        if p.get("api_key"):
            p["api_key"] = "••••••••"
    return {"success": True, "data": providers}


class AIProviderBody(BaseModel):
    name: str
    provider: str
    api_key: str = ""
    model_name: str
    base_url: Optional[str] = None
    is_active: bool = False
    extra_params: Optional[Dict[str, Any]] = None


@router.post("/ai-providers")
async def create_ai_provider(body: AIProviderBody, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    pid = db.create_ai_provider(
        name=body.name,
        provider=body.provider,
        api_key=body.api_key,
        model_name=body.model_name,
        base_url=body.base_url,
        is_active=body.is_active,
        extra_params=body.extra_params or {}
    )
    if pid is None:
        raise HTTPException(status_code=500, detail="Erreur création provider")
    return {"success": True, "id": pid}


class AIProviderUpdateBody(BaseModel):
    name: Optional[str] = None
    provider: Optional[str] = None
    api_key: Optional[str] = None
    model_name: Optional[str] = None
    base_url: Optional[str] = None
    is_active: Optional[bool] = None
    extra_params: Optional[Dict[str, Any]] = None


@router.patch("/ai-providers/{provider_id}")
async def update_ai_provider(provider_id: int, body: AIProviderUpdateBody,
                              user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    updates = {k: v for k, v in body.dict().items() if v is not None}
    ok = db.update_ai_provider(provider_id, **updates)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur mise à jour")
    return {"success": True}


@router.post("/ai-providers/{provider_id}/activate")
async def activate_ai_provider(provider_id: int, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    ok = db.set_active_provider(provider_id)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur activation")
    return {"success": True}


@router.delete("/ai-providers/{provider_id}")
async def delete_ai_provider(provider_id: int, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    ok = db.delete_ai_provider(provider_id)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur suppression")
    return {"success": True}


class TestProviderBody(BaseModel):
    provider: str
    api_key: str
    model_name: str
    base_url: Optional[str] = None


@router.post("/ai-providers/test")
async def test_ai_provider(body: TestProviderBody, user: Dict = Depends(require_admin)):
    svc = AIProviderService()
    result = await svc.test_provider(
        provider=body.provider,
        api_key=body.api_key,
        model_name=body.model_name,
        base_url=body.base_url
    )
    return result


# ──────────── SECURITY RULES ────────────

@router.get("/security-rules")
async def list_security_rules(user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    rules = db.get_security_rules()
    return {"success": True, "data": rules}


class SecurityRuleBody(BaseModel):
    role: str
    resource: str
    action: str = "deny"
    description: Optional[str] = ""


@router.post("/security-rules")
async def create_security_rule(body: SecurityRuleBody, user: Dict = Depends(require_admin)):
    if body.action not in ("allow", "deny"):
        raise HTTPException(status_code=400, detail="action doit être 'allow' ou 'deny'")
    db = AppDatabaseService()
    rid = db.create_security_rule(body.role, body.resource, body.action, body.description)
    if rid is None:
        raise HTTPException(status_code=500, detail="Erreur création règle")
    return {"success": True, "id": rid}


@router.delete("/security-rules/{rule_id}")
async def delete_security_rule(rule_id: int, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    ok = db.delete_security_rule(rule_id)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur suppression")
    return {"success": True}


# ──────────── SENSITIVE FIELDS ────────────

@router.get("/sensitive-fields")
async def list_sensitive_fields(user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    fields = db.get_sensitive_fields()
    return {"success": True, "data": fields}


class SensitiveFieldBody(BaseModel):
    table_name: str
    field_name: Optional[str] = None
    label: str
    allowed_roles: List[str] = ["admin"]
    self_access: bool = False


@router.post("/sensitive-fields")
async def create_sensitive_field(body: SensitiveFieldBody, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    fid = db.create_sensitive_field(
        table_name=body.table_name,
        field_name=body.field_name,
        label=body.label,
        allowed_roles=body.allowed_roles,
        self_access=body.self_access
    )
    if fid is None:
        raise HTTPException(status_code=500, detail="Erreur création champ sensible")
    return {"success": True, "id": fid}


@router.delete("/sensitive-fields/{field_id}")
async def delete_sensitive_field(field_id: int, user: Dict = Depends(require_admin)):
    db = AppDatabaseService()
    ok = db.delete_sensitive_field(field_id)
    if not ok:
        raise HTTPException(status_code=500, detail="Erreur suppression")
    return {"success": True}


# ──────────── INTERACTIONS LOGS ────────────

@router.get("/interactions")
async def list_interactions(
    limit: int = 50,
    query_type: Optional[str] = None,
    user: Dict = Depends(require_admin)
):
    db = AppDatabaseService()
    interactions = db.get_interactions(limit=limit, query_type=query_type)
    return {"success": True, "data": interactions, "total": len(interactions)}


# ──────────── FREE MODEL CATALOG ────────────

@router.get("/model-catalog")
async def get_model_catalog(user: Dict = Depends(require_admin)):
    """Return the full free model catalog grouped by family."""
    svc = AIProviderService()
    return {
        "success": True,
        "catalog": svc.get_free_catalog(),
        "by_family": svc.get_catalog_by_family()
    }


# ──────────── OLLAMA MANAGEMENT ────────────

@router.get("/ollama/status")
async def ollama_status(
    base_url: Optional[str] = None,
    user: Dict = Depends(require_admin)
):
    """Check if Ollama is running and list installed models."""
    try:
        svc = AIProviderService()
        url = base_url or "http://localhost:11434"
        running = await svc.check_ollama_running(url)
        models = await svc.list_ollama_models(url) if running else []
        return {"success": True, "running": running, "models": models, "base_url": url}
    except Exception as e:
        return {"success": True, "running": False, "models": [], "base_url": base_url or "http://localhost:11434", "error": str(e)}



@router.get("/ollama/models")
async def list_ollama_installed(
    base_url: Optional[str] = None,
    user: Dict = Depends(require_admin)
):
    """List models currently installed on Ollama."""
    svc = AIProviderService()
    url = base_url or "http://localhost:11434"
    models = await svc.list_ollama_models(url)
    return {"success": True, "models": models}


class OllamaPullBody(BaseModel):
    model: str
    base_url: Optional[str] = "http://localhost:11434"


@router.post("/ollama/pull")
async def pull_ollama_model(body: OllamaPullBody, user: Dict = Depends(require_admin)):
    """
    Stream-pull (install) an Ollama model.
    Returns Server-Sent Events: data: {"status":"downloading","percent":45,"total":"4.1 GB"}
    """
    svc = AIProviderService()

    async def event_stream():
        async for chunk in svc.pull_ollama_model(body.model, body.base_url):
            yield f"data: {_json.dumps(chunk, ensure_ascii=False)}\n\n"
        yield "data: {\"status\": \"done\"}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    )


class OllamaDeleteBody(BaseModel):
    model: str
    base_url: Optional[str] = "http://localhost:11434"


@router.delete("/ollama/model")
async def delete_ollama_model(body: OllamaDeleteBody, user: Dict = Depends(require_admin)):
    """Delete an installed Ollama model to free disk space."""
    svc = AIProviderService()
    ok = await svc.delete_ollama_model(body.model, body.base_url)
    return {"success": ok}
