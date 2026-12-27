"""
Run experiments E1-E6 and write results/*.csv (shown in the dashboard's Results tab).

    python scripts/run_experiments.py            # full run (about 1 hour, uses half of the CPU threads)
    python scripts/run_experiments.py --quick    # small version, written to results/quick/
    python scripts/run_experiments.py --only E1 E2

E1  choose gamma (1 / 5 / 10) for each problem on TUNING data only -> results/best_gamma.json
E2  TSP: ACO vs ER-ACO gamma=1 vs ER-ACO best gamma            (Mann-Whitney U over seeds)
E3  Static dispatch, 4 sizes, same three methods, gap on 3x5   (Wilcoxon signed-rank over instances)
E4  Iteration budget T = 25 / 50 / 100 on TSP and dispatch 6x15
E5  Dynamic dispatch, 3 demand levels, 5 methods               (Wilcoxon signed-rank over days)
E6  Computation time, measured alone in one process, including brute force

The comparisons in E2-E5 never use the seeds, instances or days that chose gamma.
Several seeds on the same instance / day are reduced to their median before testing.
"""
from __future__ import annotations

import argparse
import itertools
import json
import math
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

for _v in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")              # one thread per worker process

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from eraco import (ACOParams, World, brute_force_dispatch, simulate, solve_dispatch,  # noqa: E402
                   solve_tsp, METHODS, METHOD_LABELS)
from eraco.stats import holm, paired_test, unpaired_test, verdict  # noqa: E402

RES = ROOT / "results"
BASE = ACOParams(n_ants=20, n_iter=100, alpha=1, beta=2, rho=0.1, noise="add", normalize=True)
GAMMAS = [1.0, 5.0, 10.0]
DYN_ITER = 30                                   # iterations per event in the dynamic simulation
SIZES = ["3x5", "5x10", "6x15", "8x20"]
TUNE_SEED = 10_000                              # tuning runs never share a seed with the comparison


def log(m):
    print(f"[{time.strftime('%H:%M:%S')}] {m}", flush=True)


# ------------------------------------------------------------------ jobs (run in worker processes)
_W = None


def world():
    global _W
    if _W is None:
        _W = World()
    return _W


def run_job(job):
    kind, info, p, seed = job["kind"], job["info"], job["p"], job["seed"]
    w = world()
    if kind == "tsp":
        idx = w.tsp_indices("all")
        r = solve_tsp(w.D[np.ix_(idx, idx)], p, seed=seed)
        return {**info, "seed": seed, "cost": r["length"], "stable_iter": r["stable_iter"]}
    if kind == "dispatch":
        ambs, calls, now = w.snapshot(info["snapshot"])
        r = solve_dispatch(ambs, calls, w.D, now, p, seed=seed)
        return {**info, "seed": seed, "cost": r["cost"], "stable_iter": r["stable_iter"]}
    if kind == "brute":
        ambs, calls, now = w.snapshot(info["snapshot"])
        return {**info, "optimum": brute_force_dispatch(ambs, calls, w.D, now)["cost"]}
    r = simulate(w.D, w.calls_window(info["day"], 0, 24), w.base_list(), info["method"], p,
                 seed=seed, carry=job["carry"])
    return {**info, "seed": seed, "calls": r["n_calls"], "events": r["events"], "cost": r["weighted_cost"],
            "mean_rt": r["mean_rt"], "p90_rt": r["p90_rt"], "kritis_rt": r["mean_rt_kritis"],
            "pct_within_15": r["pct_within_15"]}


def job(kind, info, p=BASE, seed=0, carry=0.5):
    return {"kind": kind, "info": info, "p": p, "seed": seed, "carry": carry}


def run_all(ex, jobs, name):
    t0, out = time.time(), []
    for i, r in enumerate(ex.map(run_job, jobs), 1):
        out.append(r)
        if i % max(1, len(jobs) // 10) == 0:
            log(f"  {name}: {i}/{len(jobs)} runs, {time.time() - t0:.0f}s")
    return pd.DataFrame(out)


def save(name, summary, runs=None, tests=None):
    summary.to_csv(RES / f"{name}_summary.csv", index=False)
    log(f"{name}:\n{summary.to_string(index=False)}\n")
    if runs is not None:
        runs.to_csv(RES / f"{name}_runs.csv", index=False)
    if tests is not None:
        tests.to_csv(RES / f"{name}_tests.csv", index=False)
        log(f"{name} tests:\n{tests.to_string(index=False)}\n")


def configs(g):
    out = [("ACO standard", BASE.replace(noise="none")), ("ER-ACO g=1", BASE.replace(gamma=1.0))]
    if g != 1:                                  # best gamma = 1 is the same method as the line above
        out.append((f"ER-ACO best g={g:g}", BASE.replace(gamma=g)))
    return out


def reduction(df, by, value="cost", base="ACO standard", col="config"):
    """% lower than the baseline mean within each group."""
    ref = df[df[col] == base].set_index(by)[value] if by else None
    if not by:
        b = df.loc[df[col] == base, value].iloc[0]
        return (b - df[value]) / b * 100
    key = pd.MultiIndex.from_frame(df[by]) if len(by) > 1 else df[by[0]]
    b = ref.reindex(key).to_numpy()
    return (b - df[value]) / b * 100


def add_holm(tests):
    """Holm correction inside each family of comparisons, then a plain-language verdict."""
    df = pd.DataFrame(tests)
    df["p_holm"] = np.nan
    for _, ix in df.groupby("family", sort=False).groups.items():
        df.loc[ix, "p_holm"] = holm(df.loc[ix, "p"])
    df["result"] = [verdict(e, p) for e, p in zip(df.effect, df.p_holm)]
    return df


# ------------------------------------------------------------------ experiments
def e1(ex, w, c):
    jobs = [job("tsp", {"problem": "tsp", "level": "", "gamma": g, "case": 0}, BASE.replace(gamma=g), TUNE_SEED + s)
            for g in GAMMAS for s in range(c["tsp_tune_seeds"])]
    snaps = [s for s in w.snapshots if s["split"] == "tune"]
    snaps = [s for size in SIZES for s in [x for x in snaps if x["size"] == size][:c["tune_snaps"]]]
    jobs += [job("dispatch", {"problem": "dispatch", "level": s["size"], "gamma": g, "case": s["id"], "snapshot": s["id"]},
                 BASE.replace(gamma=g), TUNE_SEED + k) for g in GAMMAS for s in snaps for k in range(c["seeds"])]
    jobs += [job("dynamic", {"problem": "dynamic", "level": lv, "gamma": g, "case": d, "day": d, "method": "warm_er_aco"},
                 BASE.replace(gamma=g, n_iter=DYN_ITER), TUNE_SEED + k, c["carry"])
             for g in GAMMAS for lv, ds in c["tune_days"].items() for d in ds for k in range(c["seeds"])]
    runs = run_all(ex, jobs, "E1")
    # each case counts equally: cost relative to that case's mean over the three gammas
    med = runs.groupby(["problem", "level", "case", "gamma"], sort=False).cost.median().reset_index()
    if (runs.problem == "tsp").any():           # TSP has one case: average its seeds
        t = runs[runs.problem == "tsp"].groupby("gamma").cost.mean()
        med.loc[med.problem == "tsp", "cost"] = med.loc[med.problem == "tsp", "gamma"].map(t)
    med["relative_cost"] = med.cost / med.groupby(["problem", "case"]).cost.transform("mean")
    sm = med.groupby(["problem", "gamma"], sort=False).agg(mean_cost=("cost", "mean"),
                                                           relative_cost=("relative_cost", "mean")).reset_index()
    best = {pr: float(d.loc[d.relative_cost.idxmin(), "gamma"]) for pr, d in sm.groupby("problem")}
    sm["chosen"] = ["best" if best[r.problem] == r.gamma else "" for r in sm.itertuples()]
    save("E1_gamma", sm, runs)
    (RES / "best_gamma.json").write_text(json.dumps(best, indent=2))
    return best


def e2(ex, w, c, g):
    runs = run_all(ex, [job("tsp", {"config": n}, p, s) for n, p in configs(g) for s in range(c["tsp_seeds"])], "E2")
    sm = runs.groupby("config", sort=False).agg(mean_tour_min=("cost", "mean"), std=("cost", "std"),
                                                best_tour_min=("cost", "min"), stable_iter=("stable_iter", "mean")).reset_index()
    sm["reduction_vs_aco_pct"] = reduction(sm, [], "mean_tour_min")
    v = {n: d.sort_values("seed").cost.to_numpy() for n, d in runs.groupby("config", sort=False)}
    tests = [{"family": "TSP", "A": a, "B": b, **unpaired_test(v[a], v[b])}
             for b, a in itertools.combinations(v, 2)]
    save("E2_tsp", sm, runs, add_holm(tests))


def e3(ex, w, c, g):
    snaps = [s for size in SIZES for s in [x for x in w.snapshots if x["size"] == size and x["split"] == "test"][:c["snaps"]]]
    info = lambda s, n: {"size": s["size"], "snapshot": s["id"], "config": n}  # noqa: E731
    runs = run_all(ex, [job("dispatch", info(s, n), p, k) for s in snaps for n, p in configs(g)
                        for k in range(c["seeds"])], "E3")
    opt = run_all(ex, [job("brute", {"snapshot": s["id"]}) for s in snaps if s["size"] == "3x5"], "E3 brute force")
    med = runs.groupby(["size", "snapshot", "config"], sort=False).agg(
        cost=("cost", "median"), stable_iter=("stable_iter", "mean")).reset_index()
    med["optimum"] = med.snapshot.map(opt.set_index("snapshot").optimum)
    med["gap_pct"] = (med.cost - med.optimum) / med.optimum * 100
    sm = med.groupby(["size", "config"], sort=False).agg(mean_cost=("cost", "mean"), std=("cost", "std"),
                                                         stable_iter=("stable_iter", "mean"),
                                                         gap_to_optimum_pct=("gap_pct", "mean")).reset_index()
    sm.insert(4, "reduction_vs_aco_pct", reduction(sm, ["size"], "mean_cost"))
    tests = []
    for size, d in med.groupby("size", sort=False):
        t = d.pivot(index="snapshot", columns="config", values="cost")
        names = [n for n, _ in configs(g)]
        tests += [{"family": size, "A": a, "B": b, **paired_test(t[a], t[b])} for b, a in itertools.combinations(names, 2)]
    save("E3_dispatch", sm, runs, add_holm(tests))


def e4(ex, w, c, gb):
    snaps = [x for x in w.snapshots if x["size"] == "6x15" and x["split"] == "test"][:c["snaps"]]
    jobs = []
    for T in (25, 50, 100):
        for i, (_, p) in enumerate(configs(gb["tsp"])):
            jobs += [job("tsp", {"problem": "TSP", "T": T, "config": configs(gb["tsp"])[i][0]}, p.replace(n_iter=T), s)
                     for s in range(c["tsp_seeds"])]
        for n, p in configs(gb["dispatch"]):
            jobs += [job("dispatch", {"problem": "Dispatch 6x15", "T": T, "config": n, "snapshot": s["id"]},
                         p.replace(n_iter=T), k) for s in snaps for k in range(c["seeds"])]
    runs = run_all(ex, jobs, "E4")
    sm = runs.groupby(["problem", "T", "config"], sort=False).agg(mean_cost=("cost", "mean")).reset_index()
    sm = sm.sort_values(["problem", "T"], ascending=[False, True], kind="stable").reset_index(drop=True)
    sm["reduction_vs_aco_pct"] = reduction(sm, ["problem", "T"], "mean_cost")
    save("E4_budget", sm, runs)


def e5(ex, w, c, g):
    p = BASE.replace(n_iter=DYN_ITER, gamma=g)
    # longest days first, so no worker is left alone with a big job at the end
    jobs = [job("dynamic", {"level": lv, "day": d, "method": m}, p, k, c["carry"])
            for lv, ds in sorted(c["test_days"].items(), reverse=True) for d in ds for m in METHODS
            for k in range(1 if m == "nearest" else c["seeds"])]
    runs = run_all(ex, jobs, "E5")
    cols = ["cost", "mean_rt", "p90_rt", "kritis_rt", "pct_within_15"]
    med = runs.groupby(["level", "day", "method"], sort=False)[cols].median().reset_index()
    sm = med.groupby(["level", "method"], sort=False)[cols].mean().reset_index().rename(columns={"cost": "weighted_cost"})
    order = {m: i for i, m in enumerate(METHODS)}
    sm = sm.sort_values(["level", "method"], key=lambda s: s.map(order) if s.name == "method" else s).reset_index(drop=True)
    sm["reduction_vs_nearest_pct"] = reduction(sm, ["level"], "weighted_cost", "nearest", "method")
    tests = []
    for lv, d in med.sort_values("level").groupby("level"):
        t = d.pivot(index="day", columns="method", values="cost")
        for b in ("warm_aco", "nearest", "cold_aco", "cold_er_aco"):
            tests.append({"family": "main" if b == "warm_aco" else "secondary", "level": lv,
                          "A": METHOD_LABELS["warm_er_aco"], "B": METHOD_LABELS[b], **paired_test(t["warm_er_aco"], t[b])})
    tests = add_holm(tests)
    sm["method"] = sm.method.map(METHOD_LABELS)
    save("E5_dynamic", sm, runs, tests.sort_values("family", kind="stable"))


def e6(w, c, gb):
    """Sequential and interleaved, so every method is timed under the same conditions."""
    rows, reps = [], c["time_reps"]
    idx = w.tsp_indices("all")
    D = w.D[np.ix_(idx, idx)]
    ms = lambda f: (lambda t: (f(), (time.perf_counter() - t) * 1000)[1])(time.perf_counter())  # noqa: E731
    solve_tsp(D, BASE.replace(n_iter=2))         # warm-up, not timed
    ambs, calls, now = w.snapshot(0)
    solve_dispatch(ambs, calls, w.D, now, BASE)
    for r in range(reps):
        for n, p in configs(gb["tsp"]):
            rows.append({"problem": f"TSP {len(idx)} nodes", "method": n, "ms": ms(lambda: solve_tsp(D, p, seed=r))})
        for size in SIZES:
            s = [x for x in w.snapshots if x["size"] == size and x["split"] == "test"][r]
            ambs, calls, now = w.snapshot(s["id"])
            if size == "3x5":
                rows.append({"problem": f"Dispatch {size}", "method": "Brute force",
                             "ms": ms(lambda: brute_force_dispatch(ambs, calls, w.D, now))})
            for n, p in configs(gb["dispatch"]):
                rows.append({"problem": f"Dispatch {size}", "method": n,
                             "ms": ms(lambda: solve_dispatch(ambs, calls, w.D, now, p, seed=r))})
        lv = sorted(c["test_days"])[len(c["test_days"]) // 2]
        calls = w.calls_window(c["test_days"][lv][r], 16, 4)
        for m in METHODS:
            t = simulate(w.D, calls, w.base_list(), m, BASE.replace(n_iter=DYN_ITER, gamma=gb["dynamic"]), seed=r)
            if m != "nearest":
                rows.append({"problem": f"Dynamic, per event ({lv}/day)", "method": METHOD_LABELS[m],
                             "ms": t["solve_ms_per_event"]})
    runs = pd.DataFrame(rows)
    sm = runs.groupby(["problem", "method"], sort=False).ms.median().rename("median_ms").reset_index()
    sm["note"] = "measured"
    rate = sm.loc[sm.method == "Brute force", "median_ms"].iloc[0] / (math.factorial(5) * 3 ** 5)
    # the program checks M!*K^M combinations, some of them the same plan; the estimate counts each plan once
    plans = lambda k, m: math.factorial(m) * math.comb(m + k - 1, k - 1)  # noqa: E731
    est = [{"problem": f"Dispatch {s}", "method": "Brute force", "median_ms": rate * plans(k, m),
            "note": f"estimated: {plans(k, m):.1e} different plans"}
           for s in SIZES[1:] for k, m in [map(int, s.split("x"))]]
    sm = pd.concat([sm, pd.DataFrame(est)], ignore_index=True)
    ref = sm[sm.method.isin(["ACO standard", METHOD_LABELS["warm_aco"]])].set_index("problem").median_ms
    sm["time_vs_aco_pct"] = [np.nan if r.method == "Brute force" else (r.median_ms / ref[r.problem] - 1) * 100
                             for r in sm.itertuples()]
    sm = sm.sort_values("problem", key=lambda s: s.map({v: i for i, v in enumerate(dict.fromkeys(sm.problem))}), kind="stable")
    save("E6_time", sm, runs)


def main():
    global RES
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--quick", action="store_true", help="few runs, for a smoke test (results/quick/)")
    ap.add_argument("--only", nargs="*", default=["E1", "E2", "E3", "E4", "E5", "E6"])
    ap.add_argument("--carry", type=float, default=0.5)
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    a = ap.parse_args()
    if a.quick:
        RES = RES / "quick"
    RES.mkdir(parents=True, exist_ok=True)
    w = world()
    log(f"Dataset: {w.meta['source']} · {w.D.shape[0]} points · {len(w.calls)} calls · {a.workers} workers")
    peak = w.calls[w.calls.scenario == "peak"]
    q = a.quick
    days = lambda split, n: {int(lv): sorted(d.day.unique().tolist())[:n]  # noqa: E731
                             for lv, d in peak[peak.split == split].groupby("level")}
    c = {"carry": a.carry, "seeds": 1 if q else 5, "tsp_seeds": 4 if q else 30, "tsp_tune_seeds": 2 if q else 10,
         "snaps": 6 if q else 30, "tune_snaps": 1 if q else 10, "time_reps": 1 if q else 10,
         "test_days": days("test", 2 if q else None), "tune_days": days("tune", 1 if q else None)}
    if q:                                        # skip the slowest level in the smoke test
        c["test_days"].popitem(), c["tune_days"].popitem()
    with ProcessPoolExecutor(a.workers) as ex:
        f = RES / "best_gamma.json"
        if "E1" in a.only:
            gb = e1(ex, w, c)
        elif f.exists():
            gb = json.loads(f.read_text())
        else:
            sys.exit("Run E1 first: it chooses gamma for the other experiments.")
        log(f"Best gamma: {gb}")
        if "E2" in a.only:
            e2(ex, w, c, gb["tsp"])
        if "E3" in a.only:
            e3(ex, w, c, gb["dispatch"])
        if "E4" in a.only:
            e4(ex, w, c, gb)
        if "E5" in a.only:
            e5(ex, w, c, gb["dynamic"])
    if "E6" in a.only:
        e6(w, c, gb)
    log(f"All done. Results in {RES}")


if __name__ == "__main__":
    main()
