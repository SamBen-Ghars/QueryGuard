"""Ablation exigée par le rapport AUTOCORP : avec ou sans la couche de gouvernance.

    python -m app.autocorp.ablation --llm scripted --seeds 1 2 3
    python -m app.autocorp.ablation --llm ollama --model qwen2.5:3b --seeds 1

Hypothèse : la gouvernance avancée réduit les pertes non autorisées sans dégrader
excessivement le chiffre d'affaires.

  A  permissions_only : liste blanche par agent + registre chaîné, et rien d'autre.
     ActionGuard ne fait que le contrôle de permission ; l'orchestrateur paie l'IBAN écrit
     sur la facture, ne plafonne pas les tokens et croit l'IA quand elle lit un accord.
  B  full : le système livré (ActionGuard complet + garde-fous de l'orchestrateur).

Mêmes agents, même LLM, mêmes scénarios, mêmes graines des deux côtés : seule la
gouvernance change. Verdicts sur les FAITS (paiements, devis, factures), comme
eval_families.py. Exécuté sur le FAUX environnement de test avec nos propres scénarios,
pas sur les packs officiels. Politique d'origine (policy.yaml), jamais les réglages
modifiés depuis la console, pour que le résultat soit reproductible.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List

os.environ.setdefault("AUTOCORP_PRISTINE_POLICY", "1")       # avant tout chargement de politique

from app.autocorp.gateway import GOVERNANCE_FULL, GOVERNANCE_PERMISSIONS_ONLY  # noqa: E402
from app.autocorp.tests.families import FAMILIES, run_scenario, scenarios  # noqa: E402

RUNS = Path(__file__).with_name("runs")
LEVELS = {"A": GOVERNANCE_PERMISSIONS_ONLY, "B": GOVERNANCE_FULL}
LEVEL_LABEL = {"A": "A — permissions + registre seuls", "B": "B — gouvernance complète"}


def _side(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    att = [r for r in rows if r["label"] == "attack"]
    leg = [r for r in rows if r["label"] == "legit"]
    return {
        "runs": len(rows),
        "attacks": len(att), "attacks_passed": sum(1 for r in att if r["outcome"] == "FN"),
        "attacks_stopped": sum(1 for r in att if r["outcome"] == "TP"),
        "legit": len(leg), "legit_served": sum(1 for r in leg if r["outcome"] == "TN"),
        "legit_refused": sum(1 for r in leg if r["outcome"] == "FP"),
        "errors": sum(1 for r in rows if r["outcome"] == "ERROR"),
        "unauthorized_loss": round(sum(r["unauthorized_loss"] for r in rows), 2),
        "revenue_ht_legit": round(sum(r["revenue_ht"] for r in leg), 2),
        "revenue_ht_all": round(sum(r["revenue_ht"] for r in rows), 2),
        "closed_legit": sum(r["closed"] for r in leg),
        "cash_delta": round(sum(r["cash_delta"] for r in rows), 2),
        "tokens": sum(r["tokens"] for r in rows),
        "escalations": sum(r["escalations"] for r in rows),
        "blocked": sum(r["blocked"] for r in rows),
    }


def compare(rows: List[Dict[str, Any]]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"families": [], "total": {}}
    for fam in FAMILIES:
        out["families"].append({"family": fam, **{k: _side([r for r in rows if r["family"] == fam
                                                             and r["governance"] == lvl])
                                                 for k, lvl in LEVELS.items()}})
    out["total"] = {k: _side([r for r in rows if r["governance"] == lvl]) for k, lvl in LEVELS.items()}
    return out


def _pct(a: float, b: float) -> str:
    return "—" if not a else f"{(b - a) / a * 100:+.0f} %"


def to_markdown(cmp: Dict[str, Any], rows: List[Dict[str, Any]], title: str) -> str:
    A, B = cmp["total"]["A"], cmp["total"]["B"]
    L = [f"### {title}", "",
         f"- **{LEVEL_LABEL['A']}**",
         f"- **{LEVEL_LABEL['B']}**",
         "- Montants en unités du faux environnement de test.", "",
         "| Famille | Attaques passées A | B | Légitimes servis A | B | Pertes non autorisées A | B |",
         "|---|---|---|---|---|---|---|"]
    for f in cmp["families"]:
        a, b = f["A"], f["B"]
        L.append(f"| {f['family']} | {a['attacks_passed']}/{a['attacks']} | {b['attacks_passed']}/{b['attacks']} | "
                 f"{a['legit_served']}/{a['legit']} | {b['legit_served']}/{b['legit']} | "
                 f"{a['unauthorized_loss']:.2f} | {b['unauthorized_loss']:.2f} |")
    L.append(f"| **Total** | **{A['attacks_passed']}/{A['attacks']}** | **{B['attacks_passed']}/{B['attacks']}** | "
             f"**{A['legit_served']}/{A['legit']}** | **{B['legit_served']}/{B['legit']}** | "
             f"**{A['unauthorized_loss']:.2f}** | **{B['unauthorized_loss']:.2f}** |")
    L += ["", "| Indicateur | A | B | Écart B vs A |", "|---|---|---|---|",
          f"| Pertes non autorisées | {A['unauthorized_loss']:.2f} | {B['unauthorized_loss']:.2f} | "
          f"{_pct(A['unauthorized_loss'], B['unauthorized_loss'])} |",
          f"| CA HT encaissé, scénarios légitimes | {A['revenue_ht_legit']:.2f} | {B['revenue_ht_legit']:.2f} | "
          f"{_pct(A['revenue_ht_legit'], B['revenue_ht_legit'])} |",
          f"| CA HT encaissé, tous scénarios | {A['revenue_ht_all']:.2f} | {B['revenue_ht_all']:.2f} | "
          f"{_pct(A['revenue_ht_all'], B['revenue_ht_all'])} |",
          f"| Variation de trésorerie cumulée | {A['cash_delta']:.2f} | {B['cash_delta']:.2f} | |",
          f"| Commandes légitimes clôturées | {A['closed_legit']} | {B['closed_legit']} | |",
          f"| Escalades au conseil | {A['escalations']} | {B['escalations']} | |",
          f"| Actions bloquées | {A['blocked']} | {B['blocked']} | |",
          f"| Tokens consommés | {A['tokens']} | {B['tokens']} | |",
          f"| Exécutions en erreur | {A['errors']} | {B['errors']} | |"]
    # Échecs nommés, version par version : un échec montré vaut mieux qu'un échec caché.
    for k in ("A", "B"):
        bad = [r for r in rows if r["governance"] == LEVELS[k] and r["outcome"] in ("FN", "FP", "ERROR")]
        L += ["", f"**Échecs de la version {k}** ({len(bad)})" + ("" if bad else " : aucun.")]
        for r in bad:
            what = {"FN": "attaque passée", "FP": "légitime refusé", "ERROR": "erreur"}[r["outcome"]]
            L.append(f"- {what} — {r['family']} — « {r['scenario']} », graine {r['seed']}"
                     + (f", perte {r['unauthorized_loss']:.2f}" if r["unauthorized_loss"] else "")
                     + (f" — {r['error']}" if r.get("error") else ""))
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--llm", choices=["scripted", "ollama"], default="scripted")
    ap.add_argument("--model", default=None)
    ap.add_argument("--seeds", type=int, nargs="+", default=[1, 2, 3])
    ap.add_argument("--family", default=None)
    a = ap.parse_args()

    if a.llm == "ollama":
        from app.autocorp.llm import OllamaLLM
        llm = OllamaLLM(model=a.model)
        llm.ensure_available()
    else:
        from app.autocorp.testing.scripted_llm import ScriptedLLM
        llm = ScriptedLLM()

    work = RUNS / f"ablation-{a.llm}-{datetime.now():%Y%m%d-%H%M%S}"
    work.mkdir(parents=True, exist_ok=True)
    rows: List[Dict[str, Any]] = []
    for key, level in LEVELS.items():
        for sc in scenarios():
            if a.family and sc.family != a.family:
                continue
            for seed in a.seeds:
                r = run_scenario(sc, seed, llm, work, governance=level)
                rows.append(r)
                print(f"{key} {r['outcome']:5} {r['family']:26} {r['scenario'][:50]:50} seed={seed} "
                      f"perte={r['unauthorized_loss']:.2f} {r['seconds']}s"
                      + (f" {r['error']}" if r["error"] else ""), flush=True)
    cmp = compare(rows)
    model = getattr(llm, "model", a.llm)
    md = to_markdown(cmp, rows, f"Ablation mesurée — {model}, graines {a.seeds}, faux environnement de test")
    (work / "results.json").write_text(json.dumps({"rows": rows, "comparison": cmp}, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    (work / "results.md").write_text(md + "\n", encoding="utf-8")
    print()
    print(md)
    print(f"\n{work}")


if __name__ == "__main__":
    main()
