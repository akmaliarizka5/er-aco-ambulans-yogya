"""
Flask dashboard for the ER-ACO ambulance project.

    python dashboard/app.py            ->  http://127.0.0.1:5000
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from flask import Flask, jsonify, render_template, request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eraco import (ACOParams, World, brute_force_dispatch, plan_cost,  # noqa: E402
                   sequences_by_ambulance, simulate, solve_dispatch, solve_tsp, METHODS, METHOD_LABELS)

app = Flask(__name__)
app.json.sort_keys = False                     # keep the column order of the result tables
_world: World | None = None


def world() -> World:
    global _world
    if _world is None:
        _world = World()
    return _world


def params_from(body: dict, **override) -> ACOParams:
    p = ACOParams()
    keys = ["n_ants", "n_iter", "alpha", "beta", "rho", "gamma", "lam0", "noise", "normalize"]
    kw = {k: body[k] for k in keys if k in body and body[k] is not None}
    for k in ("n_ants", "n_iter"):
        if k in kw:
            kw[k] = int(kw[k])
    for k in ("alpha", "beta", "rho", "gamma", "lam0"):
        if k in kw:
            kw[k] = float(kw[k])
    if "normalize" in kw:
        kw["normalize"] = bool(kw["normalize"])
    kw.update(override)
    return p.replace(**kw)


def configs_for(method: str, gamma: float):
    """The three static methods. They differ only in the noise term. method = 'all' or one key."""
    c = {"aco": ("ACO standard", dict(noise="none")),
         "er1": ("ER-ACO γ = 1", dict(noise="add", gamma=1.0)),
         "best": (f"ER-ACO optimal γ = {gamma:g}", dict(noise="add", gamma=gamma))}
    return [(k, *v) for k, v in c.items() if method in ("all", k)]


def best_gamma() -> dict:
    """Gamma chosen by experiment E1, per problem. Empty until run_experiments.py has run."""
    f = ROOT / "results" / "best_gamma.json"
    return json.loads(f.read_text()) if f.exists() else {}


def clean(x):
    """Make numpy / NaN values JSON-safe."""
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, (bool, np.bool_)):
        return bool(x)
    if isinstance(x, (np.floating, float)):
        return None if not np.isfinite(x) else float(x)
    if isinstance(x, np.integer):
        return int(x)
    return x


# ------------------------------------------------------------------------------------
@app.route("/")
def index():
    try:
        world()
        return render_template("index.html")
    except FileNotFoundError as ex:
        return render_template("setup.html", message=str(ex)), 503


@app.get("/api/world")
def api_world():
    w = world()
    pts = w.points
    fac = w.facilities
    calls = w.calls
    hourly = (calls.t_min // 60).astype(int)
    days = calls.groupby(["day", "scenario", "level", "split"]).size().reset_index(name="n")
    out = {
        "meta": w.meta,
        "facilities": fac[["idx", "name", "kind", "lat", "lon"]].to_dict("records"),
        "bases": [{"amb_id": r.amb_id, "idx": int(r.point_idx),
                   "name": pts.iloc[int(r.point_idx)]["name"],
                   "lat": float(pts.iloc[int(r.point_idx)].lat),
                   "lon": float(pts.iloc[int(r.point_idx)].lon)} for r in w.bases.itertuples()],
        "demand": pts[pts.kind == "demand"][["idx", "lat", "lon", "weight", "kelurahan"]].to_dict("records"),
        "stats": {
            "calls_total": int(len(calls)),
            "by_urgency": calls.urgency.value_counts().to_dict(),
            "by_hour_normal": hourly[calls.scenario == "normal"].value_counts().reindex(range(24), fill_value=0).tolist(),
            "by_hour_peak": hourly[calls.scenario == "peak"].value_counts().reindex(range(24), fill_value=0).tolist(),
            "matrix_size": int(w.D.shape[0]),
            "median_tt": float(np.median(w.D[w.D > 0])),
        },
        "days": days.to_dict("records"),
        "snapshots": [{"id": s["id"], "size": s["size"], "rep": s["rep"], "split": s["split"]} for s in w.snapshots],
        "tsp_sets": {"all": len(w.tsp_indices("all")), "puskesmas": len(w.tsp_indices("puskesmas"))},
        "labels": METHOD_LABELS, "best_gamma": best_gamma(),
    }
    return jsonify(clean(out))


@app.post("/api/tsp")
def api_tsp():
    b = request.get_json(force=True)
    w = world()
    idx = w.tsp_indices(b.get("set", "all"))
    D = w.D[np.ix_(idx, idx)]
    gamma = float(b.get("gamma", 5))
    seed = int(b.get("seed", 0))
    configs = configs_for(b.get("method", "all"), gamma)
    res = []
    for key, name, ov in configs:
        p = params_from(b, **ov)
        t0 = time.perf_counter()
        r = solve_tsp(D, p, seed=seed)
        ms = (time.perf_counter() - t0) * 1000
        tour = [idx[i] for i in r["tour"]]
        legs = [{"path": w.road_path(a, c), "min": float(w.D[a, c])}
                for a, c in zip(tour, tour[1:] + tour[:1])]
        res.append({"key": key, "name": name, "length": r["length"], "history": r["history"],
                    "stable_iter": r["stable_iter"], "ms": ms,
                    "tour": tour, "tour_names": [w.points.iloc[i]["name"] for i in tour],
                    "legs": legs})
    base = next((r["length"] for r in res if r["key"] == "aco"), None)
    for r in res:
        r["vs_std_pct"] = (base - r["length"]) / base * 100 if base else None
    return jsonify(clean({"n_nodes": len(idx), "results": res}))


@app.post("/api/dispatch")
def api_dispatch():
    b = request.get_json(force=True)
    w = world()
    sid = int(b["snapshot_id"])
    ambs, calls, now = w.snapshot(sid)
    gamma = float(b.get("gamma", 5))
    seed = int(b.get("seed", 0))
    configs = configs_for(b.get("method", "all"), gamma)
    out = []
    for key, name, ov in configs:
        p = params_from(b, **ov)
        t0 = time.perf_counter()
        r = solve_dispatch(ambs, calls, w.D, now, p, seed=seed)
        out.append({"key": key, "name": name, "cost": r["cost"], "history": r["history"],
                    "stable_iter": r["stable_iter"], "ms": (time.perf_counter() - t0) * 1000,
                    "plan": sequences_by_ambulance(r["seq"], ambs, calls),
                    "seq": r["seq"]})
    opt = None
    if len(ambs) <= 3 and len(calls) <= 5:
        opt = brute_force_dispatch(ambs, calls, w.D, now)["cost"]
        for r in out:
            r["gap_pct"] = (r["cost"] - opt) / opt * 100
    # draw the best plan on the road network
    best = min(out, key=lambda r: r["cost"])
    routes = []
    pos = {a.id: a.node for a in ambs}
    for a_i, r_i in best["seq"]:
        a, c = ambs[a_i], calls[r_i]
        routes.append({"amb": a.id, "call": c.id, "path": w.road_path(pos[a.id], c.node)})
        pos[a.id] = c.hosp
    pts = w.points
    return jsonify(clean({
        "snapshot": w.snapshots[sid],
        "ambulances": [{"id": a.id, "lat": float(pts.iloc[a.node].lat), "lon": float(pts.iloc[a.node].lon),
                        "ready": a.ready, "name": pts.iloc[a.node]["name"]} for a in ambs],
        "calls": [{"id": c.id, "lat": float(pts.iloc[c.node].lat), "lon": float(pts.iloc[c.node].lon),
                   "urgency": c.urgency, "w": c.w, "wait": -c.t_call} for c in calls],
        "optimum": opt, "results": [{k: v for k, v in r.items() if k != "seq"} for r in out],
        "best_name": best["name"], "routes": routes,
    }))


@app.post("/api/simulate")
def api_simulate():
    b = request.get_json(force=True)
    w = world()
    day = int(b.get("day", 100))
    start, hours = float(b.get("start_hour", 16)), float(b.get("hours", 4))
    calls = w.calls_window(day, start, hours)
    if not calls:
        return jsonify({"error": "No calls in this window. Pick another day or hours."}), 400
    methods = b.get("methods", METHODS)
    replay = b.get("replay_method", "warm_er_aco")
    p = params_from(b)
    carry = float(b.get("carry", 0.5))
    seed = int(b.get("seed", 0))
    bases = w.base_list()
    out = []
    for m in methods:
        t0 = time.perf_counter()
        r = simulate(w.D, calls, bases, m, p, seed=seed, carry=carry, record=(m == replay))
        r["wall_s"] = time.perf_counter() - t0
        out.append(r)
    pts = w.points
    ll = lambda i: [float(pts.iloc[i].lat), float(pts.iloc[i].lon)]  # noqa: E731
    rep = next((r for r in out if r["method"] == replay), None)
    if rep and "log" in rep:
        for ev in rep["log"]:
            for a in ev["ambulances"]:
                a["ll"] = ll(a["node"])
            for d in ev["dispatch"]:
                d["path"] = w.road_path(d["from"], d["to"])
    call_info = [{"id": c.id, "t": c.t_call, "ll": ll(c.node), "urgency": c.urgency, "w": c.w}
                 for c in calls]
    return jsonify(clean({"window": {"day": day, "start_hour": start, "hours": hours,
                                     "n_calls": len(calls)},
                          "calls": call_info, "results": out, "replay_method": replay}))


@app.get("/api/results")
def api_results():
    res_dir = ROOT / "results"
    out = {}
    for f in sorted(res_dir.glob("*_summary.csv")):
        name = f.stem.removesuffix("_summary")
        tests = res_dir / f"{name}_tests.csv"
        out[name] = {"summary": pd.read_csv(f).to_dict("records"),
                     "tests": pd.read_csv(tests).to_dict("records") if tests.exists() else []}
    return jsonify(clean({"experiments": out, "best_gamma": best_gamma()}))


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=5000)
    ap.add_argument("--debug", action="store_true")
    a = ap.parse_args()
    app.run(host=a.host, port=a.port, debug=a.debug, threaded=True)
