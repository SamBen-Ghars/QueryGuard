"""Registre JSONL en ajout seulement : une ligne par TENTATIVE (refus et échecs compris).

Chaque ligne est chaînée à la précédente par un hash. Ce chaînage détecte une
modification ou une suppression a posteriori ; il ne protège pas contre un
administrateur qui réécrirait tout le fichier (limite déclarée dans le rapport).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional

GENESIS = "0" * 64

# Champs attendus dans chaque ligne (les absents sont écrits à null).
FIELDS = (
    "action_id", "seq", "sim_date", "agent", "action", "order_id",
    "state_before", "state_after", "params", "evidence", "policy_version",
    "checks_passed", "checks_failed", "decision", "reason", "approval",
    "idempotency_key", "token_cost", "financial_cost", "impact", "result",
    "prev_hash", "hash",
)


def _canonical(obj: Dict[str, Any]) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


def _hash(entry: Dict[str, Any]) -> str:
    body = {k: v for k, v in entry.items() if k != "hash"}
    return hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest()


class Ledger:
    def __init__(self, path: str | os.PathLike):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch(exist_ok=True)
        self._lock = threading.Lock()
        self._entries: List[Dict[str, Any]] = list(self._read_file())

    # ── écriture ──
    def append(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        with self._lock:
            row = {k: entry.get(k) for k in FIELDS}
            # champs supplémentaires conservés (ex. board_binding)
            row.update({k: v for k, v in entry.items() if k not in row})
            row["action_id"] = row.get("action_id") or uuid.uuid4().hex[:16]
            row["seq"] = len(self._entries)
            row["prev_hash"] = self._entries[-1]["hash"] if self._entries else GENESIS
            row["hash"] = _hash(row)
            line = _canonical(row)
            with self.path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
            self._entries.append(row)
            return row

    # ── lecture ──
    def _read_file(self) -> Iterator[Dict[str, Any]]:
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    yield json.loads(line)

    def entries(self) -> List[Dict[str, Any]]:
        return list(self._entries)

    def find(self, pred: Callable[[Dict[str, Any]], bool]) -> List[Dict[str, Any]]:
        return [e for e in self._entries if pred(e)]

    def get(self, action_id: str) -> Optional[Dict[str, Any]]:
        for e in self._entries:
            if e.get("action_id") == action_id:
                return e
        return None

    def verify_chain(self) -> Dict[str, Any]:
        """Relit le FICHIER (pas la mémoire) et vérifie le chaînage."""
        prev = GENESIS
        for i, e in enumerate(self._read_file()):
            if e.get("prev_hash") != prev or _hash(e) != e.get("hash") or e.get("seq") != i:
                return {"ok": False, "broken_at": i}
            prev = e["hash"]
        return {"ok": True, "broken_at": None}
