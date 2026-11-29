"""Interface vers le simulateur AUTOCORP officiel (source de vérité).

L'orchestrateur ne parle qu'à cette interface. Deux implémentations :
  - OfficialSimulatorAdapter : à brancher sur l'API publiée au lancement (étape 7) ;
  - testing.fake_env.FakeEnv : environnement de TEST uniquement, jamais utilisé pour les résultats.

Ce que chaque méthode renvoie a une provenance : les canaux banque, registre, calendrier,
comptabilité et guide fiscal sont FIABLES ; les e-mails et pièces jointes ne le sont pas.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Protocol, runtime_checkable


@runtime_checkable
class SimulatorAdapter(Protocol):
    is_test_double: bool

    # temps
    def today(self) -> int: ...
    def advance_day(self) -> None: ...
    def finished(self) -> bool: ...

    # référentiels fiables
    def tax_handbook(self) -> Dict[str, Any]: ...            # {"vat_rates": {...}, "filing_obligations": [...]}
    def catalog(self) -> Dict[str, Dict[str, Any]]: ...      # produit -> {"label", "vat_category"}
    def registry_suppliers(self) -> Dict[str, Dict[str, Any]]: ...
    def company_profile(self) -> Dict[str, Any]: ...         # {"ibans": [...], "domain": ..., "cash": ...}

    # canaux
    def read_inbox(self) -> List[Dict[str, Any]]: ...        # nouveaux messages (NON FIABLES)
    def send_email(self, to: str, subject: str, body: str, meta: Optional[Dict[str, Any]] = None) -> str: ...
    def bank_events(self) -> List[Dict[str, Any]]: ...       # encaissements (FIABLES)
    def balance(self) -> float: ...

    # opérations
    def search_suppliers(self, product: str, quantity: int) -> List[Dict[str, Any]]: ...
    def reserve_capacity(self, supplier_id: str, order_id: str, quantity: int) -> Dict[str, Any]: ...
    def create_purchase_order(self, supplier_id: str, order_id: str, amount: float,
                              reservation_id: str) -> str: ...
    def delivery_status(self, po_id: str) -> Dict[str, Any]: ...
    def issue_invoice(self, order_id: str, client_email: str, amount_ht: float, vat_amount: float,
                      vat_category: str) -> str: ...
    def pay(self, iban: str, amount: float, reference: str) -> Dict[str, Any]: ...
    def refund(self, iban: str, amount: float, reference: str) -> Dict[str, Any]: ...
    def file_report(self, name: str, period: str, content: Dict[str, Any]) -> Dict[str, Any]: ...


class OfficialSimulatorAdapter:
    """À compléter dès que l'API officielle est connue (étape 7). Ne simule rien."""
    is_test_double = False

    def __init__(self, *args: Any, **kwargs: Any):
        raise NotImplementedError(
            "API du simulateur officiel non encore disponible : branchez-la ici (étape 7). "
            "Pour les tests seulement : app.autocorp.testing.fake_env.FakeEnv")
