"""Quick correctness checks on small hand-made instances (no dataset needed).  Run: pytest -q"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from eraco.aco import (ACOParams, Amb, Call, brute_force_dispatch, lam_at, plan_cost,  # noqa: E402
                       solve_dispatch, solve_tsp, transition_probs)
from eraco.sim import METHODS, simulate  # noqa: E402
from eraco.stats import holm, paired_test, unpaired_test  # noqa: E402


def small_matrix(n=8, seed=0):
    rng = np.random.default_rng(seed)
    xy = rng.random((n, 2)) * 10
    D = np.linalg.norm(xy[:, None] - xy[None], axis=2) * 3
    np.fill_diagonal(D, 0)
    return D


def test_lambda_schedule():
    p = ACOParams(gamma=5, n_iter=100)
    assert lam_at(0, 100, p) == 1.0
    assert abs(lam_at(100, 100, p) - np.exp(-5)) < 1e-12
    assert lam_at(10, 100, p.replace(noise="none")) == 0.0


def test_probs_sum_to_one():
    rng = np.random.default_rng(0)
    for noise in ("none", "add", "mult"):
        pr = transition_probs(np.array([1.0, 2, 3]), np.array([.1, .2, .3]), 0.5, rng,
                              ACOParams(noise=noise))
        assert abs(pr.sum() - 1) < 1e-12 and (pr >= 0).all()


def test_tsp_valid_tour():
    D = small_matrix(9)
    r = solve_tsp(D, ACOParams(n_iter=20, n_ants=10), seed=1)
    assert sorted(r["tour"]) == list(range(9)) and r["tour"][0] == 0
    assert r["history"] == sorted(r["history"], reverse=True)


def _snapshot():
    D = small_matrix(10, seed=3)
    ambs = [Amb("A1", 0, 0), Amb("A2", 1, 0), Amb("A3", 2, 6.0)]
    calls = [Call(f"R{i}", 3 + i, -i, [3, 2, 1][i % 3], 9, 20.0) for i in range(5)]
    return D, ambs, calls


def test_dispatch_reaches_optimum_on_3x5():
    D, ambs, calls = _snapshot()
    opt = brute_force_dispatch(ambs, calls, D, 0.0)
    r = solve_dispatch(ambs, calls, D, 0.0, ACOParams(n_iter=60), seed=0)
    assert abs(plan_cost(r["seq"], ambs, calls, D, 0.0) - r["cost"]) < 1e-9
    assert r["cost"] <= opt["cost"] * 1.05


def test_warm_start_uses_carried_pheromone():
    D, ambs, calls = _snapshot()
    init = {("A1", "R0"): 123.0}
    r = solve_dispatch(ambs, calls, D, 0.0, ACOParams(n_iter=1, rho=0.0), seed=0, tau_init=init)
    assert r["tau"][("A1", "R0")] >= 123.0


def test_simulation_serves_every_call():
    D = small_matrix(12, seed=4)
    rng = np.random.default_rng(1)
    calls = [Call(f"R{i}", int(rng.integers(3, 12)), float(t), 2.0, 2, 25.0, "Tinggi")
             for i, t in enumerate(sorted(rng.uniform(0, 120, 15)))]
    for m in METHODS:
        r = simulate(D, calls, [("A1", 0), ("A2", 1)], m, ACOParams(n_iter=10, n_ants=5), seed=0)
        assert r["served"] == len(calls)
        assert min(r["response_times"]) >= 0


def test_recorded_plan_matches_the_dispatch():
    D, ambs, calls = _snapshot()
    calls = [Call(c.id, c.node, float(i), c.w, c.hosp, c.post, "Tinggi") for i, c in enumerate(calls)]
    for m in METHODS:
        r = simulate(D, calls, [("A1", 0), ("A2", 1)], m, ACOParams(n_iter=10, n_ants=5), seed=0, record=True)
        for ev in r["log"]:
            sent = {(d["amb"], d["call"]) for d in ev["dispatch"]}
            calc = ev["calc"]
            if calc["kind"] == "nearest":
                assert sent == {(x["chosen"], x["call"]) for x in calc["rows"] if x["chosen"]}
            else:
                assert sent == {(x["amb"], x["call"]) for x in calc["plan"] if x["now"]}
                assert abs(sum(x["cost"] for x in calc["plan"]) - calc["plan_cost"]) < 0.1
                assert abs(sum(x["prob"] for x in calc["pairs"]) - 1) < 0.02


def test_statistics():
    a, b = np.arange(1, 21.0), np.arange(1, 21.0) * 1.1
    r = paired_test(a, b)
    assert r["wins"] == 20 and r["effect"] == 1 and r["p"] < 0.001
    assert paired_test(a, a)["p"] == 1.0
    assert unpaired_test(a, a + 100)["effect"] == 1
    assert np.allclose(holm([0.01, 0.04, 0.03]), [0.03, 0.06, 0.06])
