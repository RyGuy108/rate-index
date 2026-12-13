"""A fair price from sparse, noisy, aging quotes.

For one key (a freight lane, a GPU type at a provider) the estimate is:

1. weight each quote by 0.5 ** (age / half_life), times any weight it carries
2. drop outliers: robust z-score from the weighted median and weighted MAD
3. take the weighted median of what's left
4. bootstrap (resampling by weight) for a band around it
5. flag the result thin when the effective sample size is small, and stale
   when the newest quote is old

When a key is thin, it borrows from broader keys (a lane from its states,
then from all lanes with that equipment), weighted by how much data each has.
"""

import math
import random
from dataclasses import dataclass, field


@dataclass
class Quote:
    key: tuple
    value: float
    at: float                  # unix seconds
    weight: float = 1.0
    source: str = ""
    extra: dict = field(default_factory=dict)


@dataclass
class Estimate:
    key: tuple
    value: float
    low: float
    high: float
    n: int
    effective_n: float
    newest_age_days: float
    outliers: list
    spread: tuple              # weighted 25th and 75th percentile of the quotes themselves
    thin: bool
    stale: bool
    borrowed_from: list = field(default_factory=list)

    def as_dict(self, digits=4):
        r = lambda x: round(x, digits) if isinstance(x, float) and math.isfinite(x) else x
        return {"key": list(self.key), "value": r(self.value), "low": r(self.low), "high": r(self.high),
                "n": self.n, "effective_n": r(self.effective_n),
                "newest_age_days": r(self.newest_age_days),
                "spread": [r(self.spread[0]), r(self.spread[1])], "thin": self.thin, "stale": self.stale,
                "outliers": [{"value": r(q.value), "source": q.source} for q in self.outliers],
                "borrowed_from": [list(k) for k in self.borrowed_from]}


DAY = 86400.0


def weighted_quantile(values, weights, q):
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= q * total:
            return v
    return pairs[-1][0]


def weighted_median(values, weights):
    pairs = sorted(zip(values, weights))
    total = sum(w for _, w in pairs)
    if total <= 0:
        raise ValueError("weights sum to zero")
    acc = 0.0
    for i, (v, w) in enumerate(pairs):
        acc += w
        if acc > total / 2:
            return v
        if acc == total / 2:  # exactly half: average with the next value
            return (v + pairs[i + 1][0]) / 2
    return pairs[-1][0]


def effective_n(weights):
    s, s2 = sum(weights), sum(w * w for w in weights)
    return s * s / s2 if s2 else 0.0


def decay(age_days, half_life_days):
    return 0.5 ** (max(age_days, 0.0) / half_life_days)


def percentile(sorted_vals, p):
    if not sorted_vals:
        return float("nan")
    k = (len(sorted_vals) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (k - lo)


def estimate(quotes, now, half_life_days=14.0, z_cut=3.5, band=0.9, boots=400,
             min_effective_n=5.0, stale_days=10.0, seed=0, key=None):
    if not quotes:
        raise ValueError("no quotes")
    vals = [q.value for q in quotes]
    ws = [q.weight * decay((now - q.at) / DAY, half_life_days) for q in quotes]
    med = weighted_median(vals, ws)
    mad = weighted_median([abs(v - med) for v in vals], ws)
    scale = 1.4826 * mad
    if scale == 0:  # more than half the weight sits on one value
        scale = 1e-9 + 0.01 * abs(med)
    keep = [i for i, v in enumerate(vals) if abs(v - med) / scale <= z_cut]
    if len(keep) < 2:  # too little left to call anything an outlier
        keep = list(range(len(vals)))
    outliers = [quotes[i] for i in range(len(vals)) if i not in set(keep)]
    kv, kw = [vals[i] for i in keep], [ws[i] for i in keep]
    value = weighted_median(kv, kw)

    rng = random.Random(seed)
    draws = []
    for _ in range(boots):
        idx = rng.choices(range(len(kv)), weights=kw, k=len(kv))
        draws.append(weighted_median([kv[i] for i in idx], [1.0] * len(idx)))
    draws.sort()
    tail = (1 - band) / 2
    n_eff = effective_n(kw)
    newest = min((now - quotes[i].at) / DAY for i in keep)
    return Estimate(key or quotes[0].key, value, percentile(draws, tail), percentile(draws, 1 - tail),
                    len(quotes), n_eff, newest, outliers,
                    (weighted_quantile(kv, kw, 0.25), weighted_quantile(kv, kw, 0.75)),
                    thin=n_eff < min_effective_n, stale=newest > stale_days)


def pooled(chain, now, prior_strength=5.0, **kw):
    """Estimate for chain[0], borrowing from broader groups when it is thin.

    chain is a list of (key, quotes) from narrowest to broadest. Each level's
    estimate is blended with the broader one, weighted by effective sample
    size against prior_strength, so a lane with 40 recent loads barely moves
    and a lane with 2 leans mostly on its region.
    """
    ests = [(k, estimate(qs, now, key=k, **kw)) for k, qs in chain if qs]
    if not ests:
        raise ValueError("no quotes at any level")
    key0 = chain[0][0]
    if ests[0][0] != key0:  # nothing for the narrow key itself
        _k, broad = ests[0]
        return Estimate(key0, broad.value, broad.low, broad.high, 0, 0.0, broad.newest_age_days, [],
                        broad.spread, thin=True, stale=broad.stale, borrowed_from=[ests[0][0]])
    # fold from broadest inward
    k_b, acc = ests[-1]
    used = [k_b]
    for k, e in reversed(ests[:-1]):
        if not e.thin:
            acc, used = e, []
            continue
        a = e.effective_n / (e.effective_n + prior_strength)
        mix = lambda x, y: a * x + (1 - a) * y
        # the band widens to cover both, so borrowing never makes us look surer
        acc = Estimate(k, mix(e.value, acc.value), min(mix(e.low, acc.low), e.low),
                       max(mix(e.high, acc.high), e.high), e.n, e.effective_n, e.newest_age_days,
                       e.outliers, (mix(e.spread[0], acc.spread[0]), mix(e.spread[1], acc.spread[1])),
                       thin=True, stale=e.stale, borrowed_from=list(used))
        used = [k] + used
    if acc.key != key0:
        acc.key = key0
    return acc
