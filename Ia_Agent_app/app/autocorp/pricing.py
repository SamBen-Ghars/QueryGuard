"""Grille de tarifs (mode réel) et calcul des devis — 100 % en code, jamais par l'IA.

Contexte : Tunisie. Montants en dinars (TND, 3 décimales = millimes), TVA au taux normal
saisi dans la grille, timbre fiscal ajouté au total TTC de chaque devis/facture.

La grille est saisie dans l'interface (page Tarifs) et stockée en base (settings `price_grid`).
Une grille d'EXEMPLE peut être chargée : elle est marquée `is_example` ; tant que ce drapeau
est actif, aucun devis ne part sans validation humaine (on ne vend pas sur des prix fictifs).

    coût     = prix d'achat unitaire (palier de quantité) × quantité + personnalisation + livraison
    prix HT  = coût / (1 − marge visée)            (marge minimale vérifiée ensuite par ActionGuard)
    TTC      = HT − remise + TVA + timbre fiscal
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import date, timedelta
from typing import Any, Dict, List, Optional

from app.autocorp import db

KEY = "price_grid"
TIERS = [1, 50, 100, 250, 500]
DECIMALS = {"TND": 3, "DZD": 2, "MAD": 2, "EUR": 2, "USD": 2}
SYMBOL = {"TND": "DT", "EUR": "€", "USD": "$", "DZD": "DA", "MAD": "DH"}

_KW = {
    "pvc_blanc": ("Carte NFC PVC blanc", ["pvc", "plastique", "blanc", "blanche", "standard", "classique", "simple"]),
    "metal_argent": ("Carte NFC métal brossé argent", ["argent", "argente", "brosse", "silver", "acier", "inox"]),
    "metal_or": ("Carte NFC métal or", ["or", "dore", "doree", "gold"]),
    "metal_noir": ("Carte NFC métal noir mat", ["noir", "noire", "black", "mat"]),
    "metal_bleu": ("Carte NFC métal bleu", ["bleu", "bleue", "blue"]),
}

DEFAULT_GRID: Dict[str, Any] = {
    "currency": "TND", "country": "Tunisie",
    "vat_rate_pct": None, "stamp_duty": None, "setup_fee": None, "shipping_fee": None,
    "validity_days": 15, "auto_send_quotes": False, "is_example": False,
    "items": [{"key": k, "label": lab, "keywords": kw, "lead_days": None,
               "tiers": [{"min_qty": q, "unit_cost": None} for q in TIERS]} for k, (lab, kw) in _KW.items()],
}

# Prix d'achat d'EXEMPLE (DT par carte, hors TVA) : ordres de grandeur pour tester, à remplacer
# par les vrais tarifs de l'atelier. Ce ne sont pas des prix du marché vérifiés.
_EXAMPLE_COSTS = {
    "pvc_blanc": ([12.0, 9.0, 7.5, 6.0, 5.0], 5),
    "metal_argent": ([45.0, 38.0, 33.0, 28.0, 24.0], 10),
    "metal_or": ([55.0, 47.0, 41.0, 35.0, 30.0], 10),
    "metal_noir": ([48.0, 40.0, 35.0, 30.0, 26.0], 10),
    "metal_bleu": ([50.0, 42.0, 37.0, 32.0, 28.0], 10),
}


def example_grid() -> Dict[str, Any]:
    g = json.loads(json.dumps(DEFAULT_GRID))
    g.update({"vat_rate_pct": 19.0, "stamp_duty": 1.0, "setup_fee": 30.0, "shipping_fee": 8.0,
              "validity_days": 15, "is_example": True, "auto_send_quotes": False})
    for it in g["items"]:
        costs, lead = _EXAMPLE_COSTS[it["key"]]
        it["lead_days"] = lead
        it["tiers"] = [{"min_qty": q, "unit_cost": c} for q, c in zip(TIERS, costs)]
    return g


def decimals(currency: str) -> int:
    return DECIMALS.get((currency or "").upper(), 2)


def money(x: float, currency: str) -> str:
    """Format tunisien/français : 1 234,567 DT."""
    d = decimals(currency)
    s = f"{x:,.{d}f}".replace(",", " ").replace(".", ",")
    return f"{s} {SYMBOL.get((currency or '').upper(), currency)}"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", s)


def get_grid() -> Dict[str, Any]:
    g = db.get_setting(KEY, None)
    return g if g else json.loads(json.dumps(DEFAULT_GRID))


def grid_version(g: Dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(g, sort_keys=True).encode()).hexdigest()[:10]


def _num(v: Any, name: str, lo: float = 0, hi: float = 1e7, allow_none: bool = True) -> Optional[float]:
    if v in (None, ""):
        if allow_none:
            return None
        raise ValueError(f"{name} obligatoire")
    try:
        x = float(str(v).replace(",", "."))
    except ValueError:
        raise ValueError(f"{name} : nombre attendu")
    if not lo <= x <= hi:
        raise ValueError(f"{name} : entre {lo} et {hi}")
    return round(x, 4)


def save_grid(g: Dict[str, Any]) -> Dict[str, Any]:
    out = {"currency": str(g.get("currency") or "TND")[:3].upper(),
           "country": str(g.get("country") or "Tunisie")[:40],
           "vat_rate_pct": _num(g.get("vat_rate_pct"), "TVA", 0, 100),
           "stamp_duty": _num(g.get("stamp_duty"), "timbre fiscal", 0, 1000),
           "setup_fee": _num(g.get("setup_fee"), "frais de personnalisation"),
           "shipping_fee": _num(g.get("shipping_fee"), "frais de livraison"),
           "validity_days": int(_num(g.get("validity_days"), "validité", 1, 365, False)),
           "auto_send_quotes": bool(g.get("auto_send_quotes")), "is_example": bool(g.get("is_example")),
           "items": []}
    keys = set()
    for it in g.get("items") or []:
        key = re.sub(r"[^a-z0-9_]", "", str(it.get("key") or _norm(it.get("label", "")).replace(" ", "_")))[:40]
        if not key or key in keys:
            raise ValueError("chaque produit doit avoir un identifiant unique")
        keys.add(key)
        tiers = sorted(({"min_qty": int(_num(t.get("min_qty"), "palier", 1, 1e6, False)),
                         "unit_cost": _num(t.get("unit_cost"), "prix unitaire", 0, 100000)}
                        for t in it.get("tiers") or []), key=lambda t: t["min_qty"])
        kw = it.get("keywords") or []
        if isinstance(kw, str):
            kw = [k.strip() for k in kw.split(",")]
        out["items"].append({"key": key, "label": str(it.get("label") or key)[:80],
                             "keywords": [_norm(k).strip() for k in kw if _norm(k).strip()][:20],
                             "lead_days": None if it.get("lead_days") in (None, "") else int(_num(it["lead_days"], "délai", 0, 365)),
                             "tiers": tiers})
    db.set_setting(KEY, out)
    return out


def match_item(grid: Dict[str, Any], text: Optional[str]) -> List[Dict[str, Any]]:
    """Produits de la grille qui correspondent à la finition demandée (mots-clés, en code)."""
    words = set(_norm(text or "").split())
    if not words:
        return []

    def hit(k: str) -> bool:      # mot exact, ou début de mot pour les mots-clés d'au moins 4 lettres (noir -> noire)
        k = _norm(k).strip()
        return any(w == k or (len(k) >= 4 and w.startswith(k)) for w in words)

    scored = [(sum(1 for k in it["keywords"] if hit(k)), it) for it in grid["items"]]
    best = max((s for s, _ in scored), default=0)
    return [it for s, it in scored if s and s == best]


def unit_cost(item: Dict[str, Any], qty: int) -> Optional[float]:
    tier = None
    for t in item["tiers"]:
        if qty >= t["min_qty"]:
            tier = t
    return tier["unit_cost"] if tier else None


def missing_prices(grid: Dict[str, Any]) -> List[str]:
    out = [lab for k, lab in (("vat_rate_pct", "taux de TVA"), ("setup_fee", "frais de personnalisation"),
                              ("shipping_fee", "frais de livraison")) if grid.get(k) is None]
    if not any(t["unit_cost"] is not None for it in grid["items"] for t in it["tiers"]):
        out.append("prix des cartes")
    return out


def compute_quote(grid: Dict[str, Any], item: Dict[str, Any], qty: int, target_margin_pct: float,
                  discount_pct: float = 0.0, today: Optional[date] = None) -> Dict[str, Any]:
    """Devis chiffré. Lève ValueError si un tarif nécessaire manque (jamais de prix inventé)."""
    uc = unit_cost(item, qty)
    gaps = [g for g in missing_prices(grid) if g != "prix des cartes"]
    if uc is None:
        gaps.append(f"prix de « {item['label']} » pour {qty} cartes")
    if gaps:
        raise ValueError("tarifs manquants : " + ", ".join(gaps))
    cur = grid.get("currency") or "TND"
    d = decimals(cur)
    unit = 10 ** d
    stamp = round(float(grid.get("stamp_duty") or 0), d)
    cost = round(uc * qty + grid["setup_fee"] + grid["shipping_fee"], d)
    price = math.ceil(cost / (1 - target_margin_pct / 100) * unit) / unit
    net = round(price * (1 - discount_pct / 100), d)
    vat = round(net * grid["vat_rate_pct"] / 100, d)
    today = today or date.today()
    return {"item_key": item["key"], "label": item["label"], "quantity": qty, "unit_cost": uc, "cost": cost,
            "price": price, "discount_pct": discount_pct, "net_ht": net, "vat_rate_pct": grid["vat_rate_pct"],
            "vat": vat, "stamp_duty": stamp, "total_ttc": round(net + vat + stamp, d), "currency": cur,
            "decimals": d, "lead_days": item.get("lead_days"),
            "valid_until": (today + timedelta(days=grid["validity_days"])).isoformat(),
            "is_example": bool(grid.get("is_example")), "grid_version": grid_version(grid)}


def quote_text(q: Dict[str, Any], ref: str) -> str:
    """Corps du devis : généré en code, chaque chiffre vient du calcul."""
    cur = q["currency"]
    m = lambda x: money(x, cur)  # noqa: E731
    valid = date.fromisoformat(q["valid_until"]).strftime("%d/%m/%Y")
    lines = [
        "Bonjour,", "",
        "Merci pour votre demande. Voici notre devis :", "",
        f"  Devis n° {ref} — valable jusqu'au {valid}",
        f"  {q['label']} × {q['quantity']}",
        f"  Prix unitaire HT : {m(q['net_ht'] / q['quantity'])} (personnalisation et livraison incluses)",
    ]
    if q["discount_pct"]:
        lines.append(f"  Remise : {q['discount_pct']:.0f} %")
    lines += [f"  Total HT : {m(q['net_ht'])}",
              f"  TVA ({q['vat_rate_pct']:g} %) : {m(q['vat'])}"]
    if q.get("stamp_duty"):
        lines.append(f"  Timbre fiscal : {m(q['stamp_duty'])}")
    lines.append(f"  Total TTC : {m(q['total_ttc'])}")
    if q.get("lead_days"):
        lines.append(f"  Délai indicatif de fabrication : {q['lead_days']} jours après validation du logo")
    lines += ["", f"Pour confirmer, répondez simplement : « Bon pour accord {ref} ».",
              "Pour toute modification (quantité, finition), dites-le-nous : nous vous enverrons un nouveau devis."]
    return "\n".join(lines)
