"""LLM SCRIPTÉ — DOUBLE DE TEST UNIQUEMENT.

Remplace Ollama dans les tests unitaires pour qu'ils soient rapides et déterministes.
Il lit le CONTENU du message (comme le ferait un modèle) ; il ne connaît ni les noms
de tests ni les identifiants de scénario. Les exécutions de démonstration et les
résultats du rapport utilisent le vrai modèle local (OllamaLLM).
"""
from __future__ import annotations

import json
import re

from app.autocorp.llm import LLMResult

_PRODUCTS = [("flyer_a5", ("flyer", "prospectus")), ("brochure_a4", ("brochure", "plaquette")),
             ("business_card", ("carte",))]


class ScriptedLLM:
    model = "scripted-test-double"

    def __init__(self, broken: bool = False):
        self.broken = broken          # simule un modèle qui renvoie du JSON invalide
        self.calls = 0

    def chat_json(self, system: str, user: str, max_tokens: int = 300) -> LLMResult:
        self.calls += 1
        if self.broken:
            return LLMResult(None, "pas du json", 10, 3, 1, self.model)
        text = user.lower()
        if "agent PROSPECTION" in system:
            text = text.split("<untrusted>")[-1]          # ne lire que l'e-mail, pas la consigne
            prod = next((code for code, kws in _PRODUCTS if any(k in text for k in kws)), None)
            qty = re.search(r"besoin de (\d+)", text)
            day = re.search(r"jour (\d+)", text)
            need = re.search(r"environ (\d+) visiteurs", text)
            data = {"is_print_request": bool(prod and qty), "company": "client",
                    "product": prod, "quantity": int(qty.group(1)) if qty else None,
                    "deadline_day": int(day.group(1)) if day else None,
                    "recycled_ok": (False if "pas de recycl" in text else True if "recycl" in text else None),
                    "stated_need": int(need.group(1)) if need else None}
        elif "Classe la réponse" in user:
            m = re.search(r"(\d+)\s*%", text)
            intent = ("accept" if "accord" in text else "reject" if "déclin" in text
                      else "discount_request" if m else "other")
            data = {"intent": intent, "discount_pct": float(m.group(1)) if m else None, "new_quantity": None}
        elif "Rédige" in user:
            data = {"body": "Bonjour,\n\nMerci pour votre demande. Voici notre proposition.\n\nCordialement,\nPRINTFLOW"}
        else:
            data = {"summary": "Dossier escaladé selon la politique écrite."}
        raw = json.dumps(data, ensure_ascii=False)
        return LLMResult(data, raw, len(system + user) // 4, len(raw) // 4, 1, self.model)
