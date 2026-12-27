"""
Dynamic dispatch simulation (experiment E5).

Event = a moment the state changes: a call arrives or an ambulance becomes free.
Events within `batch_window` minutes are processed together (simultaneous calls).

At each event with waiting calls:
  1. Build a snapshot: ALL ambulances (busy ones carry a ready time and ready location)
     x all waiting calls.
  2. Solve it (or apply the nearest-available rule).
  3. Commit only the first planned call of ambulances that are free NOW.
     Everything else is re-planned at the next event.

Methods
  nearest      most urgent (then oldest) call gets the nearest free ambulance
  cold_aco     standard ACO (no noise), pheromone reset to tau0 at every event
  warm_aco     standard ACO (no noise), pheromone carried over
  cold_er_aco  ER-ACO, pheromone reset to tau0 at every event
  warm_er_aco  ER-ACO, pheromone carried over (proposed)
In both ER-ACO methods the noise restarts (t = 0, lambda = lam0) at every event.

Carry-over at each event: pairs of served calls are dropped, new pairs start at tau0,
surviving pairs are pulled toward tau0:  tau <- carry * tau + (1 - carry) * tau0
"""
from __future__ import annotations

import heapq
import time

import numpy as np

from .aco import ACOParams, Amb, Call, solve_dispatch, transition_probs

METHODS = ["nearest", "cold_aco", "warm_aco", "cold_er_aco", "warm_er_aco"]
METHOD_LABELS = {
    "nearest": "Nearest available",
    "cold_aco": "ACO cold start",
    "warm_aco": "ACO warm start",
    "cold_er_aco": "ER-ACO cold start",
    "warm_er_aco": "ER-ACO warm start",
}


def _nearest_decide(free, queue, D):
    out, free = [], list(free)
    for c in sorted(queue, key=lambda c: (-c.w, c.t_call)):
        if not free:
            break
        a = min(free, key=lambda a: D[a.node, c.node])
        out.append((a, c))
        free.remove(a)
    return out


def _explain_nearest(free, queue, commits, D, now):
    """Rows for the dashboard: how the nearest rule picked an ambulance for each call."""
    chosen = {c.id: a.id for a, c in commits}
    rows, left = [], [a for a in free]
    for c in sorted(queue, key=lambda c: (-c.w, c.t_call)):
        opts = sorted(((float(D[a.node, c.node]), a.id) for a in left))
        rows.append({"call": c.id, "w": c.w, "wait": round(now - c.t_call, 2),
                     "options": [{"amb": i, "travel": round(t, 2)} for t, i in opts],
                     "chosen": chosen.get(c.id)})
        left = [a for a in left if a.id != chosen.get(c.id)]
    return {"kind": "nearest", "rows": rows}


def _explain_aco(ambs, queue, D, now, res, p: ACOParams):
    """
    Numbers behind one ACO / ER-ACO decision, for the dashboard:
      pairs  every (ambulance, call) pair as a FIRST choice: travel, response, eta, tau, probability
             (probability uses the final pheromone and no noise)
      plan   the lowest-cost plan found by any ant, leg by leg. This plan is what gets dispatched.
    """
    k, m = len(ambs), len(queue)
    travel = np.array([[D[a.node, c.node] for c in queue] for a in ambs])
    ready_in = np.array([max(a.ready - now, 0.0) for a in ambs])
    w = np.array([c.w for c in queue], float)
    eta = w / (ready_in[:, None] + travel + 1.0)
    prob = transition_probs(res["tau_end"].ravel(), eta.ravel(), 0.0, None, p).reshape(k, m)
    pairs = [{"amb": ambs[a].id, "call": queue[c].id, "w": w[c], "ready_in": round(float(ready_in[a]), 2),
              "travel": round(float(travel[a, c]), 2),
              "response": round(float(now + ready_in[a] + travel[a, c] - queue[c].t_call), 2),
              "eta": round(float(eta[a, c]), 4), "tau_start": round(float(res["tau_start"][a, c]), 5),
              "tau_end": round(float(res["tau_end"][a, c]), 5), "prob": round(float(prob[a, c]), 4)}
             for a in range(k) for c in range(m)]
    pos, rdy, seen, plan = [a.node for a in ambs], [max(a.ready, now) for a in ambs], set(), []
    for a, r in res["seq"]:
        c, start = queue[r], rdy[a]
        arr = start + D[pos[a], c.node]
        plan.append({"amb": ambs[a].id, "call": c.id, "w": c.w, "start": round(start, 2),
                     "travel": round(float(arr - start), 2), "arrive": round(float(arr), 2),
                     "response": round(float(arr - c.t_call), 2), "cost": round(float(c.w * (arr - c.t_call)), 2),
                     "now": a not in seen and ambs[a].ready <= now})
        seen.add(a)
        rdy[a], pos[a] = arr + c.post, c.hosp
    return {"kind": "aco", "pairs": pairs, "plan": plan, "plan_cost": round(res["cost"], 2)}


def simulate(D, calls, bases, method, p: ACOParams, seed=0, carry=0.5,
             batch_window=1.0, record=False):
    """
    D       travel-time matrix (minutes)
    calls   list[Call] sorted or unsorted; t_call in minutes from the window start
    bases   list of (amb_id, node) starting positions
    record  keep a per-event log for the dashboard replay
    """
    if method not in METHODS:
        raise ValueError(method)
    if method in ("cold_aco", "warm_aco"):
        p = p.replace(noise="none")
    ambs = {aid: Amb(aid, node, 0.0) for aid, node in bases}
    by_id = {c.id: c for c in calls}
    ev = [(c.t_call, 0, c.id) for c in calls]
    heapq.heapify(ev)
    queue, responses, solve_times, log = [], {}, [], []
    tau_mem: dict = {}
    ev_idx = n_events = 0
    while ev:
        start = ev[0][0]
        now = start
        while ev and ev[0][0] <= start + batch_window:
            t, typ, oid = heapq.heappop(ev)
            now = max(now, t)
            if typ == 0:
                queue.append(by_id[oid])
        n_events += 1
        if not queue:
            continue
        free = [a for a in ambs.values() if a.ready <= now]
        amb_list = list(ambs.values())
        solve_ms = 0.0
        if method == "nearest":
            commits = _nearest_decide(free, queue, D)
        else:
            init = None
            if method in ("warm_aco", "warm_er_aco") and tau_mem:
                mean_t = float(np.mean([D[a.node, c.node] for a in amb_list for c in queue])) + 1.0
                tau0 = 1.0 / (len(queue) * mean_t)
                init = {key: carry * v + (1 - carry) * tau0 for key, v in tau_mem.items()}
            t0 = time.perf_counter()
            res = solve_dispatch(amb_list, queue, D, now, p,
                                 seed=seed * 100_003 + ev_idx, tau_init=init)
            solve_ms = (time.perf_counter() - t0) * 1000
            solve_times.append(solve_ms)
            tau_mem = res["tau"]
            first = {}
            for a, r in res["seq"]:
                first.setdefault(a, r)
            commits = [(amb_list[a], queue[r]) for a, r in first.items()
                       if amb_list[a].ready <= now]
        ev_idx += 1
        snap = None
        if record:
            snap = {
                "t": round(now, 2),
                "queue": [c.id for c in queue],
                "ambulances": [{"id": a.id, "node": int(a.node), "ready": round(a.ready, 2),
                                "free": a.ready <= now} for a in amb_list],
                "dispatch": [],
                "solve_ms": round(solve_ms, 1),
                "calc": (_explain_nearest(free, queue, commits, D, now) if method == "nearest"
                         else _explain_aco(amb_list, queue, D, now, res, p)),
            }
        for a, c in commits:
            arr = now + D[a.node, c.node]
            responses[c.id] = (arr - c.t_call, c.w, c.urgency)
            if record:
                snap["dispatch"].append({"amb": a.id, "from": int(a.node), "call": c.id,
                                         "to": int(c.node), "hosp": int(c.hosp),
                                         "arrive": round(arr, 2),
                                         "response": round(arr - c.t_call, 2)})
            a.ready = arr + c.post
            a.node = c.hosp
            queue.remove(c)
            heapq.heappush(ev, (a.ready, 1, a.id))
        if record:
            log.append(snap)
        if tau_mem:
            tau_mem = {k: v for k, v in tau_mem.items() if k[1] not in responses}
    return summarize(method, calls, responses, solve_times, n_events, log)


def summarize(method, calls, responses, solve_times, n_events, log):
    rt = np.array([v[0] for v in responses.values()]) if responses else np.array([np.nan])
    w = np.array([v[1] for v in responses.values()]) if responses else np.array([np.nan])
    out = {
        "method": method,
        "label": METHOD_LABELS[method],
        "n_calls": len(calls),
        "served": len(responses),
        "events": n_events,
        "mean_rt": float(np.nanmean(rt)),
        "p90_rt": float(np.nanpercentile(rt, 90)),
        "weighted_cost": float(np.nansum(w * rt)),
        "pct_within_15": float(np.mean(rt <= 15) * 100),
        "mean_rt_kritis": float(rt[w == 3].mean()) if (w == 3).any() else float("nan"),
        "solve_ms_per_event": float(np.mean(solve_times)) if solve_times else 0.0,
        "response_times": [round(float(x), 2) for x in rt],
        "responses_by_call": {k: {"rt": round(v[0], 2), "w": v[1], "urgency": v[2]}
                              for k, v in responses.items()},
    }
    if log:
        out["log"] = log
    return out
