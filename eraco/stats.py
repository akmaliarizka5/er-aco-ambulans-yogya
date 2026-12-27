"""
Statistical tests used by run_experiments.py. In every experiment lower = better (minutes or cost).

paired_test    Wilcoxon signed-rank (two-sided): both methods solved the SAME instances / days
unpaired_test  Mann-Whitney U (two-sided): independent runs of one instance with different seeds
holm           Holm correction for several comparisons
"""
from __future__ import annotations

import numpy as np
from scipy import stats

ALPHA = 0.05


def paired_test(a, b):
    """a = proposed method, b = baseline, same order of pairs. effect > 0 means a is better."""
    a, b = np.asarray(a, float), np.asarray(b, float)
    diff = np.round(b - a, 9)                       # positive = a is lower (better)
    nz = diff[diff != 0]
    if nz.size == 0:
        p, effect = 1.0, 0.0
    else:
        p = float(stats.wilcoxon(nz).pvalue)        # ties are dropped (Wilcoxon's rule)
        r = stats.rankdata(np.abs(nz))
        effect = float((r[nz > 0].sum() - r[nz < 0].sum()) / r.sum())   # rank-biserial, -1..1
    return {"n": int(a.size), "wins": int((diff > 0).sum()), "ties": int((diff == 0).sum()),
            "losses": int((diff < 0).sum()), "median_a": float(np.median(a)), "median_b": float(np.median(b)),
            "mean_reduction_pct": float(np.mean((b - a) / b) * 100), "effect": effect, "p": p}


def unpaired_test(a, b):
    """effect > 0 means a tends to be lower (better): 2 * P(a < b) - 1, ties count half."""
    a, b = np.round(np.asarray(a, float), 9), np.round(np.asarray(b, float), 9)
    same = np.unique(np.concatenate([a, b])).size == 1
    p = 1.0 if same else float(stats.mannwhitneyu(a, b, alternative="two-sided").pvalue)
    d = b[None, :] - a[:, None]
    return {"n": int(a.size), "median_a": float(np.median(a)), "median_b": float(np.median(b)),
            "mean_reduction_pct": float((b.mean() - a.mean()) / b.mean() * 100),
            "effect": float(np.sign(d).mean()), "p": p}


def holm(pvals):
    p = np.asarray(pvals, float)
    order, m, out, run = np.argsort(p), p.size, np.empty(p.size), 0.0
    for i, k in enumerate(order):
        run = max(run, min(1.0, (m - i) * p[k]))
        out[k] = run
    return out.tolist()


def verdict(effect, p_adj):
    if p_adj >= ALPHA or effect == 0:
        return "no significant difference"
    return "A better" if effect > 0 else "B better"
