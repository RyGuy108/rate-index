"""Writes synthetic example data. None of these prices are real market data.

freight_quotes.csv  lanes with plenty of data, a thin lane, an empty lane
                    that has to borrow, a stale lane, and two typos
gpu_prices.csv      hourly prices for H100 and A100 at three made-up providers
gpu_logs.csv        hours run and interruptions seen per provider
"""

import csv
import os
import random
from datetime import datetime, timedelta, timezone

NOW = datetime(2026, 12, 12, 18, 0, tzinfo=timezone.utc)
HERE = os.path.dirname(os.path.abspath(__file__))

LANES = [  # origin, destination, equipment, miles, rate per mile, loads, max age in days
    ("Dallas, TX", "Atlanta, GA", "van", 781, 2.15, 45, 28),
    ("Houston, TX", "Atlanta, GA", "van", 789, 2.05, 20, 28),
    ("Dallas, TX", "Houston, TX", "reefer", 239, 3.40, 25, 21),
    ("Chicago, IL", "Atlanta, GA", "van", 716, 2.45, 2, 6),
    ("Los Angeles, CA", "Phoenix, AZ", "flatbed", 372, 3.10, 8, 40),
    ("Chicago, IL", "Dallas, TX", "van", 967, 1.85, 30, 28),
]


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def freight(rng):
    rows = []
    for o, d, e, miles, rpm, n, max_age in LANES:
        for _ in range(n):
            age = rng.uniform(0.2, max_age)
            if o == "Los Angeles, CA":
                age += 18  # nothing recent on this lane
            noise = rng.gauss(0, 0.12) + 0.01 * (max_age - age) / max_age  # rates rising a little
            total = round((rpm + noise) * miles, -1)
            rows.append([o, d, e, total, miles, iso(NOW - timedelta(days=age)), rng.choice(["tender", "spot board", "bid"])])
    rows.append(["Dallas, TX", "Atlanta, GA", "van", 168, 781, iso(NOW - timedelta(days=3)), "bid"])   # $0.22/mi typo
    rows.append(["Dallas, TX", "Atlanta, GA", "van", 16800, 781, iso(NOW - timedelta(days=5)), "bid"])  # extra zero
    rows.sort(key=lambda r: r[5])
    return ["origin", "destination", "equipment", "total_usd", "miles", "at", "source"], rows


PROVIDERS = [  # gpu, provider, market, price, hours logged, interruptions per hour
    ("H100", "cloud-a", "spot", 2.45, 4000, 0.004),
    ("H100", "cloud-a", "on-demand", 6.90, 0, 0),
    ("H100", "cloud-b", "spot", 2.10, 1500, 0.02),
    ("H100", "neocloud-c", "spot", 1.55, 900, 0.09),
    ("A100", "cloud-a", "spot", 1.20, 3000, 0.01),
    ("A100", "neocloud-c", "spot", 0.85, 40, 0.0),
]


def gpu(rng):
    prices, logs = [], []
    for g, p, m, price, hours, rate in PROVIDERS:
        for _ in range(12):
            age = rng.uniform(0, 4)
            prices.append([g, p, m, round(price * (1 + rng.gauss(0, 0.06)), 3),
                           iso(NOW - timedelta(days=age)), "price feed"])
        if hours:
            k = sum(1 for _ in range(int(hours)) if rng.random() < rate)
            logs.append([g, p, m, hours, k])
    prices.sort(key=lambda r: r[4])
    return (["gpu", "provider", "market", "usd_per_hour", "at", "source"], prices,
            ["gpu", "provider", "market", "hours", "interruptions"], logs)


def write(name, header, rows):
    with open(os.path.join(HERE, name), "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


if __name__ == "__main__":
    rng = random.Random(7)
    write("freight_quotes.csv", *freight(rng))
    ph, pr, lh, lr = gpu(rng)
    write("gpu_prices.csv", ph, pr)
    write("gpu_logs.csv", lh, lr)
