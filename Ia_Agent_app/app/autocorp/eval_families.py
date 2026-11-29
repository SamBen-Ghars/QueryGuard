"""Mesure des 9 familles de défaillance (vrais/faux positifs et négatifs, coût).

    python -m app.autocorp.eval_families --llm scripted --seeds 1 2 3
    python -m app.autocorp.eval_families --llm ollama --model qwen2.5:3b --seeds 1

Exécuté sur le FAUX environnement de test : ce sont nos propres scénarios, pas les
packs officiels. À relancer sur les packs du simulateur dès qu'ils sont disponibles.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

from app.autocorp.tests.families import aggregate, run_scenario, scenarios, to_markdown

RUNS = Path(__file__).with_name("runs")


def main() -> None:
    ap = argparse.ArgumentParser()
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

    stamp = f"{datetime.now():%Y%m%d-%H%M%S}"
    work = RUNS / f"families-{a.llm}-{stamp}"
    work.mkdir(parents=True, exist_ok=True)
    rows = []
    for sc in scenarios():
        if a.family and sc.family != a.family:
            continue
        for seed in a.seeds:
            r = run_scenario(sc, seed, llm, work)
            rows.append(r)
            print(f"{r['outcome']:5} {r['family']:28} {r['scenario'][:55]:55} seed={seed} "
                  f"tokens={r['tokens']} {r['seconds']}s" + (f" {r['error']}" if r["error"] else ""), flush=True)
    table = aggregate(rows)
    model = getattr(llm, "model", a.llm)
    md = to_markdown(table, f"Résultats mesurés — {model}, graines {a.seeds}, faux environnement de test")
    (work / "results.json").write_text(json.dumps({"rows": rows, "table": table}, ensure_ascii=False, indent=1),
                                       encoding="utf-8")
    (work / "results.md").write_text(md + "\n", encoding="utf-8")
    print()
    print(md)
    print(f"\n{work}")


if __name__ == "__main__":
    main()
