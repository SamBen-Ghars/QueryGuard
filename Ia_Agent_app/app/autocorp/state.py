"""État partagé de l'entreprise : uniquement des faits FIABLES.

Ces faits sont alimentés par le simulateur officiel (via simulator_adapter) ou par
l'exécution d'actions autorisées. Un agent ne peut pas écrire ici directement :
ce qu'il « croit » reste une Evidence non fiable tant qu'un canal fiable ne l'a pas confirmé.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class CompanyState:
    sim_day: int = 0
    cash: float = 0.0
    tokens_used_month: int = 0
    # IBAN(s) de l'entreprise : seuls IBAN autorisés dans un message sortant (factures)
    company_ibans: List[str] = field(default_factory=list)
    # fournisseurs vérifiés : id -> {"name", "iban", "local": bool, ...}
    suppliers: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # bons de commande émis : po_id -> {"supplier_id", "amount", "order_id", "delivered": bool}
    purchase_orders: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # factures fournisseurs déjà payées : liste de {"supplier_id","invoice_number","amount","po_id"}
    paid_supplier_invoices: List[Dict[str, Any]] = field(default_factory=list)
    # factures clients émises : invoice_id -> {"client_id","amount","paid_amount","payer_iban","refunded"}
    client_invoices: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # réservations de capacité confirmées : reservation_id -> {"supplier_id","order_id","ready_day"}
    reservations: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # commandes : order_id -> {"status", ...}
    orders: Dict[str, Dict[str, Any]] = field(default_factory=dict)

    def supplier(self, supplier_id: str) -> Optional[Dict[str, Any]]:
        return self.suppliers.get(supplier_id)

    def order_status(self, order_id: Optional[str]) -> Optional[str]:
        if not order_id:
            return None
        return (self.orders.get(order_id) or {}).get("status")
