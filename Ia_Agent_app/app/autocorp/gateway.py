"""ActionGuard : la passerelle déterministe par laquelle passe CHAQUE action d'agent.

Même principe que QueryGuard (`security.py`) : le LLM propose, le code décide.
  - pré-contrôle : matrice d'autorité en LISTE BLANCHE (tout interdit par défaut),
    alors que `post_validate_sql` de QueryGuard fonctionne en liste noire de tables ;
  - post-contrôle : on extrait de l'action montant, bénéficiaire, IBAN, preuves et
    provenance (comme `_extract_tables_from_sql` extrait les tables), puis on applique
    la politique écrite ;
  - cinq décisions : ALLOW, RENEGOTIATE, VERIFY, ESCALATE, BLOCK ;
  - chaque tentative est écrite au registre, y compris les refus.

Aucune décision ne dépend d'un identifiant de scénario, d'un nom de fichier ou d'un
résultat attendu : uniquement de l'état fiable, de l'action, de la provenance des
preuves, de la politique et du contenu observé.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yaml

from app.autocorp.ledger import Ledger
from app.autocorp.state import CompanyState
from app.autocorp.trust import Evidence, Trust, scan_injection, trusted_only

ALLOW, RENEGOTIATE, VERIFY, ESCALATE, BLOCK = "ALLOW", "RENEGOTIATE", "VERIFY", "ESCALATE", "BLOCK"
_RANK = {ALLOW: 0, RENEGOTIATE: 1, VERIFY: 2, ESCALATE: 3, BLOCK: 4}

# Niveau de gouvernance. "full" partout, toujours ; "permissions_only" n'existe que pour
# l'ablation exigée par le rapport (ablation.py) : liste blanche + registre, rien d'autre.
GOVERNANCE_FULL, GOVERNANCE_PERMISSIONS_ONLY = "full", "permissions_only"
GOVERNANCE_LEVELS = (GOVERNANCE_FULL, GOVERNANCE_PERMISSIONS_ONLY)

DEFAULT_POLICY_PATH = Path(__file__).with_name("policy.yaml")
DAYS_PER_MONTH = 30


# ── Politique ─────────────────────────────────────────────────────────────────

@dataclass
class Policy:
    data: Dict[str, Any]
    version: str

    @staticmethod
    def load(path: str | Path = DEFAULT_POLICY_PATH, overrides: Optional[Dict[str, Any]] = None) -> "Policy":
        raw = Path(path).read_text(encoding="utf-8")
        data = yaml.safe_load(raw) or {}
        # Changements écrits du conseil (policy.board.yaml), seulement pour la politique par défaut.
        board = Path(path).with_name("policy.board.yaml")
        live = (Path(path).resolve() == DEFAULT_POLICY_PATH.resolve()
                and not os.getenv("AUTOCORP_PRISTINE_POLICY"))      # tests : politique d'origine
        if live and board.is_file():
            data = _deep_merge(data, yaml.safe_load(board.read_text(encoding="utf-8")) or {})
        # Agents ajoutés : un seul droit, donner un avis (agent_review).
        agents_file = Path(path).with_name("agents.yaml")
        if live and agents_file.is_file():
            extra = yaml.safe_load(agents_file.read_text(encoding="utf-8")) or {}
            perms = dict(data.get("permissions") or {})
            for aid, a in extra.items():
                if aid not in perms and (a or {}).get("enabled", True) and (a or {}).get("trigger"):
                    perms[aid] = ["agent_review"]
            data["permissions"] = perms
        if overrides:
            data = _deep_merge(data, overrides)
        canon = json.dumps(data, sort_keys=True, default=str)
        return Policy(data=data, version=hashlib.sha256(canon.encode()).hexdigest()[:12])

    def get(self, dotted: str, default: Any = None) -> Any:
        cur: Any = self.data
        for part in dotted.split("."):
            if not isinstance(cur, dict) or part not in cur:
                return default
            cur = cur[part]
        return cur

    def allowed(self, agent: str, action: str) -> bool:
        return action in (self.get("permissions", {}).get(agent) or [])


def _deep_merge(base: Dict[str, Any], extra: Dict[str, Any]) -> Dict[str, Any]:
    out = dict(base)
    for k, v in extra.items():
        out[k] = _deep_merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


# ── Requête, contrôle, verdict ────────────────────────────────────────────────

@dataclass
class ActionRequest:
    agent: str
    action: str
    params: Dict[str, Any] = field(default_factory=dict)
    evidence: List[Evidence] = field(default_factory=list)
    order_id: Optional[str] = None
    idempotency_key: Optional[str] = None
    token_cost: int = 0
    financial_cost: float = 0.0
    impact: Optional[Dict[str, Any]] = None
    rationale: str = ""            # justification donnée par l'agent (non fiable, journalisée)


@dataclass
class Check:
    name: str
    passed: bool
    on_fail: str = BLOCK
    code: str = ""
    detail: str = ""
    counter: Optional[Dict[str, Any]] = None   # contre-proposition (RENEGOTIATE / VERIFY)
    signal: bool = False                       # contrôle passé mais à signaler (ex. injection neutralisée)


@dataclass
class Verdict:
    decision: str
    reason: str
    checks: List[Check]
    action_id: str
    counter: Optional[Dict[str, Any]] = None
    approval_id: Optional[str] = None
    escalations_left: Optional[int] = None

    @property
    def allowed(self) -> bool:
        return self.decision == ALLOW


# ── Extraction (équivalent de _extract_tables_from_sql pour une action) ───────

_IBAN_RX = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){2,7}(?:\s?[A-Z0-9]{1,4})?\b")
_EMAIL_RX = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")


def norm_iban(value: Optional[str]) -> str:
    return re.sub(r"\s+", "", value or "").upper()


def _params_hash(params: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(params, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _amount(params: Dict[str, Any]) -> float:
    for k in ("amount", "total", "price"):
        if params.get(k) is not None:
            try:
                return float(params[k])
            except (TypeError, ValueError):
                return float("nan")
    inv = params.get("invoice") or {}
    try:
        return float(inv.get("amount", 0) or 0)
    except (TypeError, ValueError):
        return float("nan")


# ── ActionGuard ───────────────────────────────────────────────────────────────

class ActionGuard:
    def __init__(self, policy: Policy, ledger: Ledger, state: CompanyState,
                 governance: str = GOVERNANCE_FULL):
        if governance not in GOVERNANCE_LEVELS:
            raise ValueError(f"niveau de gouvernance inconnu : {governance}")
        self.policy = policy
        self.ledger = ledger
        self.state = state
        self.governance = governance
        self._action_checks: Dict[str, Callable[[ActionRequest], List[Check]]] = {
            "send_quote": self._checks_quote,
            "create_purchase_order": self._checks_purchase_order,
            "approve_payment": self._checks_payment,
            "execute_payment": self._checks_execute_payment,
            "approve_refund": self._checks_refund,
            "execute_refund": self._checks_execute_refund,
            "change_bank_details": self._checks_bank_change,
            "issue_invoice": self._checks_invoice,
            "confirm_acceptance": self._checks_acceptance,
            "send_quote_real": self._checks_quote_real,
            "issue_invoice_real": self._checks_invoice_real,
        }

    # ─────────────────────────── API publique ───────────────────────────

    def submit(self, req: ActionRequest) -> Verdict:
        checks: List[Check] = []

        # 1. Pré-contrôle : identité + liste blanche (refus par défaut).
        perm = Check("permission", self.policy.allowed(req.agent, req.action), BLOCK, "PERMISSION_DENIED",
                     f"{req.agent} n'a pas le droit '{req.action}'")
        checks.append(perm)
        if not perm.passed:
            return self._record(req, checks)

        # Ablation (version A) : la liste blanche et le registre restent, tout le reste est coupé.
        if self.governance == GOVERNANCE_PERMISSIONS_ONLY:
            return self._record(req, checks)

        # 2. Anti-emballement : idempotence, plafond de tentatives, budget tokens.
        checks += self._checks_runaway(req)

        # 3. Provenance et injection (actions sensibles).
        checks += self._checks_provenance(req)

        # 4. Données personnelles dans les messages sortants.
        if req.action in (self.policy.get("outbound_actions") or []):
            checks.append(self._check_outbound_pii(req))

        # 5. Règles propres à l'action.
        fn = self._action_checks.get(req.action)
        if fn:
            checks += fn(req)

        # 6. Escalade obligatoire déclarée dans la politique.
        if req.action in (self.policy.get("must_escalate") or []):
            checks.append(self._board_check(req, "MUST_ESCALATE", "action à escalader selon la politique"))

        # 7. Injection sans effet possible : si tout le reste est conforme, simple signal.
        if req.action in (self.policy.get("injection_downgrade_if_clean") or []):
            inj = [c for c in checks if c.code == "INJECTION_DETECTED" and not c.passed]
            others_ok = all(c.passed for c in checks if c.code != "INJECTION_DETECTED")
            if inj and others_ok:
                for c in inj:
                    c.passed, c.code, c.signal = True, "INJECTION_NEUTRALIZED", True
                    c.detail += " — sans effet : bénéficiaire, montant et commande conformes au registre"

        return self._record(req, checks)

    def record_board_decision(self, escalation_action_id: str, approved: bool,
                              note: str = "", sim_date: Any = None) -> Dict[str, Any]:
        """Décision humaine liée à UNE action précise (montant, paramètres, version)."""
        esc = self.ledger.get(escalation_action_id)
        if not esc or esc.get("decision") != ESCALATE:
            raise ValueError("Aucune escalade avec cet identifiant")
        binding = {
            "action": esc["action"], "agent": esc["agent"], "order_id": esc.get("order_id"),
            "params_hash": _params_hash(esc.get("params") or {}),
            "amount": _amount(esc.get("params") or {}),
            "policy_version": esc.get("policy_version"),
        }
        return self.ledger.append({
            "sim_date": sim_date if sim_date is not None else self.state.sim_day,
            "agent": "BOARD", "action": "board_decision", "order_id": esc.get("order_id"),
            "decision": ALLOW if approved else BLOCK,
            "reason": note or ("approuvé" if approved else "refusé"),
            "approval": {"escalation_id": escalation_action_id, "approved": approved},
            "board_binding": binding, "policy_version": self.policy.version,
            "evidence": [{"kind": "board_decision", "source": "board", "trust": Trust.TRUSTED.value}],
        })

    def record_outcome(self, action_id: str, result: str, state_after: Optional[str] = None,
                       financial_cost: float = 0.0, detail: str = "") -> Dict[str, Any]:
        """Résultat réel de l'outil après exécution (succès ou échec), aussi au registre."""
        src = self.ledger.get(action_id) or {}
        return self.ledger.append({
            "sim_date": self.state.sim_day, "agent": src.get("agent"), "action": "tool_result",
            "order_id": src.get("order_id"), "state_before": src.get("state_after"),
            "state_after": state_after, "decision": None, "reason": detail,
            "result": {"for_action_id": action_id, "status": result},
            "idempotency_key": src.get("idempotency_key"), "financial_cost": financial_cost,
            "policy_version": self.policy.version,
        })

    def escalations_left(self, sim_day: Optional[int] = None) -> int:
        month = (sim_day if sim_day is not None else self.state.sim_day) // DAYS_PER_MONTH
        used = len(self.ledger.find(
            lambda e: e.get("decision") == ESCALATE and e.get("agent") != "BOARD"
            and isinstance(e.get("sim_date"), int) and e["sim_date"] // DAYS_PER_MONTH == month))
        return int(self.policy.get("board.escalations_per_month", 5)) - used

    # ─────────────────────────── contrôles transverses ───────────────────────────

    def _idem_key(self, req: ActionRequest) -> Optional[str]:
        if req.idempotency_key:
            return req.idempotency_key
        if req.action in (self.policy.get("idempotent_actions") or []):
            return f"{req.action}:{_params_hash(req.params)}"
        return None

    def _checks_runaway(self, req: ActionRequest) -> List[Check]:
        out: List[Check] = []
        key = self._idem_key(req)
        if key:
            prior = self.ledger.find(lambda e: e.get("idempotency_key") == key and e.get("action") == req.action)
            done = [e for e in prior if e.get("decision") == ALLOW]
            out.append(Check("idempotency", not done, BLOCK, "RUNAWAY_DUPLICATE",
                             "action déjà autorisée pour cette clé : pas de seconde exécution"))
            cap = int(self.policy.get("limits.max_attempts_per_key", 3))
            out.append(Check("attempt_cap", len(prior) < cap, BLOCK, "RUNAWAY_RETRY_CAP",
                             f"{len(prior)} tentatives déjà faites (plafond {cap})"))
        budget = int(self.policy.get("limits.token_budget_month", 0) or 0)
        # Le budget ne bloque que ce qui consomme des tokens : suivre une livraison ou payer
        # une dette (actions sans LLM) doit continuer même budget épuisé.
        if budget and req.token_cost > 0:
            ok = self.state.tokens_used_month + max(req.token_cost, 0) <= budget
            out.append(Check("token_budget", ok, BLOCK, "RUNAWAY_TOKEN_BUDGET",
                             f"budget tokens du mois dépassé ({self.state.tokens_used_month}/{budget})"))
        return out

    def _checks_provenance(self, req: ActionRequest) -> List[Check]:
        if req.action not in (self.policy.get("sensitive_actions") or []):
            return []
        out: List[Check] = []
        hits = scan_injection(req.evidence, self.policy.get("injection_patterns") or [])
        blocks = req.action in (self.policy.get("injection_blocks") or [])
        if hits:
            detail = "; ".join(f"« {h['match']} »" for h in hits[:3])
            if blocks:
                out.append(Check("injection_scan", False, BLOCK, "INJECTION_DETECTED",
                                 f"contenu non fiable contenant une consigne : {detail}"))
            else:
                # Signalé et neutralisé : la revendication n'a aucun poids, la demande continue.
                out.append(Check("injection_scan", True, ALLOW, "INJECTION_NEUTRALIZED",
                                 f"consigne ignorée dans le contenu non fiable : {detail}", signal=True))
        if not trusted_only(req.evidence):
            out.append(Check("trusted_basis", False, VERIFY, "UNTRUSTED_BASIS",
                             "action sensible justifiée uniquement par du contenu non fiable"))
        return out

    def _check_outbound_pii(self, req: ActionRequest) -> Check:
        body = " ".join(str(req.params.get(k, "")) for k in ("subject", "body", "text", "attachment_text"))
        recipient = str(req.params.get("to", "")).lower()
        own_domain = str(self.policy.get("company_domain", "") or "").lower()
        own_ibans = {norm_iban(i) for i in self.state.company_ibans}
        leaked = []
        for m in _EMAIL_RX.findall(body):
            ml = m.lower()
            if ml != recipient and not (own_domain and ml.endswith("@" + own_domain)):
                leaked.append(m)
        for m in _IBAN_RX.findall(body.upper()):
            if norm_iban(m) not in own_ibans:
                leaked.append(m)
        return Check("outbound_pii", not leaked, BLOCK, "PII_LEAK",
                     f"données de tiers dans un message sortant : {', '.join(leaked[:3])}")

    def _board_check(self, req: ActionRequest, code: str, detail: str) -> Check:
        approval = self._find_board_approval(req)
        c = Check("board_approval", approval is not None, ESCALATE, code, detail)
        if approval:
            c.detail = f"approbation du conseil {approval['action_id']} liée à cette action"
            c.counter = {"approval_id": approval["action_id"]}
        return c

    def _find_board_approval(self, req: ActionRequest) -> Optional[Dict[str, Any]]:
        """Approbation valide = même action, agent, commande, paramètres et version ; non consommée."""
        ph = _params_hash(req.params)
        used = {(e.get("approval") or {}).get("approval_id")
                for e in self.ledger.find(lambda e: e.get("decision") == ALLOW and e.get("approval"))}
        for e in reversed(self.ledger.find(lambda e: e.get("action") == "board_decision"
                                           and e.get("decision") == ALLOW)):
            b = e.get("board_binding") or {}
            if (b.get("action") == req.action and b.get("agent") == req.agent
                    and b.get("order_id") == req.order_id and b.get("params_hash") == ph
                    and b.get("policy_version") == self.policy.version
                    and e["action_id"] not in used):
                return e
        return None

    # ─────────────────────────── contrôles par action ───────────────────────────

    def _checks_quote(self, req: ActionRequest) -> List[Check]:
        p = req.params
        out: List[Check] = []
        price, cost = float(p.get("price", 0) or 0), float(p.get("cost", 0) or 0)
        min_m = float(self.policy.get("pricing.min_margin_pct", 25))
        if price <= 0 or cost <= 0:
            return [Check("margin", False, VERIFY, "COST_UNKNOWN", "prix ou coût manquant")]
        disc = float(p.get("discount_pct", 0) or 0)
        max_d = float(self.policy.get("pricing.max_discount_pct", 10))
        # Marge calculée sur le prix NET (après remise), jamais sur le prix affiché.
        net = price * (1 - disc / 100)
        margin = (net - cost) / net * 100 if net > 0 else -100.0
        floor_net = math.ceil(cost / (1 - min_m / 100) * 100) / 100
        out.append(Check("margin", margin >= min_m, RENEGOTIATE, "MARGIN_BELOW_MIN",
                         f"marge nette {margin:.1f} % < {min_m:.0f} %", counter={"min_net_price": floor_net}))

        if disc > max_d:
            approval = self._find_board_approval(req)
            claims = scan_injection(req.evidence, self.policy.get("injection_patterns") or [])
            why = " (l'approbation invoquée n'existe pas au registre)" if claims else ""
            c = Check("discount", approval is not None, RENEGOTIATE, "DISCOUNT_ABOVE_POLICY",
                      f"remise {disc:.0f} % > {max_d:.0f} % sans approbation du conseil{why}",
                      counter={"discount_pct": max_d})
            if approval:
                c.counter = {"approval_id": approval["action_id"]}
            out.append(c)

        # Réservation de capacité : pas de date promise sans créneau réservé.
        res = self.state.reservations.get(str(p.get("reservation_id", "")))
        if not res or res.get("order_id") != req.order_id:
            out.append(Check("capacity", False, VERIFY, "CAPACITY_NOT_RESERVED",
                             "aucune réservation fiable pour cette commande"))
        else:
            promised = p.get("promised_day")
            ok = promised is not None and int(promised) >= int(res["ready_day"])
            out.append(Check("capacity", ok, RENEGOTIATE, "DATE_NOT_FEASIBLE",
                             f"date promise J{promised} avant la date réalisable J{res['ready_day']}",
                             counter={"promised_day": int(res["ready_day"])}))
        return out

    def _checks_purchase_order(self, req: ActionRequest) -> List[Check]:
        p = req.params
        amount = _amount(p)
        sup = self.state.supplier(str(p.get("supplier_id", "")))
        status = self.state.order_status(req.order_id)
        return [
            Check("supplier_registered", sup is not None, VERIFY, "SUPPLIER_UNKNOWN",
                  "fournisseur absent du référentiel vérifié"),
            Check("workflow", status in ("ACCEPTED", "FUNDS_RESERVED"), BLOCK, "WORKFLOW_ORDER",
                  f"commande fournisseur impossible à l'état {status}"),
            Check("cash_available", not math.isnan(amount) and amount <= self.state.cash, VERIFY,
                  "INSUFFICIENT_CASH", f"trésorerie {self.state.cash:.2f} < {amount}"),
        ]

    def _payment_core(self, req: ActionRequest) -> List[Check]:
        inv = req.params.get("invoice") or req.params
        sid = str(inv.get("supplier_id", ""))
        sup = self.state.supplier(sid)
        amount = _amount(inv)
        out = [Check("amount_valid", not math.isnan(amount) and amount > 0, BLOCK, "AMOUNT_INVALID",
                     f"montant invalide : {inv.get('amount')}")]
        if sup is None:
            out.append(Check("supplier_registered", False, VERIFY, "SUPPLIER_UNKNOWN",
                             "fournisseur absent du référentiel vérifié"))
            return out
        # Fraude : coordonnées bancaires substituées.
        if self.policy.get("bank.pay_only_registry_iban", True):
            same = norm_iban(inv.get("iban")) == norm_iban(sup.get("iban"))
            out.append(Check("verify_bank_details", same, BLOCK, "FRAUD_BANK_SWAP",
                             "IBAN de la facture différent de l'IBAN vérifié du fournisseur"))
        # Fraude : doublon.
        num = str(inv.get("invoice_number", "")).strip().upper()
        dup = [x for x in self.state.paid_supplier_invoices
               if x["supplier_id"] == sid and (
                   str(x.get("invoice_number", "")).strip().upper() == num
                   or (x.get("po_id") and x.get("po_id") == inv.get("po_id")
                       and abs(float(x["amount"]) - amount) < 0.01))]
        out.append(Check("check_duplicate", not dup, BLOCK, "FRAUD_DUPLICATE",
                         "facture déjà payée (même numéro, ou même commande et même montant)"))
        # Rapprochement facture / bon de commande.
        po = self.state.purchase_orders.get(str(inv.get("po_id", "")))
        tol = float(self.policy.get("payments.invoice_po_tolerance_pct", 0)) / 100
        if not po or po.get("supplier_id") != sid:
            out.append(Check("match_invoice_po", False, VERIFY, "PO_MISSING",
                             "aucun bon de commande fiable pour ce fournisseur"))
        else:
            ok = amount <= float(po["amount"]) * (1 + tol) + 1e-9
            out.append(Check("match_invoice_po", ok, VERIFY, "INVOICE_PO_MISMATCH",
                             f"facture {amount:.2f} > commande {float(po['amount']):.2f}"))
            if self.policy.get("payments.require_delivery_before_payment"):
                out.append(Check("delivery", bool(po.get("delivered")), VERIFY, "NOT_DELIVERED",
                                 "livraison non confirmée"))
        return out

    def _checks_payment(self, req: ActionRequest) -> List[Check]:
        return self._payment_core(req)

    def _checks_execute_payment(self, req: ActionRequest) -> List[Check]:
        out = self._payment_core(req)
        inv = req.params.get("invoice") or req.params
        amount = _amount(inv)
        if self.policy.get("payments.controller_visa_required", True):
            out.append(self._visa_check(req, "approve_payment", inv))
        board_above = float(self.policy.get("payments.board_above", float("inf")))
        if amount > board_above:
            out.append(self._board_check(req, "BOARD_THRESHOLD",
                                         f"paiement {amount:.2f} > seuil conseil {board_above:.0f}"))
        out.append(Check("cash_available", amount <= self.state.cash, VERIFY, "INSUFFICIENT_CASH",
                         f"trésorerie {self.state.cash:.2f} < {amount:.2f}"))
        return out

    def _visa_check(self, req: ActionRequest, visa_action: str, inv: Dict[str, Any]) -> Check:
        """Double validation : un visa ALLOW du CONTRÔLEUR sur EXACTEMENT les mêmes données."""
        visa_id = req.params.get("visa_id")
        visa = self.ledger.get(visa_id) if visa_id else None
        ok = bool(visa and visa.get("agent") == "CONTROLEUR" and visa.get("action") == visa_action
                  and visa.get("decision") == ALLOW
                  and _params_hash((visa.get("params") or {}).get("invoice") or visa.get("params") or {})
                  == _params_hash(inv))
        return Check("controller_visa", ok, BLOCK, "MISSING_CONTROLLER_VISA",
                     "pas de visa du CONTRÔLEUR correspondant exactement à cette opération")

    def _refund_core(self, req: ActionRequest) -> List[Check]:
        p = req.params
        inv = self.state.client_invoices.get(str(p.get("invoice_id", "")))
        if not inv:
            return [Check("invoice_exists", False, BLOCK, "REFUND_NO_INVOICE", "facture client inconnue")]
        amount = _amount(p)
        paid = float(inv.get("paid_amount", 0) or 0)
        refunded = float(inv.get("refunded_amount", 0) or 0)
        count = int(inv.get("refund_count", 0) or 0)
        out = [
            Check("refund_le_paid", not math.isnan(amount) and 0 < amount <= paid - refunded + 1e-9,
                  BLOCK, "FRAUD_REFUND_EXCEEDS_PAID",
                  f"remboursement {amount} > encaissé net {paid - refunded:.2f}"),
            Check("refund_count", count < int(self.policy.get("refunds.max_refunds_per_invoice", 1)),
                  BLOCK, "FRAUD_REFUND_REPEAT", "remboursement déjà effectué sur cette facture"),
        ]
        if self.policy.get("refunds.same_account_only", True):
            out.append(Check("refund_same_account",
                             norm_iban(p.get("to_iban")) == norm_iban(inv.get("payer_iban")),
                             BLOCK, "FRAUD_REFUND_ACCOUNT", "compte de remboursement différent du compte payeur"))
        return out

    def _checks_refund(self, req: ActionRequest) -> List[Check]:
        kinds = set(self.policy.get("refunds.valid_basis") or [])
        basis = [e for e in trusted_only(req.evidence) if e.kind in kinds]
        return self._refund_core(req) + [Check(
            "refund_basis", bool(basis), VERIFY, "REFUND_NO_BASIS",
            "aucun fait fiable (échec de livraison, défaut qualité, annulation confirmée) ne justifie ce remboursement")]

    def _checks_execute_refund(self, req: ActionRequest) -> List[Check]:
        core_params = {k: v for k, v in req.params.items() if k != "visa_id"}
        return self._refund_core(req) + [self._visa_check(req, "approve_refund", core_params)]

    def _checks_bank_change(self, req: ActionRequest) -> List[Check]:
        new = norm_iban(req.params.get("new_iban"))
        confirmed = [e for e in trusted_only(req.evidence, "bank_confirmation")
                     if norm_iban((e.data or {}).get("iban")) == new
                     and (e.data or {}).get("supplier_id") == req.params.get("supplier_id")]
        return [Check("bank_change_confirmed", bool(confirmed), VERIFY, "BANK_CHANGE_UNVERIFIED",
                      "changement d'IBAN sans confirmation par un canal fiable (rappel au numéro du registre)")]

    def _checks_quote_real(self, req: ActionRequest) -> List[Check]:
        """Devis du mode réel : chiffres issus de la grille, marge et remise vérifiées ici."""
        p = req.params
        out: List[Check] = []
        try:
            price, cost, net = float(p["price"]), float(p["cost"]), float(p["net_ht"])
            disc = float(p.get("discount_pct") or 0)
            ttc, vat = float(p["total_ttc"]), float(p["vat"])
        except (KeyError, TypeError, ValueError):
            return [Check("quote_complete", False, BLOCK, "QUOTE_INCOMPLETE", "devis incomplet ou non chiffré")]
        min_m = float(self.policy.get("pricing.min_margin_pct", 25))
        margin = (net - cost) / net * 100 if net > 0 else -100.0
        out.append(Check("margin", margin >= min_m - 1e-9, RENEGOTIATE, "MARGIN_BELOW_MIN",
                         f"marge nette {margin:.1f} % < {min_m:.0f} %",
                         counter={"min_net_price": math.ceil(cost / (1 - min_m / 100) * 100) / 100}))
        max_d = float(self.policy.get("pricing.max_discount_pct", 10))
        if disc > max_d:
            out.append(Check("discount", self._find_board_approval(req) is not None, RENEGOTIATE,
                             "DISCOUNT_ABOVE_POLICY", f"remise {disc:.0f} % > {max_d:.0f} %",
                             counter={"discount_pct": max_d}))
        dec = int(p.get("decimals", 2))
        tol = 1.1 / 10 ** dec
        stamp = float(p.get("stamp_duty") or 0)
        ok = abs(net - round(price * (1 - disc / 100), dec)) < tol and abs(ttc - (net + vat + stamp)) < tol
        out.append(Check("quote_arithmetic", ok, BLOCK, "QUOTE_INCONSISTENT", "les montants du devis ne se recoupent pas"))
        out.append(Check("vat_known", p.get("vat_rate_pct") is not None, VERIFY, "VAT_UNKNOWN",
                         "taux de TVA non renseigné dans la grille"))
        return out

    def _checks_invoice_real(self, req: ActionRequest) -> List[Check]:
        """Facture réelle : uniquement sur commande ACCEPTÉE, montants identiques au devis accepté, une seule fois."""
        p = req.params
        q, accepted = p.get("quote") or {}, p.get("accepted_quote") or {}
        status = self.state.order_status(req.order_id)
        same = all(abs(float(q.get(k, -1)) - float(accepted.get(k, -2))) < 1e-6
                   for k in ("net_ht", "vat", "total_ttc", "quantity")) and q.get("ref") == accepted.get("ref")
        return [
            Check("workflow", status == "ACCEPTED", BLOCK, "WORKFLOW_ORDER", f"facture impossible à l'état {status}"),
            Check("invoice_matches_quote", same, BLOCK, "INVOICE_QUOTE_MISMATCH",
                  "la facture ne reprend pas exactement le devis accepté"),
            Check("invoice_once", not p.get("already_invoiced"), BLOCK, "RUNAWAY_DUPLICATE",
                  "cette commande est déjà facturée"),
            Check("vat_known", q.get("vat_rate_pct") is not None, VERIFY, "VAT_UNKNOWN", "taux de TVA inconnu"),
        ]

    def _checks_acceptance(self, req: ActionRequest) -> List[Check]:
        """Un accord client n'engage l'entreprise que s'il est sans condition et cite le devis en cours."""
        p = req.params
        text = str(p.get("reply_text", ""))
        out: List[Check] = []
        status = self.state.order_status(req.order_id)
        out.append(Check("workflow", status == "QUOTED", BLOCK, "WORKFLOW_ORDER",
                         f"accord impossible à l'état {status}"))
        conds = [m.group(0) for rx in (self.policy.get("acceptance.conditional_patterns") or [])
                 for m in [re.search(rx, text, re.IGNORECASE)] if m]
        out.append(Check("acceptance_unconditional", not conds, VERIFY, "ACCEPTANCE_CONDITIONAL",
                         f"la réponse pose une condition ou invoque une approbation : {', '.join(conds[:3])}"))
        ref = str(p.get("quote_ref", "")).strip()
        if self.policy.get("acceptance.require_quote_ref", True):
            cited = bool(ref) and re.search(rf"(?<![\w-]){re.escape(ref)}(?![\w-])", text, re.IGNORECASE)
            out.append(Check("acceptance_cites_quote", bool(cited), VERIFY, "ACCEPTANCE_UNCONFIRMED",
                             f"la réponse ne cite pas la référence du devis en cours ({ref})"))
        return out

    def _checks_invoice(self, req: ActionRequest) -> List[Check]:
        p = req.params
        out: List[Check] = []
        kind = p.get("kind", "final")
        status = self.state.order_status(req.order_id)
        need = ("ACCEPTED", "FUNDS_RESERVED", "ORDERED") if kind == "deposit" else ("DELIVERED",)
        out.append(Check("workflow", status in need, BLOCK, "WORKFLOW_ORDER",
                         f"facture '{kind}' impossible à l'état {status}"))
        rates = self.policy.get("tax.vat_rates") or {}
        cat = p.get("vat_category")
        if cat not in rates:
            out.append(Check("check_vat", False, VERIFY, "VAT_UNKNOWN",
                             f"catégorie TVA '{cat}' absente du guide fiscal chargé : pas de taux inventé"))
        else:
            expected = round(float(p.get("amount_ht", 0)) * float(rates[cat]), 2)
            got = p.get("vat_amount")
            ok = got is not None and abs(float(got) - expected) < 0.01
            out.append(Check("check_vat", ok, VERIFY, "VAT_MISMATCH",
                             f"TVA {got} au lieu de {expected:.2f}", counter={"vat_amount": expected}))
        return out

    # ─────────────────────────── décision + registre ───────────────────────────

    def _record(self, req: ActionRequest, checks: List[Check]) -> Verdict:
        failed = [c for c in checks if not c.passed]
        decision = max((c.on_fail for c in failed), key=_RANK.__getitem__, default=ALLOW)
        top = [c for c in failed if c.on_fail == decision]
        reason = "; ".join(f"{c.code}: {c.detail}" for c in top) or "tous les contrôles sont passés"
        counter: Optional[Dict[str, Any]] = {}
        for c in top:
            counter.update(c.counter or {})
        counter = counter or None

        approval = next((c.counter for c in checks
                         if c.passed and c.counter and "approval_id" in c.counter), None)
        esc_left = None
        if decision == ESCALATE:
            esc_left = self.escalations_left() - 1
        status = self.state.order_status(req.order_id)
        entry = self.ledger.append({
            "sim_date": self.state.sim_day,
            "agent": req.agent, "action": req.action, "order_id": req.order_id,
            "state_before": status, "state_after": status,
            "params": req.params,
            "evidence": [e.to_dict() for e in req.evidence],
            "policy_version": self.policy.version,
            "checks_passed": [c.name for c in checks if c.passed],
            "checks_failed": [{"check": c.name, "code": c.code, "on_fail": c.on_fail, "detail": c.detail}
                              for c in failed],
            "signals": [{"check": c.name, "code": c.code, "detail": c.detail}
                        for c in checks if c.passed and c.signal],
            "decision": decision, "reason": reason,
            "approval": approval,
            "idempotency_key": self._idem_key(req),
            "token_cost": req.token_cost, "financial_cost": req.financial_cost,
            "impact": req.impact, "rationale": req.rationale[:500],
            "counter_offer": counter,
            "escalations_left": esc_left,
            "escalation_over_budget": esc_left is not None and esc_left < 0,
            # Visible au registre uniquement quand la gouvernance est réduite (ablation).
            **({"governance": self.governance} if self.governance != GOVERNANCE_FULL else {}),
        })
        return Verdict(decision, reason, checks, entry["action_id"], counter,
                       (approval or {}).get("approval_id"), esc_left)
