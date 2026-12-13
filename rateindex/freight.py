"""Freight lanes: rate per mile by (origin, destination, equipment).

A quote is what a load paid or was offered, all-in, with its miles. Lanes
are named by market ("Dallas, TX"). A thin lane borrows from the state pair,
then from every lane with the same equipment.

check_bid flags a carrier bid far below the lane's going rate. A bid that
looks too good is a known sign of double brokering or a stolen identity,
which a broker would otherwise catch on the phone.
"""

import math

from .core import DAY, Quote, pooled

EQUIPMENT = {"van": "van", "dry van": "van", "v": "van", "reefer": "reefer", "r": "reefer",
             "flatbed": "flatbed", "f": "flatbed", "fb": "flatbed"}


def market(name):
    name = " ".join(name.split()).strip()
    if "," not in name:
        raise ValueError(f"market should look like 'Dallas, TX': {name!r}")
    city, state = name.rsplit(",", 1)
    return f"{city.strip().title()}, {state.strip().upper()}"


def state(m):
    return m.rsplit(",", 1)[1].strip()


def equipment(e):
    try:
        return EQUIPMENT[e.strip().lower()]
    except KeyError:
        raise ValueError(f"unknown equipment {e!r}; use van, reefer or flatbed")


def miles_between(a, b):
    """Great-circle miles times 1.2 for roads, from (lat, lon) pairs."""
    (la1, lo1), (la2, lo2) = a, b
    p1, p2 = math.radians(la1), math.radians(la2)
    dp, dl = p2 - p1, math.radians(lo2 - lo1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 1.2 * 2 * 3958.8 * math.asin(math.sqrt(h))


def to_quote(row):
    """row: origin, destination, equipment, total_usd, miles, at (unix), optional source/weight."""
    miles = float(row["miles"])
    if miles <= 0:
        raise ValueError("miles must be positive")
    key = (market(row["origin"]), market(row["destination"]), equipment(row["equipment"]))
    return Quote(key, float(row["total_usd"]) / miles, float(row["at"]),
                 float(row.get("weight") or 1.0), row.get("source", ""), {"miles": miles})


class Lanes:
    def __init__(self, quotes=()):
        self.quotes = list(quotes)

    def add(self, q):
        self.quotes.append(q)

    def chain(self, origin, destination, equip):
        o, d, e = market(origin), market(destination), equipment(equip)
        lane = [q for q in self.quotes if q.key == (o, d, e)]
        states = [q for q in self.quotes if q.key[2] == e and state(q.key[0]) == state(o)
                  and state(q.key[1]) == state(d)]
        allq = [q for q in self.quotes if q.key[2] == e]
        return [((o, d, e), lane), ((state(o), state(d), e), states), (("*", "*", e), allq)]

    def rate(self, origin, destination, equip, now, **kw):
        kw.setdefault("half_life_days", 10.0)
        kw.setdefault("stale_days", 7.0)
        return pooled(self.chain(origin, destination, equip), now, **kw)

    def quote(self, origin, destination, equip, miles, now, **kw):
        est = self.rate(origin, destination, equip, now, **kw)
        out = est.as_dict(4)
        out.update(miles=miles, rate_per_mile=out.pop("value"),
                   price=round(est.value * miles), price_low=round(est.low * miles),
                   price_high=round(est.high * miles),
                   typical_low=round(est.spread[0] * miles), typical_high=round(est.spread[1] * miles))
        return out

    def check_bid(self, origin, destination, equip, miles, bid_usd, now, floor=0.8, **kw):
        est = self.rate(origin, destination, equip, now, **kw)
        rpm = bid_usd / miles
        ratio = rpm / est.value
        flags = []
        if ratio < floor:
            flags.append(f"bid is {100 * (1 - ratio):.0f}% under the lane rate; verify the carrier "
                         "before tendering (authority age, contact changes, call back on a known number)")
        if est.thin:
            flags.append("lane has little recent data; rate is partly borrowed from broader lanes")
        if est.stale:
            flags.append(f"newest quote on this lane is {est.newest_age_days:.0f} days old")
        return {"bid_per_mile": round(rpm, 3), "lane_rate": round(est.value, 3),
                "ratio": round(ratio, 3), "ok": ratio >= floor, "flags": flags}
