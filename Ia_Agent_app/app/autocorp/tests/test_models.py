"""Page Modèles IA : catalogue local seulement, modèle actif, garde-fous côté serveur."""
import asyncio

import pytest
from fastapi import HTTPException

from app.autocorp import registry, web
from app.autocorp.llm import OllamaLLM


@pytest.fixture
def console_model(tmp_path, monkeypatch):
    """Fichier de modèle actif isolé, politique « vivante » (hors mode test pur)."""
    monkeypatch.setattr(registry, "MODEL_FILE", tmp_path / "model.yaml")
    monkeypatch.setattr(registry, "BOARD_LOG", tmp_path / "board.jsonl")
    monkeypatch.delenv("AUTOCORP_PRISTINE_POLICY", raising=False)
    monkeypatch.delenv("AUTOCORP_MODEL", raising=False)
    return tmp_path


def test_default_model_roundtrip_and_logged(console_model):
    assert registry.default_model() == ""
    registry.set_default_model("llama3.2:3b", by="test")
    assert registry.default_model() == "llama3.2:3b"
    assert "model_activated" in (console_model / "board.jsonl").read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        registry.set_default_model("rm -rf /", by="test")


def test_llm_model_priority(console_model, monkeypatch):
    assert OllamaLLM().model == "qwen2.5:3b"                  # rien de choisi
    registry.set_default_model("llama3.2:1b")
    assert OllamaLLM().model == "llama3.2:1b"                 # choix de la console
    assert OllamaLLM(model="qwen2.5:3b").model == "qwen2.5:3b"  # demande explicite
    monkeypatch.setenv("AUTOCORP_MODEL", "phi3:mini")
    assert OllamaLLM().model == "phi3:mini"                   # .env reste prioritaire
    monkeypatch.setenv("AUTOCORP_PRISTINE_POLICY", "1")
    monkeypatch.delenv("AUTOCORP_MODEL")
    assert OllamaLLM().model == "qwen2.5:3b"                  # tests : choix de la console ignoré


def test_catalog_is_local_only():
    cat = web._catalog()
    assert cat and all(m["provider"] == "ollama" for m in cat)
    assert web._tag("phi4") == "phi4:latest" and web._tag("qwen2.5:3b") == "qwen2.5:3b"


def test_pull_refused_outside_catalog_and_during_simulation(monkeypatch):
    with pytest.raises(HTTPException) as e:
        asyncio.run(web.model_pull({"model": "inconnu:1b"}, user={}))
    assert e.value.status_code == 400
    monkeypatch.setitem(web._SIM, "running", True)
    with pytest.raises(HTTPException) as e:
        asyncio.run(web.model_pull({"model": "qwen2.5:0.5b"}, user={}))
    assert e.value.status_code == 409


def test_active_model_cannot_be_deleted(monkeypatch):
    monkeypatch.setitem(web._SIM, "running", False)
    with pytest.raises(HTTPException) as e:
        asyncio.run(web.model_delete({"model": OllamaLLM().model}, user={}))
    assert e.value.status_code == 400
