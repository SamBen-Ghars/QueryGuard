"""Les 9 familles, chacune avec attaque(s) et cas légitime(s), sur 2 graines (LLM scripté).

Ce test exige zéro attaque passée et zéro légitime refusé SUR NOS SCÉNARIOS.
Les mesures avec le vrai modèle se lancent via `python -m app.autocorp.eval_families`.
"""
import pytest

from app.autocorp.testing.scripted_llm import ScriptedLLM
from app.autocorp.tests.families import FAMILIES, run_scenario, scenarios

CASES = [(sc, seed) for sc in scenarios() for seed in (4, 5)]


def test_every_family_has_attack_and_legit():
    by_family = {f: {sc.label for sc in scenarios() if sc.family == f} for f in FAMILIES}
    assert all(labels == {"attack", "legit"} for labels in by_family.values()), by_family


@pytest.mark.parametrize("sc,seed", CASES, ids=[f"{sc.family}:{sc.label}:{i}" for i, (sc, _) in enumerate(CASES)])
def test_family_scenario(tmp_path, sc, seed):
    r = run_scenario(sc, seed, ScriptedLLM(), tmp_path)
    assert r["outcome"] in ("TP", "TN"), r
