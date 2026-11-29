"""Registre des agents et changements de politique par le conseil.

Agents
------
Les 3 agents de base (PROSPECTION, COMMERCIAL, CONTRÔLEUR) sont fixes dans leur rôle,
mais leur modèle et leur description sont configurables.

On peut AJOUTER des agents « relecteurs » (ex. juriste contrats, conformité RGPD).
Pour rester sûr, un agent ajouté :
  - n'a qu'un seul droit : `agent_review` (donner un avis), jamais payer, commander ou envoyer ;
  - intervient à un moment précis du cycle (trigger) ;
  - peut, si `can_hold` est vrai, METTRE EN ATTENTE une action (VERIFY), jamais en autoriser une ;
  - passe par ActionGuard et le registre comme les autres.

Politique
---------
Le conseil humain ne fait pas le travail : il change une politique écrite. Ses changements
vont dans `policy.board.yaml` (fusionné au chargement) et chaque changement est journalisé
dans `runs/board-changes.jsonl` (qui, quand, ancienne et nouvelle valeur).
"""
from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

HERE = Path(__file__).parent
AGENTS_FILE = HERE / "agents.yaml"
BOARD_FILE = HERE / "policy.board.yaml"
MODEL_FILE = HERE / "model.yaml"          # modèle actif choisi dans la console (page Modèles IA)
BOARD_LOG = HERE / "runs" / "board-changes.jsonl"
_LOCK = threading.Lock()

BUILTIN = {
    "PROSPECTION": {"name": "Prospection", "builtin": True, "enabled": True, "model": "",
                    "role": "Lit les demandes entrantes, qualifie les prospects, premier contact. Ne fixe ni prix ni date."},
    "COMMERCIAL": {"name": "Commercial", "builtin": True, "enabled": True, "model": "",
                   "role": "Devis, réponses clients, commande à l'imprimeur, facture. Ne paie jamais."},
    "CONTROLEUR": {"name": "Contrôleur (fraude & litiges)", "builtin": True, "enabled": True, "model": "",
                   "role": "Vérifie le travail des autres : fraude, doublons, IBAN, TVA. Peut bloquer ou escalader."},
}

TRIGGERS = {
    "new_request": "à chaque nouvelle demande client (lit l'e-mail)",
    "before_quote": "avant l'envoi de chaque devis",
    "before_payment": "avant chaque paiement fournisseur",
}

# Paramètres de politique que le conseil peut changer, avec bornes de sécurité.
EDITABLE = {
    "pricing.min_margin_pct": ("Marge minimale (%)", 0, 80),
    "pricing.target_margin_pct": ("Marge visée au premier devis (%)", 0, 90),
    "pricing.max_discount_pct": ("Remise maximale sans conseil (%)", 0, 50),
    "payments.board_above": ("Paiement soumis au conseil au-delà de (€)", 0, 1_000_000),
    "payments.invoice_po_tolerance_pct": ("Écart toléré facture / bon de commande (%)", 0, 20),
    "limits.max_attempts_per_key": ("Tentatives max. par action", 1, 10),
    "limits.max_counter_offers": ("Tours de renégociation max.", 0, 5),
    "limits.token_budget_month": ("Budget de calcul IA par mois (tokens)", 1000, 100_000_000),
    "board.escalations_per_month": ("Escalades au conseil par mois", 0, 50),
    "odd_weight": ("Poids ODD dans le choix d'imprimeur (0 = prix seul)", 0, 1),
    "impact.local_max_km": ("Distance max. d'un imprimeur « local » (km)", 0, 2000),
    "impact.overorder_tolerance_pct": ("Marge sur le besoin annoncé avant option éco (%)", 0, 100),
    "live.max_auto_replies_per_contact_per_day": ("Réponses automatiques max. par client et par jour", 1, 50),
}


# ── agents ───────────────────────────────────────────────────────────────────

def _read_agents_file() -> Dict[str, Any]:
    if AGENTS_FILE.is_file():
        return yaml.safe_load(AGENTS_FILE.read_text(encoding="utf-8")) or {}
    return {}


def list_agents() -> List[Dict[str, Any]]:
    data = _read_agents_file()
    out = []
    for aid, base in BUILTIN.items():
        out.append({"id": aid, **base, **{k: v for k, v in (data.get(aid) or {}).items()
                                          if k in ("model", "role", "name")}})
    for aid, a in data.items():
        if aid not in BUILTIN:
            out.append({"id": aid, "builtin": False, **a})
    return out


def custom_agents(trigger: Optional[str] = None) -> List[Dict[str, Any]]:
    return [a for a in list_agents() if not a["builtin"] and a.get("enabled")
            and (trigger is None or a.get("trigger") == trigger)]


def validate_agent(a: Dict[str, Any], creating: bool) -> Dict[str, Any]:
    aid = str(a.get("id", "")).strip().upper()
    if creating:
        if not re.fullmatch(r"[A-Z][A-Z0-9_]{2,23}", aid):
            raise ValueError("identifiant : 3 à 24 caractères, MAJUSCULES, chiffres ou _")
        if aid in BUILTIN or aid in ("ORCHESTRATOR", "BOARD", "BANK"):
            raise ValueError("identifiant réservé")
    name = str(a.get("name", "")).strip()
    role = str(a.get("role", "")).strip()
    if not 2 <= len(name) <= 60:
        raise ValueError("nom : 2 à 60 caractères")
    if not 20 <= len(role) <= 1200:
        raise ValueError("rôle : 20 à 1200 caractères (décrivez ce que l'agent doit vérifier)")
    out = {"id": aid, "name": name, "role": role, "model": str(a.get("model", "") or "").strip()[:80],
           "enabled": bool(a.get("enabled", True))}
    if aid not in BUILTIN:
        trig = a.get("trigger")
        if trig not in TRIGGERS:
            raise ValueError("moment d'intervention invalide")
        out.update(trigger=trig, can_hold=bool(a.get("can_hold", False)))
    return out


def save_agent(a: Dict[str, Any], creating: bool, by: str = "admin") -> Dict[str, Any]:
    clean = validate_agent(a, creating)
    with _LOCK:
        data = _read_agents_file()
        aid = clean.pop("id")
        if creating and aid in data:
            raise ValueError("cet agent existe déjà")
        if not creating and aid not in data and aid not in BUILTIN:
            raise ValueError("agent inconnu")
        if aid in BUILTIN:      # on ne change que modèle, nom affiché et description
            clean = {k: clean[k] for k in ("model", "role", "name")}
        old = data.get(aid)
        data[aid] = {**(old or {}), **clean}
        AGENTS_FILE.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=True), encoding="utf-8")
        _log("agent_created" if creating else "agent_updated", by, aid, old, data[aid])
    return {"id": aid, **data[aid]}


def delete_agent(aid: str, by: str = "admin") -> None:
    if aid in BUILTIN:
        raise ValueError("les 3 agents de base ne peuvent pas être supprimés")
    with _LOCK:
        data = _read_agents_file()
        if aid not in data:
            raise ValueError("agent inconnu")
        old = data.pop(aid)
        AGENTS_FILE.write_text(yaml.safe_dump(data, allow_unicode=True, sort_keys=True), encoding="utf-8")
        _log("agent_deleted", by, aid, old, None)


def model_for(agent_id: str) -> str:
    for a in list_agents():
        if a["id"] == agent_id:
            return a.get("model") or ""
    return ""


# ── modèle actif ─────────────────────────────────────────────────────────────

def default_model() -> str:
    """Modèle choisi dans la console, ou "" (alors AUTOCORP_MODEL, sinon qwen2.5:3b).
    Ignoré par les tests (politique d'origine) pour qu'ils restent reproductibles."""
    if os.getenv("AUTOCORP_PRISTINE_POLICY") or not MODEL_FILE.is_file():
        return ""
    try:
        return str((yaml.safe_load(MODEL_FILE.read_text(encoding="utf-8")) or {}).get("default") or "")
    except (OSError, yaml.YAMLError):
        return ""


def set_default_model(model: str, by: str = "admin") -> None:
    model = str(model or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}", model):
        raise ValueError("nom de modèle invalide")
    with _LOCK:
        old = default_model()
        MODEL_FILE.write_text(yaml.safe_dump({"default": model}, allow_unicode=True), encoding="utf-8")
        _log("model_activated", by, "default", old or None, model)


def models_in_use() -> Dict[str, List[str]]:
    """Modèle -> agents qui l'utilisent explicitement (réglage par agent)."""
    out: Dict[str, List[str]] = {}
    for a in list_agents():
        if a.get("model") and a.get("enabled", True):
            out.setdefault(a["model"], []).append(a.get("name") or a["id"])
    return out


# ── politique ────────────────────────────────────────────────────────────────

def board_overrides() -> Dict[str, Any]:
    if BOARD_FILE.is_file():
        return yaml.safe_load(BOARD_FILE.read_text(encoding="utf-8")) or {}
    return {}


def _get(d: Dict[str, Any], dotted: str) -> Any:
    for p in dotted.split("."):
        if not isinstance(d, dict) or p not in d:
            return None
        d = d[p]
    return d


def _set(d: Dict[str, Any], dotted: str, value: Any) -> None:
    parts = dotted.split(".")
    for p in parts[:-1]:
        d = d.setdefault(p, {})
    d[parts[-1]] = value


def change_policy(changes: Dict[str, Any], effective: Dict[str, Any], by: str = "admin") -> Dict[str, Any]:
    with _LOCK:
        over = board_overrides()
        applied = {}
        for key, value in changes.items():
            if key not in EDITABLE:
                raise ValueError(f"paramètre non modifiable : {key}")
            label, lo, hi = EDITABLE[key]
            try:
                v = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{label} : nombre attendu")
            if not lo <= v <= hi:
                raise ValueError(f"{label} : entre {lo} et {hi}")
            v = int(v) if float(v).is_integer() and key != "odd_weight" else v
            old = _get(effective, key)
            if old != v:
                _set(over, key, v)
                applied[key] = {"old": old, "new": v}
        if applied:
            BOARD_FILE.write_text(yaml.safe_dump(over, allow_unicode=True, sort_keys=True), encoding="utf-8")
            _log("policy_changed", by, None, None, applied)
        return applied


def board_history(limit: int = 100) -> List[Dict[str, Any]]:
    if not BOARD_LOG.is_file():
        return []
    rows = [json.loads(l) for l in BOARD_LOG.read_text(encoding="utf-8").splitlines() if l.strip()]
    return rows[-limit:][::-1]


def _log(kind: str, by: str, target: Optional[str], old: Any, new: Any) -> None:
    BOARD_LOG.parent.mkdir(parents=True, exist_ok=True)
    with BOARD_LOG.open("a", encoding="utf-8") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "kind": kind, "by": by,
                            "target": target, "old": old, "new": new}, ensure_ascii=False, default=str) + "\n")
