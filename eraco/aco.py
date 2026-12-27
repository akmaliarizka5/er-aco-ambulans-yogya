"""
ACO and ER-ACO solvers.

Transition rule (Metwalli et al., 2026, Algorithms 19(2):102, Eq. 5):
    score_ij = tau_ij^alpha * eta_ij^beta + lambda(t) * U(0,1)
    lambda(t) = lam0 * exp(-gamma * t / T)

noise = "none"  -> standard ACO (lambda = 0)
noise = "add"   -> additive form, the paper's Eq. (5)
noise = "mult"  -> the paper's robustness option: tau^a * eta^b * (1 + lambda * U)

normalize = True scales tau and eta to [0, 1] over the candidates at each step, so the U(0,1)
noise is on the same scale as the pheromone-heuristic term. Without it, eta = 1/minutes makes
tau^a * eta^b tiny and the search is close to random. Report which setting you used.
"""
from __future__ import annotations

import itertools
import math
from dataclasses import dataclass, asdict

import numpy as np


@dataclass
class ACOParams:
    n_ants: int = 20
    n_iter: int = 100
    alpha: float = 1.0
    beta: float = 2.0
    rho: float = 0.1
    Q: float = 1.0
    gamma: float = 5.0
    lam0: float = 1.0
    noise: str = "add"          # "none" | "add" | "mult"
    normalize: bool = True

    def replace(self, **kw) -> "ACOParams":
        d = asdict(self)
        d.update(kw)
        return ACOParams(**d)


def lam_at(t: int, T: int, p: ACOParams) -> float:
    if p.noise == "none":
        return 0.0
    return p.lam0 * math.exp(-p.gamma * t / T)


def transition_probs(tau, eta, lam, rng, p: ACOParams):
    if p.normalize:
        tau = tau / tau.max()
        eta = eta / eta.max()
    base = (tau ** p.alpha) * (eta ** p.beta)
    if lam > 0 and p.noise == "add":
        base = base + lam * rng.random(base.shape)
    elif lam > 0 and p.noise == "mult":
        base = base * (1.0 + lam * rng.random(base.shape))
    s = base.sum()
    if s <= 0 or not np.isfinite(s):
        return np.full(base.shape, 1.0 / base.size)
    return base / s


def _choose(tau, eta, mask, lam, rng, p: ACOParams):
    """transition_probs() plus the random draw, for all ants at once.
    Rows = ants, columns = candidates, mask = still allowed. Returns one column index per ant."""
    tau, eta = np.where(mask, tau, 0.0), np.where(mask, eta, 0.0)
    if p.normalize:
        tau = tau / tau.max(axis=1, keepdims=True)
        eta = eta / eta.max(axis=1, keepdims=True)
    score = (tau ** p.alpha) * (eta ** p.beta)
    if lam > 0 and p.noise == "add":
        score = score + lam * rng.random(score.shape)
    elif lam > 0 and p.noise == "mult":
        score = score * (1.0 + lam * rng.random(score.shape))
    cum = np.where(mask, score, 0.0).cumsum(axis=1)
    total = cum[:, -1]
    u = np.minimum(rng.random(len(cum)) * total, np.nextafter(total, 0.0))
    return (cum <= u[:, None]).sum(axis=1)          # first index whose cumulative score exceeds u


# ----------------------------------------------------------------------------------------
# TSP (closed tour starting and ending at index 0)
# ----------------------------------------------------------------------------------------
def tour_length(D, tour):
    return float(sum(D[tour[k], tour[(k + 1) % len(tour)]] for k in range(len(tour))))


def solve_tsp(D: np.ndarray, p: ACOParams, seed: int = 0):
    """Returns dict(tour, length, history, stable_iter)."""
    rng = np.random.default_rng(seed)
    n = D.shape[0]
    off = D[~np.eye(n, dtype=bool)]
    tau0 = 1.0 / (n * off.mean())                  # paper Eq. (2)
    tau = np.full((n, n), tau0)
    eta = 1.0 / (D + 1e-9)                         # paper Eq. (3)
    best_len, best_tour, history = np.inf, None, []
    ant = np.arange(p.n_ants)
    for t in range(p.n_iter):
        lam = lam_at(t, p.n_iter, p)
        # all ants of one iteration are built side by side (they share the same tau)
        tours = np.zeros((p.n_ants, n), dtype=int)
        unvisited = np.ones((p.n_ants, n), dtype=bool)
        unvisited[:, 0] = False
        for k in range(1, n):
            i = tours[:, k - 1]
            j = _choose(tau[i], eta[i], unvisited, lam, rng, p)
            tours[:, k] = j
            unvisited[ant, j] = False
        nxt = np.roll(tours, -1, axis=1)
        lens = D[tours, nxt].sum(axis=1)
        b = int(np.argmin(lens))
        if lens[b] < best_len:
            best_len, best_tour = float(lens[b]), tours[b].tolist()
        tau *= (1 - p.rho)                         # Eq. (7)
        np.add.at(tau, (tours, nxt), (p.Q / lens)[:, None])        # Eq. (8)-(9)
        history.append(best_len)
    return {"tour": best_tour, "length": best_len, "history": history,
            "stable_iter": stable_iteration(history)}


def stable_iteration(history, tol=1e-9):
    """First iteration after which the best cost never improves again."""
    best = history[-1]
    for i, h in enumerate(history):
        if h <= best + tol:
            return i
    return len(history) - 1


# ----------------------------------------------------------------------------------------
# Dispatch snapshot: k ambulances x m waiting calls, each ambulance gets an ordered sequence
# ----------------------------------------------------------------------------------------
@dataclass
class Amb:
    id: str
    node: int        # matrix index where it is / will be when ready
    ready: float     # minute it becomes available (<= now means free now)


@dataclass
class Call:
    id: str
    node: int        # matrix index of the call location
    t_call: float    # minute the call arrived
    w: float         # urgency weight (Kritis 3, Tinggi 2, Sedang 1)
    hosp: int        # matrix index of destination hospital
    post: float      # on-scene + transport to hospital + handover (minutes)
    urgency: str = ""


def plan_cost(seq, ambs, calls, D, now):
    """seq: list of (amb_idx, call_idx) in decision order. Cost = sum w * response time."""
    pos = [a.node for a in ambs]
    rdy = [max(a.ready, now) for a in ambs]
    cost = 0.0
    for a, r in seq:
        c = calls[r]
        arr = rdy[a] + D[pos[a], c.node]
        cost += c.w * (arr - c.t_call)
        rdy[a] = arr + c.post
        pos[a] = c.hosp
    return cost


def solve_dispatch(ambs, calls, D, now, p: ACOParams, seed=0, tau_init=None):
    """
    Each ant builds a full plan by repeatedly choosing an (ambulance, call) pair among
    unassigned calls; the chosen ambulance's position and ready time are updated.
    Pheromone lives on (ambulance, call) pairs so it can be carried to the next event by id.

    tau_init: dict {(amb_id, call_id): tau} from a previous event (warm start).
    Returns dict(seq, cost, tau, history, stable_iter).
    """
    rng = np.random.default_rng(seed)
    k, m = len(ambs), len(calls)
    mean_t = float(np.mean([D[a.node, c.node] for a in ambs for c in calls])) + 1.0
    tau0 = 1.0 / (m * mean_t)
    tau = np.full((k, m), tau0)
    if tau_init:
        for ai, a in enumerate(ambs):
            for ci, c in enumerate(calls):
                v = tau_init.get((a.id, c.id))
                if v is not None:
                    tau[ai, ci] = v
    tau_start = tau.copy()
    node_of = np.array([c.node for c in calls])
    w_of = np.array([c.w for c in calls], dtype=float)
    tcall_of = np.array([c.t_call for c in calls], dtype=float)
    post_of = np.array([c.post for c in calls], dtype=float)
    hosp_of = np.array([c.hosp for c in calls])
    pos0 = np.array([a.node for a in ambs])
    rdy0 = np.array([max(a.ready, now) for a in ambs], dtype=float)
    to_call = D[:, node_of]                        # travel time from any point to each call
    n, ant = p.n_ants, np.arange(p.n_ants)
    best_cost, best_seq, history = np.inf, None, []
    for t in range(p.n_iter):
        lam = lam_at(t, p.n_iter, p)
        # all ants of one iteration are built side by side (they share the same tau)
        pos, rdy = np.tile(pos0, (n, 1)), np.tile(rdy0, (n, 1))
        open_ = np.ones((n, m), dtype=bool)
        cost = np.zeros(n)
        A, R = np.empty((n, m), dtype=int), np.empty((n, m), dtype=int)
        for step in range(m):
            arr = rdy[:, :, None] + to_call[pos]                  # (ant, ambulance, call)
            eta = w_of / (arr - now + 1.0)                        # urgent and reachable soon
            mask = np.broadcast_to(open_[:, None, :], eta.shape).reshape(n, -1)
            x = _choose(tau.reshape(1, -1), eta.reshape(n, -1), mask, lam, rng, p)
            a, r = x // m, x % m
            at = arr[ant, a, r]
            cost += w_of[r] * (at - tcall_of[r])
            rdy[ant, a] = at + post_of[r]
            pos[ant, a] = hosp_of[r]
            open_[ant, r] = False
            A[:, step], R[:, step] = a, r
        b = int(np.argmin(cost))
        if cost[b] < best_cost:
            best_cost, best_seq = cost[b], list(zip(A[b].tolist(), R[b].tolist()))
        tau *= (1 - p.rho)
        np.add.at(tau, (A, R), (p.Q / np.maximum(cost, 1e-9))[:, None])
        history.append(float(best_cost))
    tau_d = {(ambs[a].id, calls[c].id): float(tau[a, c]) for a in range(k) for c in range(m)}
    return {"seq": best_seq, "cost": float(best_cost), "tau": tau_d, "history": history,
            "stable_iter": stable_iteration(history), "tau0": tau0,
            "tau_start": tau_start, "tau_end": tau}


def brute_force_dispatch(ambs, calls, D, now, max_plans=3_000_000):
    """Exact optimum by enumeration. Fine for 3x5 (29k plans); refuses large instances."""
    k, m = len(ambs), len(calls)
    if math.factorial(m) * k ** m > max_plans:
        raise ValueError(f"{k}x{m} is too large for brute force")
    best = (math.inf, None)
    for perm in itertools.permutations(range(m)):
        for owner in itertools.product(range(k), repeat=m):
            seq = list(zip(owner, perm))
            c = plan_cost(seq, ambs, calls, D, now)
            if c < best[0]:
                best = (c, seq)
    return {"cost": best[0], "seq": best[1]}


def sequences_by_ambulance(seq, ambs, calls):
    out = {a.id: [] for a in ambs}
    for a, r in seq:
        out[ambs[a].id].append(calls[r].id)
    return out
