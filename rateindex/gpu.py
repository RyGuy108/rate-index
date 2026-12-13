"""GPU capacity: expected cost per useful hour by (gpu, provider, market).

List price is not the cost of a job. On spot capacity each interruption
throws away the work since the last save and spends time restarting:

    cost per useful hour = price * (1 + rate * (restart + interval / 2)) + price * save / interval

where rate is interruptions per hour, restart is hours to get going again,
interval is hours between saves and save is hours spent saving. The best
interval is sqrt(2 * save / rate) (Young, 1974). A job that can pause and
resume without saving its own state has save = 0 and loses only the restart.

The interruption rate is estimated from logs of hours run and interruptions
seen, with a gamma prior, so a provider with 3 hours of history isn't
called perfectly reliable.
"""

import math
import random

from .core import DAY, Quote, estimate, percentile


def to_price(row):
    """row: gpu, provider, market (spot|on-demand), usd_per_hour, at, optional source/weight."""
    key = (row["gpu"].strip().upper(), row["provider"].strip().lower(),
           (row.get("market") or "spot").strip().lower())
    return Quote(key, float(row["usd_per_hour"]), float(row["at"]), float(row.get("weight") or 1.0),
                 row.get("source", ""))


class Reliability:
    """Gamma-Poisson estimate of interruptions per hour."""

    def __init__(self, prior_rate=0.02, prior_hours=50.0):
        self.a0 = prior_rate * prior_hours   # prior interruptions
        self.b0 = prior_hours                # prior hours
        self.logs = {}

    def add(self, key, hours, interruptions):
        h, k = self.logs.get(key, (0.0, 0))
        self.logs[key] = (h + float(hours), k + int(interruptions))

    def posterior(self, key):
        h, k = self.logs.get(key, (0.0, 0))
        return self.a0 + k, self.b0 + h

    def rate(self, key):
        a, b = self.posterior(key)
        return a / b

    def sample(self, key, rng):
        a, b = self.posterior(key)
        return rng.gammavariate(a, 1 / b)


def best_interval(rate, save_hours):
    if save_hours <= 0 or rate <= 0:
        return None
    return math.sqrt(2 * save_hours / rate)


def cost_per_useful_hour(price, rate, restart_hours, save_hours=0.0, interval=None):
    if interval is None:
        interval = best_interval(rate, save_hours)
    lost = restart_hours + (interval / 2 if interval else 0.0)
    overhead = (save_hours / interval) if interval else 0.0
    return price * (1 + rate * lost + overhead)


class Market:
    def __init__(self, prices=(), reliability=None):
        self.prices = list(prices)
        self.rel = reliability or Reliability()

    def keys(self, gpu=None):
        ks = sorted({q.key for q in self.prices})
        return [k for k in ks if gpu is None or k[0] == gpu.upper()]

    def option(self, key, now, job_hours, restart_hours, save_hours=0.0, draws=2000, seed=0, **kw):
        qs = [q for q in self.prices if q.key == key]
        kw.setdefault("half_life_days", 3.0)
        kw.setdefault("stale_days", 2.0)
        kw.setdefault("min_effective_n", 3.0)
        est = estimate(qs, now, key=key, **kw)
        on_demand = key[2] != "spot"
        rate = 0.0 if on_demand else self.rel.rate(key)
        expected = cost_per_useful_hour(est.value, rate, restart_hours, save_hours)
        rng = random.Random(seed)
        sims = []
        for _ in range(draws):
            price = rng.uniform(est.low, est.high)
            r = 0.0 if on_demand else self.rel.sample(key, rng)
            sims.append(cost_per_useful_hour(price, r, restart_hours, save_hours) * job_hours)
        sims.sort()
        h, k = self.rel.logs.get(key, (0.0, 0))
        interval = None if on_demand else best_interval(rate, save_hours)
        return {
            "gpu": key[0], "provider": key[1], "market": key[2],
            "list_price": round(est.value, 3),
            "interruptions_per_100h": round(100 * rate, 2),
            "history_hours": round(h), "interruptions_seen": k,
            "save_every_hours": round(interval, 2) if interval else None,
            "cost_per_useful_hour": round(expected, 3),
            "job_cost": round(expected * job_hours, 2),
            "job_cost_low": round(percentile(sims, 0.05), 2),
            "job_cost_high": round(percentile(sims, 0.95), 2),
            "expected_interruptions": round(rate * job_hours, 1),
            "thin": est.thin, "stale": est.stale,
        }

    def rank(self, gpu, now, job_hours, restart_hours, save_hours=0.0, **kw):
        opts = [self.option(k, now, job_hours, restart_hours, save_hours, **kw) for k in self.keys(gpu)]
        return sorted(opts, key=lambda o: o["job_cost"])
