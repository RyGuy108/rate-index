"""A small JSON API over the freight and GPU indexes.

GET  /freight/quote?origin=Dallas, TX&destination=Atlanta, GA&equipment=van&miles=781
GET  /freight/check-bid?...&miles=781&bid=1400
GET  /gpu/rank?gpu=H100&hours=40&restart_min=15&save_min=0
POST /freight/quotes      {"origin", "destination", "equipment", "total_usd", "miles", "at"}
POST /gpu/prices          {"gpu", "provider", "market", "usd_per_hour", "at"}
POST /gpu/interruptions   {"gpu", "provider", "market", "hours", "interruptions"}
GET  /health

Every GET takes an optional now= (unix or ISO time) so results can be replayed.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import freight, gpu
from .data import Store, when


class Index:
    def __init__(self, store=None):
        self.store = store or Store()
        self.lock = threading.Lock()
        self.lanes = freight.Lanes()
        self.market = gpu.Market()
        for r in self.store.rows("freight"):
            self.lanes.add(freight.to_quote(r))
        for r in self.store.rows("gpu_price"):
            self.market.prices.append(gpu.to_price(r))
        for r in self.store.rows("gpu_log"):
            self._log(r)

    def _log(self, r):
        key = (r["gpu"].strip().upper(), r["provider"].strip().lower(), (r.get("market") or "spot").lower())
        self.market.rel.add(key, r["hours"], r["interruptions"])

    def add(self, kind, row, persist=True):
        row = dict(row)
        if "at" in row:
            row["at"] = when(row["at"])
        with self.lock:
            if kind == "freight":
                self.lanes.add(freight.to_quote(row))
            elif kind == "gpu_price":
                self.market.prices.append(gpu.to_price(row))
            elif kind == "gpu_log":
                self._log(row)
            if persist:
                self.store.add(kind, row)


def _num(q, name, default=None):
    if name not in q:
        if default is None:
            raise ValueError(f"missing {name}")
        return default
    return float(q[name])


def handle(index, method, path, query, body):
    """Route a request; returns (status, payload). Kept free of HTTP details for tests."""
    q = {k: v[-1] for k, v in parse_qs(query).items()}
    now = when(q["now"]) if "now" in q else time.time()
    if method == "GET" and path == "/health":
        return 200, {"ok": True, "freight_quotes": len(index.lanes.quotes),
                     "gpu_prices": len(index.market.prices)}
    if method == "GET" and path == "/freight/quote":
        return 200, index.lanes.quote(q["origin"], q["destination"], q.get("equipment", "van"),
                                      _num(q, "miles"), now)
    if method == "GET" and path == "/freight/check-bid":
        return 200, index.lanes.check_bid(q["origin"], q["destination"], q.get("equipment", "van"),
                                          _num(q, "miles"), _num(q, "bid"), now)
    if method == "GET" and path == "/gpu/rank":
        opts = index.market.rank(q["gpu"], now, _num(q, "hours"), _num(q, "restart_min", 15) / 60,
                                 _num(q, "save_min", 0) / 60)
        if not opts:
            return 404, {"error": f"no prices for {q['gpu']}"}
        return 200, {"gpu": q["gpu"].upper(), "options": opts}
    routes = {"/freight/quotes": "freight", "/gpu/prices": "gpu_price", "/gpu/interruptions": "gpu_log"}
    if method == "POST" and path in routes:
        rows = body if isinstance(body, list) else [body]
        for r in rows:
            index.add(routes[path], r)
        return 201, {"added": len(rows)}
    return 404, {"error": f"no route {method} {path}"}


def make_server(index, host="127.0.0.1", port=8080):
    class H(BaseHTTPRequestHandler):
        def _go(self, method):
            u = urlparse(self.path)
            body = None
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(n) or b"null")
                except ValueError:
                    return self._send(400, {"error": "body is not JSON"})
            try:
                status, payload = handle(index, method, u.path, u.query, body)
            except KeyError as e:
                status, payload = 400, {"error": f"missing {e.args[0]}"}
            except ValueError as e:
                status, payload = 400, {"error": str(e)}
            self._send(status, payload)

        def _send(self, status, payload):
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer((host, port), H)
