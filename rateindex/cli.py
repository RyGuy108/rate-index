"""rate-index: a fair price, with a band, from sparse and aging quotes."""

import argparse
import json
import sys
import time

from . import __version__, api
from .data import Store, read_csv, when


def build(a):
    index = api.Index(Store(a.db) if getattr(a, "db", None) else None)
    for path in a.freight or []:
        for r in read_csv(path):
            index.add("freight", r, persist=False)
    for path in a.gpu_prices or []:
        for r in read_csv(path):
            index.add("gpu_price", r, persist=False)
    for path in a.gpu_logs or []:
        for r in read_csv(path):
            index.add("gpu_log", r, persist=False)
    return index


def _flags(r):
    out = []
    if r.get("n") == 0:
        out.append("no quotes on this lane: using " + " -> ".join(r["borrowed_from"][0]))
    elif r.get("borrowed_from"):
        out.append("thin: blended with " + ", ".join(" -> ".join(k) for k in r["borrowed_from"]))
    elif r.get("thin"):
        out.append("thin: few recent quotes")
    if r.get("stale"):
        out.append(f"stale: newest quote {r['newest_age_days']:.0f} days old")
    for o in r.get("outliers", []):
        out.append(f"ignored outlier {o['value']:.2f}/mi ({o['source']})")
    return out


def cmd_freight(a):
    index = build(a)
    now = when(a.now) if a.now else time.time()
    if a.bid is not None:
        r = index.lanes.check_bid(a.origin, a.destination, a.equipment, a.miles, a.bid, now)
        if a.json:
            print(json.dumps(r, indent=2))
        else:
            print(f"bid ${r['bid_per_mile']:.2f}/mi vs lane ${r['lane_rate']:.2f}/mi "
                  f"({100 * r['ratio']:.0f}%): {'ok' if r['ok'] else 'CHECK THIS CARRIER'}")
            for f in r["flags"]:
                print(f"  - {f}")
        return 0 if r["ok"] else 1
    r = index.lanes.quote(a.origin, a.destination, a.equipment, a.miles, now)
    if a.json:
        print(json.dumps(r, indent=2))
        return 0
    o, d, e = r["key"]
    print(f"{o} -> {d}, {e}, {a.miles:.0f} mi")
    print(f"  rate      ${r['rate_per_mile']:.2f}/mi  (90% band ${r['low']:.2f} to ${r['high']:.2f})")
    print(f"  price     ${r['price']:,}  (band ${r['price_low']:,} to ${r['price_high']:,}; "
          f"middle half of loads ${r['typical_low']:,} to ${r['typical_high']:,})")
    print(f"  based on  {r['n']} quotes, {r['effective_n']:.1f} effective after time decay")
    for f in _flags(r):
        print(f"  {f}")
    return 0


def cmd_gpu(a):
    index = build(a)
    now = when(a.now) if a.now else time.time()
    opts = index.market.rank(a.gpu, now, a.hours, a.restart_min / 60, a.save_min / 60)
    if not opts:
        print(f"rate-index: no prices for {a.gpu}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(opts, indent=2))
        return 0
    print(f"{a.gpu.upper()} for {a.hours:g} hours of work, {a.restart_min:g} min per restart"
          + (f", {a.save_min:g} min per save" if a.save_min else ", no saving needed"))
    print(f"  {'provider':<12} {'market':<10} {'list $/h':>8} {'int/100h':>8} {'$/useful h':>10} "
          f"{'job cost':>9}  90% band")
    for o in opts:
        note = " (little history)" if o["history_hours"] < 200 and o["market"] == "spot" else ""
        print(f"  {o['provider']:<12} {o['market']:<10} {o['list_price']:>8.2f} "
              f"{o['interruptions_per_100h']:>8.2f} {o['cost_per_useful_hour']:>10.3f} "
              f"{o['job_cost']:>9.2f}  {o['job_cost_low']:.2f} to {o['job_cost_high']:.2f}{note}")
    return 0


def cmd_serve(a):
    index = build(a)
    srv = api.make_server(index, a.host, a.port)
    print(f"serving on http://{a.host}:{srv.server_address[1]}", file=sys.stderr)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rate-index", description=__doc__)
    ap.add_argument("--version", action="version", version=f"rate-index {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def data_args(p):
        p.add_argument("--freight", action="append", help="CSV of freight quotes")
        p.add_argument("--gpu-prices", action="append", help="CSV of GPU prices")
        p.add_argument("--gpu-logs", action="append", help="CSV of hours run and interruptions")
        p.add_argument("--now", help="evaluate as of this time (ISO or unix)")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("freight", help="rate for a lane, or check a carrier's bid")
    data_args(p)
    p.add_argument("--from", dest="origin", required=True)
    p.add_argument("--to", dest="destination", required=True)
    p.add_argument("--equipment", default="van")
    p.add_argument("--miles", type=float, required=True)
    p.add_argument("--bid", type=float, help="a carrier's all-in bid in USD")
    p.set_defaults(fn=cmd_freight)

    p = sub.add_parser("gpu", help="rank providers by expected cost of a job")
    data_args(p)
    p.add_argument("--gpu", required=True)
    p.add_argument("--hours", type=float, required=True, help="hours of useful work")
    p.add_argument("--restart-min", type=float, default=15)
    p.add_argument("--save-min", type=float, default=0, help="minutes per save; 0 if the job can pause")
    p.set_defaults(fn=cmd_gpu)

    p = sub.add_parser("serve", help="run the JSON API")
    data_args(p)
    p.add_argument("--db", help="SQLite file that keeps posted quotes")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8080)
    p.set_defaults(fn=cmd_serve)

    a = ap.parse_args(argv)
    try:
        return a.fn(a)
    except (OSError, ValueError, KeyError) as e:
        print(f"rate-index: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
