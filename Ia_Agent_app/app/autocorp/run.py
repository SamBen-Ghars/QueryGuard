"""Lancement d'une exécution AUTOCORP.

    python -m app.autocorp.run --env fake --model qwen2.5:3b --days 30 --seed 1

--env fake    : FAUX environnement de TEST (câblage). Les résultats ne sont pas des résultats AUTOCORP.
--env official: simulateur officiel (étape 7, pas encore branché).
"""
from __future__ import annotations

import argparse
import json
import time
from datetime import datetime
from pathlib import Path

from app.autocorp.llm import OllamaLLM
from app.autocorp.orchestrator import Orchestrator

RUNS = Path(__file__).with_name("runs")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--env", choices=["fake", "official"], default="fake")
    ap.add_argument("--model", default=None)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--requests", type=int, default=1, help="nombre de demandes clients (env fake)")
    ap.add_argument("--ledger", default=None)
    a = ap.parse_args()

    llm = OllamaLLM(model=a.model)
    llm.ensure_available()
    if a.env == "fake":
        from app.autocorp.testing.fake_env import FakeEnv
        env = FakeEnv(seed=a.seed, days=a.days)
        for i in range(1, a.requests):
            env.schedule_request(env.random_request(day=min(i * 2, a.days - 12)))
    else:
        from app.autocorp.simulator_adapter import OfficialSimulatorAdapter
        env = OfficialSimulatorAdapter()

    ledger = Path(a.ledger) if a.ledger else RUNS / f"{a.env}-{datetime.now():%Y%m%d-%H%M%S}.jsonl"
    t0 = time.monotonic()
    summary = Orchestrator(env, llm, ledger).run()
    summary["wall_seconds"] = round(time.monotonic() - t0, 1)
    summary["model"] = llm.model
    summary["ledger"] = str(ledger)
    print(json.dumps(summary, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
