"""
Multi-provider AI service — QueryGuard
Providers: gemini, openai, anthropic, ollama (free/local), groq (free cloud), mistral
Ollama: auto-pull (install) models on demand with streaming progress.
"""
import os
import json
import httpx
import asyncio
from typing import List, Dict, Optional, Any, AsyncGenerator
from dotenv import load_dotenv

load_dotenv()

# ══════════════════════════════════════════════════════════════════
#  FREE MODEL CATALOG
#  Each entry: id, name, provider, size_label, ram_gb, description
# ══════════════════════════════════════════════════════════════════
FREE_MODEL_CATALOG: List[Dict] = [

    # ── OLLAMA — 100% Local & Free ─────────────────────────────────

    # Llama 3.2 (Meta) — very light, ideal for low-RAM machines
    {"id": "llama3.2:1b",   "name": "Llama 3.2 1B",   "provider": "ollama", "family": "Llama 3.2",
     "size_label": "1B", "size_gb": 0.8,  "ram_gb": 2,  "tier": "free-local",
     "description": "Ultra-léger, idéal pour machines faibles (2 Go RAM)"},
    {"id": "llama3.2:3b",   "name": "Llama 3.2 3B",   "provider": "ollama", "family": "Llama 3.2",
     "size_label": "3B", "size_gb": 2.0,  "ram_gb": 4,  "tier": "free-local",
     "description": "Rapide, bon équilibre qualité/ressources"},

    # Llama 3.1 (Meta) — excellent quality
    {"id": "llama3.1:8b",   "name": "Llama 3.1 8B",   "provider": "ollama", "family": "Llama 3.1",
     "size_label": "8B", "size_gb": 4.7,  "ram_gb": 8,  "tier": "free-local",
     "description": "Très bonne qualité, usage général"},
    {"id": "llama3.1:70b",  "name": "Llama 3.1 70B",  "provider": "ollama", "family": "Llama 3.1",
     "size_label": "70B", "size_gb": 40.0, "ram_gb": 48, "tier": "free-local",
     "description": "Qualité proche de GPT-4, nécessite GPU puissant"},

    # Mistral (Mistral AI)
    {"id": "mistral:7b",    "name": "Mistral 7B",      "provider": "ollama", "family": "Mistral",
     "size_label": "7B", "size_gb": 4.1,  "ram_gb": 8,  "tier": "free-local",
     "description": "Excellent en français, recommandé pour Odoo"},
    {"id": "mistral-nemo",  "name": "Mistral Nemo 12B","provider": "ollama", "family": "Mistral",
     "size_label": "12B", "size_gb": 7.1,  "ram_gb": 12, "tier": "free-local",
     "description": "Très bon en multilingue et raisonnement"},

    # Phi-3 / Phi-4 (Microsoft) — small but powerful
    {"id": "phi3:mini",     "name": "Phi-3 Mini 3.8B", "provider": "ollama", "family": "Phi",
     "size_label": "3.8B", "size_gb": 2.3,  "ram_gb": 4,  "tier": "free-local",
     "description": "Compact mais très capable (Microsoft)"},
    {"id": "phi3:medium",   "name": "Phi-3 Medium 14B","provider": "ollama", "family": "Phi",
     "size_label": "14B", "size_gb": 8.4,  "ram_gb": 16, "tier": "free-local",
     "description": "Performances proches de GPT-3.5"},
    {"id": "phi4",          "name": "Phi-4 14B",        "provider": "ollama", "family": "Phi",
     "size_label": "14B", "size_gb": 9.1,  "ram_gb": 16, "tier": "free-local",
     "description": "Derniere generation Microsoft, excellent raisonnement"},

    # Gemma 2 (Google)
    {"id": "gemma2:2b",     "name": "Gemma 2 2B",      "provider": "ollama", "family": "Gemma",
     "size_label": "2B", "size_gb": 1.6,  "ram_gb": 4,  "tier": "free-local",
     "description": "Leger, bon pour taches simples (Google)"},
    {"id": "gemma2:9b",     "name": "Gemma 2 9B",      "provider": "ollama", "family": "Gemma",
     "size_label": "9B", "size_gb": 5.4,  "ram_gb": 10, "tier": "free-local",
     "description": "Tres bonne qualite, conversations naturelles"},
    {"id": "gemma2:27b",    "name": "Gemma 2 27B",     "provider": "ollama", "family": "Gemma",
     "size_label": "27B", "size_gb": 16.0, "ram_gb": 24, "tier": "free-local",
     "description": "Qualite superieure, proche Claude Haiku"},

    # Qwen 2.5 (Alibaba) — excellent multilingual
    {"id": "qwen2.5:0.5b",  "name": "Qwen 2.5 0.5B",  "provider": "ollama", "family": "Qwen",
     "size_label": "0.5B", "size_gb": 0.4,  "ram_gb": 2,  "tier": "free-local",
     "description": "Ultra-compact, taches simples"},
    {"id": "qwen2.5:1.5b",  "name": "Qwen 2.5 1.5B",  "provider": "ollama", "family": "Qwen",
     "size_label": "1.5B", "size_gb": 1.0,  "ram_gb": 2,  "tier": "free-local",
     "description": "Leger, bon multilingue (Alibaba)"},
    {"id": "qwen2.5:3b",    "name": "Qwen 2.5 3B",    "provider": "ollama", "family": "Qwen",
     "size_label": "3B", "size_gb": 2.0,  "ram_gb": 4,  "tier": "free-local",
     "description": "Bon rapport qualite/taille"},
    {"id": "qwen2.5:7b",    "name": "Qwen 2.5 7B",    "provider": "ollama", "family": "Qwen",
     "size_label": "7B", "size_gb": 4.7,  "ram_gb": 8,  "tier": "free-local",
     "description": "Excellent en francais et arabe"},
    {"id": "qwen2.5:14b",   "name": "Qwen 2.5 14B",   "provider": "ollama", "family": "Qwen",
     "size_label": "14B", "size_gb": 9.0,  "ram_gb": 16, "tier": "free-local",
     "description": "Tres bon raisonnement et code"},
    {"id": "qwen2.5:32b",   "name": "Qwen 2.5 32B",   "provider": "ollama", "family": "Qwen",
     "size_label": "32B", "size_gb": 20.0, "ram_gb": 32, "tier": "free-local",
     "description": "Qualite comparable a GPT-4o-mini"},
    {"id": "qwen2.5:72b",   "name": "Qwen 2.5 72B",   "provider": "ollama", "family": "Qwen",
     "size_label": "72B", "size_gb": 47.0, "ram_gb": 64, "tier": "free-local",
     "description": "Qualite premium, meilleur modele open-source"},

    # DeepSeek-R1 — excellent reasoning
    {"id": "deepseek-r1:1.5b", "name": "DeepSeek-R1 1.5B", "provider": "ollama", "family": "DeepSeek",
     "size_label": "1.5B", "size_gb": 1.1,  "ram_gb": 2,  "tier": "free-local",
     "description": "Raisonnement avance, leger"},
    {"id": "deepseek-r1:7b",   "name": "DeepSeek-R1 7B",   "provider": "ollama", "family": "DeepSeek",
     "size_label": "7B", "size_gb": 4.7,  "ram_gb": 8,  "tier": "free-local",
     "description": "Tres bon pour SQL et analyse"},
    {"id": "deepseek-r1:8b",   "name": "DeepSeek-R1 8B",   "provider": "ollama", "family": "DeepSeek",
     "size_label": "8B", "size_gb": 5.0,  "ram_gb": 8,  "tier": "free-local",
     "description": "Raisonnement avance, code et maths"},
    {"id": "deepseek-r1:14b",  "name": "DeepSeek-R1 14B",  "provider": "ollama", "family": "DeepSeek",
     "size_label": "14B", "size_gb": 9.0,  "ram_gb": 16, "tier": "free-local",
     "description": "Excellent raisonnement logique"},
    {"id": "deepseek-r1:32b",  "name": "DeepSeek-R1 32B",  "provider": "ollama", "family": "DeepSeek",
     "size_label": "32B", "size_gb": 20.0, "ram_gb": 32, "tier": "free-local",
     "description": "Raisonnement premium, proche o1"},

    # Code models
    {"id": "codellama:7b",  "name": "CodeLlama 7B",    "provider": "ollama", "family": "Code",
     "size_label": "7B", "size_gb": 3.8,  "ram_gb": 8,  "tier": "free-local",
     "description": "Specialise code et SQL"},
    {"id": "codegemma:7b", "name": "CodeGemma 7B",     "provider": "ollama", "family": "Code",
     "size_label": "7B", "size_gb": 5.0,  "ram_gb": 8,  "tier": "free-local",
     "description": "Code Google, excellent pour generation SQL"},

    # ── GROQ — Cloud Free (requires free API key) ──────────────────
    {"id": "llama-3.3-70b-versatile",     "name": "Llama 3.3 70B",     "provider": "groq",
     "family": "Groq Cloud", "size_label": "70B", "size_gb": 0, "ram_gb": 0, "tier": "free-cloud",
     "description": "Le meilleur modele gratuit cloud — rapide et intelligent"},
    {"id": "llama-3.1-8b-instant",        "name": "Llama 3.1 8B Fast", "provider": "groq",
     "family": "Groq Cloud", "size_label": "8B", "size_gb": 0, "ram_gb": 0, "tier": "free-cloud",
     "description": "Ultra-rapide, ideal pour reponses instantanees"},
    {"id": "mixtral-8x7b-32768",          "name": "Mixtral 8x7B",       "provider": "groq",
     "family": "Groq Cloud", "size_label": "8x7B", "size_gb": 0, "ram_gb": 0, "tier": "free-cloud",
     "description": "Excellent pour le francais et le raisonnement"},
    {"id": "gemma2-9b-it",                "name": "Gemma 2 9B",         "provider": "groq",
     "family": "Groq Cloud", "size_label": "9B", "size_gb": 0, "ram_gb": 0, "tier": "free-cloud",
     "description": "Modele Google leger et rapide"},

    # ── GEMINI — Free tier (limited) ──────────────────────────────
    {"id": "gemini-2.0-flash",            "name": "Gemini 2.0 Flash",   "provider": "gemini",
     "family": "Gemini", "size_label": "—", "size_gb": 0, "ram_gb": 0, "tier": "free-cloud",
     "description": "Google Gemini rapide, tier gratuit disponible"},
    {"id": "gemini-1.5-flash",            "name": "Gemini 1.5 Flash",   "provider": "gemini",
     "family": "Gemini", "size_label": "—", "size_gb": 0, "ram_gb": 0, "tier": "free-cloud",
     "description": "Multimodal, supporte images et documents"},
]


class AIProviderError(Exception):
    pass


class AIProviderService:
    """
    Loads the active provider config from DB.
    Falls back to Gemini via GEMINI_API_KEY if no DB config.
    Supports auto-installing Ollama models on demand.
    """

    def __init__(self):
        from app.services.app_db_service import AppDatabaseService
        self._db = AppDatabaseService()

    # ── Get catalog ──────────────────────────────────────────────
    @staticmethod
    def get_free_catalog() -> List[Dict]:
        return FREE_MODEL_CATALOG

    @staticmethod
    def get_catalog_by_family() -> Dict[str, List[Dict]]:
        families: Dict[str, List[Dict]] = {}
        for m in FREE_MODEL_CATALOG:
            fam = m["family"]
            families.setdefault(fam, []).append(m)
        return families

    # ── Active config ────────────────────────────────────────────
    def _get_config(self) -> Dict[str, Any]:
        cfg = self._db.get_active_ai_provider()
        if cfg:
            return cfg
        return {
            "provider": "gemini",
            "api_key": os.getenv("GEMINI_API_KEY", ""),
            "model_name": "gemini-2.0-flash",
            "base_url": None,
            "extra_params": {}
        }

    # ── Main call ────────────────────────────────────────────────
    async def call(self, messages: List[Dict[str, str]],
                   temperature: float = 0.7,
                   max_tokens: int = 500) -> str:
        cfg = self._get_config()
        provider = cfg.get("provider", "gemini").lower()

        dispatch = {
            "gemini":    self._call_gemini,
            "openai":    self._call_openai,
            "anthropic": self._call_anthropic,
            "ollama":    self._call_ollama,
            "groq":      self._call_groq,
            "mistral":   self._call_mistral,
        }
        fn = dispatch.get(provider)
        if not fn:
            raise AIProviderError(f"Provider inconnu: {provider}")
        return await fn(cfg, messages, temperature, max_tokens)

    # ══════════════════════════════════════════
    #  PROVIDER IMPLEMENTATIONS
    # ══════════════════════════════════════════

    async def _call_gemini(self, cfg, messages, temperature, max_tokens) -> str:
        api_key = cfg.get("api_key") or os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise AIProviderError("Cle API Gemini manquante")
        model = cfg.get("model_name") or "gemini-2.0-flash"

        system_parts = [m["content"] for m in messages if m["role"] == "system"]
        user_parts   = [m["content"] for m in messages if m["role"] != "system"]
        full_text = "\n\n".join(system_parts + user_parts)

        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        payload = {
            "contents": [{"parts": [{"text": full_text}]}],
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens}
        }
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(url, json=payload)
            r.raise_for_status()
        candidates = r.json().get("candidates", [])
        if not candidates:
            raise AIProviderError("Aucune reponse Gemini")
        return candidates[0]["content"]["parts"][0]["text"].strip()

    async def _call_openai(self, cfg, messages, temperature, max_tokens) -> str:
        api_key  = cfg.get("api_key") or os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise AIProviderError("Cle API OpenAI manquante")
        model    = cfg.get("model_name") or "gpt-4o-mini"
        base_url = cfg.get("base_url") or "https://api.openai.com/v1"
        headers  = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload  = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post(f"{base_url}/chat/completions", json=payload, headers=headers)
            r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

    async def _call_anthropic(self, cfg, messages, temperature, max_tokens) -> str:
        api_key = cfg.get("api_key") or os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise AIProviderError("Cle API Anthropic manquante")
        model   = cfg.get("model_name") or "claude-haiku-4-5-20251001"
        system  = " ".join(m["content"] for m in messages if m["role"] == "system")
        user_ms = [m for m in messages if m["role"] != "system"] or [{"role": "user", "content": "OK"}]
        payload = {"model": model, "max_tokens": max_tokens, "system": system, "messages": user_ms}
        headers = {"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post("https://api.anthropic.com/v1/messages", json=payload, headers=headers)
            r.raise_for_status()
        return r.json()["content"][0]["text"].strip()

    async def _call_ollama(self, cfg, messages, temperature, max_tokens) -> str:
        base_url = cfg.get("base_url") or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        model    = cfg.get("model_name") or "llama3.2"

        # Auto-install if model not present
        await self._ensure_ollama_model(model, base_url)

        payload = {
            "model": model, "messages": messages, "stream": False,
            "options": {"temperature": temperature, "num_predict": max_tokens}
        }
        async with httpx.AsyncClient(timeout=300) as client:
            r = await client.post(f"{base_url}/api/chat", json=payload)
            r.raise_for_status()
        return r.json()["message"]["content"].strip()

    async def _call_groq(self, cfg, messages, temperature, max_tokens) -> str:
        api_key = cfg.get("api_key") or os.getenv("GROQ_API_KEY")
        if not api_key:
            raise AIProviderError("Cle API Groq manquante")
        model   = cfg.get("model_name") or "llama-3.3-70b-versatile"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post("https://api.groq.com/openai/v1/chat/completions", json=payload, headers=headers)
            r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

    async def _call_mistral(self, cfg, messages, temperature, max_tokens) -> str:
        api_key = cfg.get("api_key") or os.getenv("MISTRAL_API_KEY")
        if not api_key:
            raise AIProviderError("Cle API Mistral manquante")
        model   = cfg.get("model_name") or "mistral-small-latest"
        headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
        payload = {"model": model, "messages": messages, "temperature": temperature, "max_tokens": max_tokens}
        async with httpx.AsyncClient(timeout=60) as client:
            r = await client.post("https://api.mistral.ai/v1/chat/completions", json=payload, headers=headers)
            r.raise_for_status()
        return r.json()["choices"][0]["message"]["content"].strip()

    # ══════════════════════════════════════════
    #  OLLAMA MANAGEMENT
    # ══════════════════════════════════════════

    async def _ensure_ollama_model(self, model: str, base_url: str):
        """Pull model if not already installed — silent if already present."""
        try:
            installed = await self.list_ollama_models(base_url)
            installed_names = [m["name"] for m in installed]
            if not any(model in name for name in installed_names):
                print(f"[Ollama] Model '{model}' not found — pulling automatically...")
                async for chunk in self.pull_ollama_model(model, base_url):
                    pass  # drain stream silently
        except Exception as e:
            print(f"[Ollama] Could not ensure model '{model}': {e}")

    async def pull_ollama_model(self, model: str, base_url: str = None) -> AsyncGenerator[Dict, None]:
        """
        Pull (install) an Ollama model. Yields progress dicts:
          {"status": "downloading", "percent": 45, "total": "4.1 GB"}
          {"status": "done"}
          {"status": "error", "message": "..."}
        """
        base_url = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        try:
            async with httpx.AsyncClient(timeout=None) as client:
                async with client.stream(
                    "POST", f"{base_url}/api/pull",
                    json={"name": model, "stream": True}
                ) as resp:
                    resp.raise_for_status()
                    async for line in resp.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            data = json.loads(line)
                        except json.JSONDecodeError:
                            continue

                        status = data.get("status", "")
                        completed = data.get("completed", 0)
                        total     = data.get("total", 0)

                        if total and total > 0:
                            percent = int(completed / total * 100)
                            total_gb = f"{total / 1e9:.1f} GB"
                            yield {"status": "downloading", "percent": percent,
                                   "total": total_gb, "message": status}
                        elif status == "success":
                            yield {"status": "done", "message": "Modele installe avec succes"}
                        else:
                            yield {"status": "progress", "message": status}

            yield {"status": "done", "message": "Modele installe avec succes"}

        except httpx.ConnectError:
            yield {"status": "error",
                   "message": "Ollama n'est pas en cours d'execution. Lancez Ollama d'abord."}
        except Exception as e:
            yield {"status": "error", "message": str(e)}

    async def list_ollama_models(self, base_url: str = None) -> List[Dict]:
        """List models currently installed on Ollama."""
        base_url = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        try:
            async with httpx.AsyncClient(timeout=5) as client:
                r = await client.get(f"{base_url}/api/tags")
                r.raise_for_status()
            models = r.json().get("models", [])
            return [
                {
                    "name": m["name"],
                    "size_gb": round(m.get("size", 0) / 1e9, 1),
                    "modified": m.get("modified_at", "")[:10]
                }
                for m in models
            ]
        except httpx.ConnectError:
            return []
        except Exception:
            return []

    async def delete_ollama_model(self, model: str, base_url: str = None) -> bool:
        """Delete an installed Ollama model to free disk space."""
        base_url = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                r = await client.request("DELETE", f"{base_url}/api/delete", json={"name": model})
                return r.status_code == 200
        except Exception:
            return False

    async def check_ollama_running(self, base_url: str = None) -> bool:
        base_url = base_url or os.getenv("OLLAMA_BASE_URL", "http://localhost:11434")
        try:
            async with httpx.AsyncClient(timeout=3) as client:
                r = await client.get(f"{base_url}/api/tags")
                return r.status_code == 200
        except Exception:
            return False

    # ── Auto-install Ollama on the host system ────────────────────

    async def install_ollama_system(self) -> AsyncGenerator[Dict, None]:
        """Detect OS and install Ollama automatically with progress streaming."""
        import platform
        system = platform.system()
        yield {"status": "detecting", "message": f"Systeme detecte : {system}", "percent": 5}

        if system == "Windows":
            async for chunk in self._install_ollama_windows():
                yield chunk
        elif system == "Linux":
            async for chunk in self._install_ollama_linux():
                yield chunk
        elif system == "Darwin":
            async for chunk in self._install_ollama_mac():
                yield chunk
        else:
            yield {"status": "error", "message": f"Systeme non supporte : {system}"}
            return

        # Wait up to 30s for Ollama to become reachable
        yield {"status": "starting", "message": "Demarrage du service Ollama...", "percent": 90}
        for _ in range(15):
            await asyncio.sleep(2)
            if await self.check_ollama_running():
                yield {"status": "done", "message": "Ollama installe et actif !", "percent": 100}
                return
        yield {"status": "done",
               "message": "Installation terminee. Lancez Ollama si le service ne demarre pas automatiquement.",
               "percent": 100}

    async def _run_sync(self, *cmd, timeout=300) -> tuple:
        """Run a subprocess synchronously in a thread executor (Windows-safe)."""
        import subprocess as _sp
        loop = asyncio.get_event_loop()
        def _run():
            try:
                r = _sp.run(list(cmd), capture_output=True, timeout=timeout)
                return r.returncode, r.stdout.decode(errors="ignore"), r.stderr.decode(errors="ignore")
            except FileNotFoundError:
                return -1, "", "command not found"
            except _sp.TimeoutExpired:
                return -2, "", "timeout"
        return await loop.run_in_executor(None, _run)

    async def _install_ollama_windows(self) -> AsyncGenerator[Dict, None]:
        import tempfile, os as _os
        # Try winget first (available on Windows 10+)
        yield {"status": "installing", "message": "Tentative via winget...", "percent": 10}
        code, out, err = await self._run_sync(
            "winget", "install", "--id", "Ollama.Ollama",
            "--silent", "--accept-package-agreements", "--accept-source-agreements"
        )
        if code == 0:
            yield {"status": "installed", "message": "Ollama installe via winget !", "percent": 85}
            return

        # Fallback: direct download
        yield {"status": "downloading", "message": "Telechargement de OllamaSetup.exe...", "percent": 15}
        url = "https://ollama.com/download/OllamaSetup.exe"
        tmp = tempfile.mktemp(suffix="_OllamaSetup.exe")
        try:
            async with httpx.AsyncClient(timeout=300, follow_redirects=True) as client:
                async with client.stream("GET", url) as r:
                    total = int(r.headers.get("content-length", 0))
                    downloaded = 0
                    with open(tmp, "wb") as f:
                        async for chunk in r.aiter_bytes(8192):
                            f.write(chunk)
                            downloaded += len(chunk)
                            if total:
                                pct = 15 + round(downloaded / total * 55)
                                yield {"status": "downloading",
                                       "message": f"Telechargement... {downloaded//1024//1024} MB / {total//1024//1024} MB",
                                       "percent": pct}
            yield {"status": "installing", "message": "Installation silencieuse en cours...", "percent": 72}
            await self._run_sync(tmp, "/S")
        finally:
            try:
                _os.unlink(tmp)
            except Exception:
                pass
        yield {"status": "installed", "message": "Ollama installe avec succes !", "percent": 85}

    async def _install_ollama_linux(self) -> AsyncGenerator[Dict, None]:
        import subprocess as _sp
        yield {"status": "installing", "message": "Installation Ollama (Linux)...", "percent": 10}
        loop = asyncio.get_event_loop()
        def _run_linux():
            r = _sp.run(
                ["bash", "-c", "curl -fsSL https://ollama.com/install.sh | sh"],
                capture_output=True, timeout=300
            )
            return r.returncode, r.stdout.decode(errors="ignore")
        code, out = await loop.run_in_executor(None, _run_linux)
        yield {"status": "installing", "message": out[-200:] if out else "Termine", "percent": 80}
        await self._run_sync("systemctl", "enable", "ollama")
        await self._run_sync("systemctl", "start", "ollama")
        yield {"status": "installed", "message": "Ollama installe et service demarre !", "percent": 85}

    async def _install_ollama_mac(self) -> AsyncGenerator[Dict, None]:
        yield {"status": "installing", "message": "Installation Ollama via Homebrew...", "percent": 10}
        code, out, err = await self._run_sync("brew", "install", "ollama", timeout=300)
        if code != 0 and code != -1:
            await self._run_sync("brew", "services", "start", "ollama")
            yield {"status": "installed", "message": "Ollama installe via Homebrew !", "percent": 85}
            return
        if code == -1:
            yield {"status": "error",
                   "message": "Homebrew non trouve. Installez brew depuis https://brew.sh puis relancez."}

    # ── Test any provider ────────────────────────────────────────
    async def test_provider(self, provider: str, api_key: str,
                             model_name: str, base_url: str = None) -> Dict[str, Any]:
        cfg = {"provider": provider, "api_key": api_key,
               "model_name": model_name, "base_url": base_url, "extra_params": {}}
        test_msgs = [{"role": "user", "content": "Reponds juste: OK"}]
        try:
            dispatch = {
                "gemini":    self._call_gemini,
                "openai":    self._call_openai,
                "anthropic": self._call_anthropic,
                "ollama":    self._call_ollama,
                "groq":      self._call_groq,
                "mistral":   self._call_mistral,
            }
            fn = dispatch.get(provider)
            if not fn:
                return {"success": False, "error": f"Provider inconnu: {provider}"}
            result = await fn(cfg, test_msgs, 0.1, 20)
            return {"success": True, "response": result}
        except Exception as e:
            return {"success": False, "error": str(e)}
