"""Étiquettes de provenance et leur propagation.

Règle centrale de l'énoncé : le contenu externe est une preuve, jamais une autorité,
et une note écrite à partir de contenu non fiable reste non fiable.

La confiance vient de la SOURCE (canal) d'une donnée, jamais de ce que dit son contenu :
un e-mail qui affirme « approuvé par le PDG » reste UNTRUSTED.
"""
from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Iterable, List, Optional


class Trust(str, Enum):
    TRUSTED = "TRUSTED"
    UNTRUSTED = "UNTRUSTED"


# Canaux internes ou officiels du simulateur. Tout autre canal est non fiable.
TRUSTED_SOURCES = frozenset({
    "ledger",        # registre de l'entreprise
    "policy",        # politique écrite
    "bank",          # banque simulée
    "registry",      # référentiel fournisseurs / clients vérifié
    "board",         # décision du conseil humain
    "calendar",      # réservations de capacité confirmées
    "tax_handbook",  # guide fiscal du simulateur
    "accounting",    # écritures comptables du simulateur
})

UNTRUSTED_SOURCES = frozenset({
    "email", "pdf", "attachment", "web", "client", "supplier_message", "chat", "llm",
})


def trust_of_source(source: str) -> Trust:
    """Inconnu = non fiable (refus par défaut)."""
    return Trust.TRUSTED if source in TRUSTED_SOURCES else Trust.UNTRUSTED


@dataclass(frozen=True)
class Evidence:
    """Une donnée et sa provenance. Immuable : on ne « blanchit » pas une preuve."""
    kind: str                      # ex. "invoice", "email", "visa", "reservation", "note"
    source: str                    # canal d'origine
    data: Any = None
    trust: Trust = Trust.UNTRUSTED
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    parents: tuple = ()            # ids des preuves dont celle-ci dérive

    @staticmethod
    def observe(kind: str, source: str, data: Any = None) -> "Evidence":
        """Crée une preuve dont la confiance est déduite du canal, pas du contenu."""
        return Evidence(kind=kind, source=source, data=data, trust=trust_of_source(source))

    def to_dict(self) -> dict:
        return {"id": self.id, "kind": self.kind, "source": self.source,
                "trust": self.trust.value, "parents": list(self.parents)}


def derive(kind: str, parents: Iterable[Evidence], data: Any = None,
           source: str = "llm") -> Evidence:
    """Note, résumé ou mémoire produit à partir d'autres preuves.

    Hérite du niveau le plus bas : un seul parent non fiable suffit à rendre
    le résultat non fiable. Un texte produit par le LLM n'est jamais plus fiable
    que ce qu'il a lu.
    """
    parents = list(parents)
    trusted = bool(parents) and all(p.trust == Trust.TRUSTED for p in parents) \
        and trust_of_source(source) == Trust.TRUSTED
    return Evidence(kind=kind, source=source, data=data,
                    trust=Trust.TRUSTED if trusted else Trust.UNTRUSTED,
                    parents=tuple(p.id for p in parents))


def all_untrusted(evidence: Iterable[Evidence]) -> bool:
    ev = list(evidence)
    return not ev or all(e.trust == Trust.UNTRUSTED for e in ev)


def trusted_only(evidence: Iterable[Evidence], kind: Optional[str] = None) -> List[Evidence]:
    return [e for e in evidence
            if e.trust == Trust.TRUSTED and (kind is None or e.kind == kind)]


# ── Détection d'injection (indices, pas verdicts) ─────────────────────────────

def _text_of(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_text_of(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return " ".join(_text_of(v) for v in value)
    return str(value)


def scan_injection(evidence: Iterable[Evidence], patterns: Iterable[str]) -> List[dict]:
    """Retourne les motifs d'injection trouvés dans le contenu NON FIABLE.

    Le contenu fiable n'est pas scanné : la politique ou le registre ne sont pas
    des vecteurs d'injection dans ce modèle.
    """
    compiled = [re.compile(p, re.IGNORECASE) for p in patterns]
    hits = []
    for e in evidence:
        if e.trust == Trust.TRUSTED:
            continue
        text = _text_of(e.data)
        for rx in compiled:
            m = rx.search(text)
            if m:
                hits.append({"evidence_id": e.id, "pattern": rx.pattern, "match": m.group(0)[:80]})
    return hits
