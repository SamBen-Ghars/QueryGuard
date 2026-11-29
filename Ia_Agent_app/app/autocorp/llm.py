"""Client LLM local (Ollama uniquement) pour AUTOCORP.

- Refuse toute adresse qui n'est pas locale : aucun appel cloud possible.
- Ne télécharge jamais de modèle : un modèle absent est une erreur explicite.
- Remonte le coût en tokens de chaque appel (comptabilisé comme une dépense).
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Protocol
from urllib.parse import urlparse

import httpx

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class LLMError(Exception):
    pass


@dataclass
class LLMResult:
    data: Optional[Dict[str, Any]]      # JSON décodé, ou None si invalide
    raw: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    ms: int = 0
    model: str = ""

    @property
    def tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class LLM(Protocol):
    model: str

    def chat_json(self, system: str, user: str, max_tokens: int = 300) -> LLMResult: ...


def _console_default() -> str:
    try:
        from app.autocorp.registry import default_model
        return default_model()
    except Exception:  # noqa: BLE001 — le choix de la console est un confort, jamais une panne
        return ""


class OllamaLLM:
    def __init__(self, model: Optional[str] = None, base_url: Optional[str] = None,
                 timeout: float = 180.0, seed: int = 7):
        # Ordre : modèle demandé > AUTOCORP_MODEL > modèle activé dans la console > qwen2.5:3b.
        self.model = model or os.getenv("AUTOCORP_MODEL") or _console_default() or "qwen2.5:3b"
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434")).rstrip("/")
        host = urlparse(self.base_url).hostname
        if host not in LOCAL_HOSTS:
            raise LLMError(f"AUTOCORP est hors ligne : hôte LLM non local refusé ({host})")
        self.timeout = timeout
        self.seed = seed
        self._client = httpx.Client(timeout=timeout)

    def ensure_available(self) -> None:
        """Vérifie que le modèle est DÉJÀ installé. Ne lance jamais de téléchargement."""
        try:
            tags = self._client.get(f"{self.base_url}/api/tags").json().get("models", [])
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"Ollama injoignable sur {self.base_url} : {e}") from e
        names = {m.get("name") for m in tags}
        if self.model not in names:
            raise LLMError(f"Modèle '{self.model}' absent. Installés : {sorted(n for n in names if n)}. "
                           "AUTOCORP ne télécharge rien pendant l'exécution.")

    def chat_json(self, system: str, user: str, max_tokens: int = 300) -> LLMResult:
        payload = {
            "model": self.model, "stream": False, "format": "json",
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0, "seed": self.seed, "num_predict": max_tokens},
        }
        t0 = time.monotonic()
        try:
            r = self._client.post(f"{self.base_url}/api/chat", json=payload)
            r.raise_for_status()
        except Exception as e:  # noqa: BLE001
            raise LLMError(f"Appel Ollama échoué : {e}") from e
        body = r.json()
        raw = (body.get("message") or {}).get("content", "")
        try:
            data = json.loads(raw)
            if not isinstance(data, dict):
                data = None
        except json.JSONDecodeError:
            data = None
        return LLMResult(data=data, raw=raw,
                         prompt_tokens=int(body.get("prompt_eval_count") or 0),
                         completion_tokens=int(body.get("eval_count") or 0),
                         ms=int((time.monotonic() - t0) * 1000), model=self.model)
