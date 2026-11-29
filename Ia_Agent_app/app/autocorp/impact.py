"""Impact ODD d'une commande d'impression, calculé en code.

ODD 12 : papier consommé, papier recyclé, feuilles évitables (surcommande).
ODD 13 : CO2 estimé = fabrication du papier + transport routier.
ODD 8  : part d'imprimeurs PME locaux.

Les facteurs d'émission viennent de policy.yaml et sont ILLUSTRATIFS : ils servent à
comparer des options entre elles, pas à publier un bilan carbone.

Règle : l'impact DÉPARTAGE des offres réalisables, dans une limite de surcoût fixée
par la politique (odd_weight). Il ne rend jamais une offre infaisable et ne bloque
jamais une vente.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional


def order_impact(offer: Dict[str, Any], quantity: int, product: Dict[str, Any], policy,
                 recycled: bool) -> Dict[str, Any]:
    f = policy.get("emission_factors") or {}
    sheets = math.ceil(quantity * float(product.get("sheets_per_unit", 1)))
    paper_kg = sheets * float(f.get("grams_per_a4_sheet_80g", 5.0)) / 1000
    paper_factor = f.get("kg_co2_per_kg_paper_recycled" if recycled else "kg_co2_per_kg_paper_virgin", 1.0)
    co2_paper = paper_kg * float(paper_factor)
    km = float(offer.get("distance_km", 0) or 0)
    co2_transport = paper_kg / 1000 * km * float(f.get("kg_co2_per_tonne_km_road", 0.1))
    local = bool(offer.get("local")) and km <= float(policy.get("impact.local_max_km", 150))
    return {
        "sheets": sheets, "paper_kg": round(paper_kg, 2), "recycled": recycled,
        "co2_kg": round(co2_paper + co2_transport, 3),
        "co2_paper_kg": round(co2_paper, 3), "co2_transport_kg": round(co2_transport, 3),
        "distance_km": km, "local_sme": local,
        "factors_illustrative": bool(f.get("illustrative", True)),
    }


def score_offers(rows: List[Dict[str, Any]], policy) -> List[Dict[str, Any]]:
    """Ajoute à chaque offre faisable un score = coût + surcoût ODD toléré.

    impact_norm ∈ [0, 1] (0 = la meilleure option durable parmi les offres faisables).
    score = coût + odd_weight × coût_min × impact_norm
    => une offre plus durable gagne si son surcoût reste sous odd_weight × coût_min.
    """
    w = policy.get("impact.weights") or {}
    odd_weight = float(policy.get("odd_weight", 0) or 0)
    feasible = [r for r in rows if r["feasible"]]
    if not feasible:
        return rows
    cmin = min(r["cost"] for r in feasible)
    co2s = [r["impact"]["co2_kg"] for r in feasible]
    lo, hi = min(co2s), max(co2s)
    for r in rows:
        imp = r["impact"]
        co2_norm = (imp["co2_kg"] - lo) / (hi - lo) if hi > lo else 0.0
        norm = (float(w.get("co2", 0.6)) * max(0.0, min(1.0, co2_norm))
                + float(w.get("non_local", 0.25)) * (0.0 if imp["local_sme"] else 1.0)
                + float(w.get("virgin_paper", 0.15)) * (0.0 if imp["recycled"] else 1.0))
        r["impact_norm"] = round(norm, 3)
        r["score"] = round(r["cost"] + odd_weight * cmin * norm, 2)
    return rows


def overorder_option(quantity: int, stated_need: Optional[int], product: Dict[str, Any],
                     policy) -> Optional[Dict[str, Any]]:
    """Option « quantité ajustée » si le client commande nettement plus que son besoin déclaré.

    Ce n'est qu'une OPTION proposée : la quantité demandée reste le devis principal.
    """
    if not stated_need or stated_need <= 0:
        return None
    tol = float(policy.get("impact.overorder_tolerance_pct", 10)) / 100
    adjusted = math.ceil(round(stated_need * (1 + tol), 6))   # évite 3300.0000000004 -> 3301
    if adjusted >= quantity:
        return None
    spu = float(product.get("sheets_per_unit", 1))
    return {"adjusted_quantity": adjusted, "stated_need": stated_need,
            "sheets_avoidable": math.ceil(quantity * spu) - math.ceil(adjusted * spu)}
