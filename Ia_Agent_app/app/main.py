from fastapi import FastAPI, Depends, HTTPException, status, Request
from fastapi.responses import RedirectResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from app.middleware import DebugMiddleware
from typing import Dict
import logging
import json as _json
import os
from pathlib import Path
from datetime import datetime

# Obtenir le chemin absolu du répertoire racine du projet
BASE_DIR = Path(__file__).resolve().parent.parent

# Importer la configuration
from config.app_config import get_config
config = get_config()

# Configuration du logging
logging.basicConfig(
    level=logging.DEBUG if getattr(config, "DEBUG", False) else logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger("app")

# Création de l'application principale
app = FastAPI(
    title=config.APP_NAME,
    version=config.APP_VERSION,
    debug=getattr(config, "DEBUG", False)
)

# DebugMiddleware désactivé — causait des conflits avec le routing
# app.add_middleware(DebugMiddleware)

# Middleware de diagnostic HTTP (léger, sans conflits)
@app.middleware("http")
async def log_requests(request: Request, call_next):
    if request.url.path.startswith("/api/admin"):
        print(f"[HTTP→] {request.method} {request.url.path}", flush=True)
    response = await call_next(request)
    if request.url.path.startswith("/api/admin"):
        print(f"[HTTP←] {response.status_code}", flush=True)
    return response

# Configurer CORS — uniquement pour les origines listées dans CORS_ORIGINS
# (le frontend est servi par la même origine, donc vide par défaut)
_cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
if _cors_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=_cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

# Montage des fichiers statiques et des templates
# Create Jinja2Templates with cache disabled and auto_reload enabled
from jinja2 import Environment, FileSystemLoader
jinja_env = Environment(
    loader=FileSystemLoader(config.TEMPLATES_DIR),
    autoescape=True,
    cache_size=0,  # Disable caching
    auto_reload=True
)
templates = Jinja2Templates(env=jinja_env)
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")

# ── Routes directes (définies AVANT les routeurs pour prendre la priorité) ──

from app.api.admin_routes import require_admin

@app.get("/api/admin/ollama/install")
async def install_ollama_main(user: Dict = Depends(require_admin)):
    """Installation automatique d'Ollama — SSE streaming."""
    from app.services.ai_provider_service import AIProviderService
    svc = AIProviderService()

    async def stream():
        async for chunk in svc.install_ollama_system():
            yield f"data: {_json.dumps(chunk, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )

# ── Importer et inclure les routeurs ──
from app.api.routes import router as api_router
from app.api.auth_routes import router as auth_router
from app.api.web_routes import router as web_router
from app.api.admin_routes import router as admin_router

app.include_router(auth_router, prefix="/auth", tags=["auth"])
app.include_router(api_router, prefix="/api", tags=["api"])
app.include_router(admin_router)
app.include_router(web_router)

# AUTOCORP : tableau de bord de relecture des registres (lecture seule, admin)
from app.autocorp.web import router as autocorp_router, autostart_live
app.include_router(autocorp_router)


@app.on_event("startup")
async def autocorp_autostart():
    """Les agents relèvent la boîte et répondent seuls dès le démarrage du serveur."""
    import threading
    threading.Thread(target=autostart_live, daemon=True).start()

@app.on_event("startup")
async def log_routes():
    all_routes = [f"{list(r.methods)} {r.path}" for r in app.routes if hasattr(r, 'methods')]
    admin_routes = [r for r in all_routes if '/admin' in r]
    print(f"[STARTUP] {len(admin_routes)} routes /admin enregistrees:")
    for r in admin_routes:
        print(f"  {r}")

# Gestionnaire d'erreur 404 personnalisé
@app.exception_handler(404)
async def custom_404_handler(request: Request, exc: HTTPException):
    print(f"[404] {request.method} {request.url.path}")
    return templates.TemplateResponse(
        request, "404.html",
        {"request": request, "current_year": datetime.now().year},
        status_code=404,
    )

# Redirection racine
@app.get("/")
async def root_redirect():
    return RedirectResponse(url="/home")

if __name__ == "__main__":
    print("=== DÉMARRAGE DE L'APPLICATION ===")
    import uvicorn
    uvicorn.run(
        "app.main:app",
        host=getattr(config, "HOST", "127.0.0.1"),
        port=getattr(config, "PORT", 8000),
        reload=getattr(config, "DEBUG", False),
    )
