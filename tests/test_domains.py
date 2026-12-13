import json
import os
import threading
import unittest
import urllib.request

from rateindex import api, freight, gpu
from rateindex.core import DAY, Quote
from rateindex.data import Store, read_csv, when
from rateindex.cli import main

EX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "examples")
NOW = when("2026-12-12T18:00:00Z")


def example_index():
    idx = api.Index()
    for name, kind in (("freight_quotes.csv", "freight"), ("gpu_prices.csv", "gpu_price"),
                       ("gpu_logs.csv", "gpu_log")):
        for r in read_csv(os.path.join(EX, name)):
            idx.add(kind, r, persist=False)
    return idx


class FreightTests(unittest.TestCase):
    def setUp(self):
        self.idx = example_index()

    def test_names(self):
        self.assertEqual(freight.market("  dallas ,tx "), "Dallas, TX")
        self.assertEqual(freight.equipment("Dry Van"), "van")
        with self.assertRaises(ValueError):
            freight.market("Dallas")
        with self.assertRaises(ValueError):
            freight.equipment("tanker")
        self.assertAlmostEqual(freight.miles_between((32.78, -96.80), (33.75, -84.39)), 869, delta=15)

    def test_rich_lane(self):
        q = self.idx.lanes.quote("Dallas, TX", "Atlanta, GA", "van", 781, NOW)
        self.assertAlmostEqual(q["rate_per_mile"], 2.15, delta=0.1)
        self.assertFalse(q["thin"])
        self.assertEqual(len(q["outliers"]), 2)
        self.assertTrue(q["price_low"] <= q["price"] <= q["price_high"])

    def test_thin_empty_and_stale_lanes(self):
        thin = self.idx.lanes.quote("Chicago, IL", "Atlanta, GA", "van", 716, NOW)
        self.assertTrue(thin["thin"])
        self.assertTrue(thin["borrowed_from"])
        empty = self.idx.lanes.quote("Fort Worth, TX", "Atlanta, GA", "van", 810, NOW)
        self.assertEqual((empty["n"], empty["borrowed_from"]), (0, [["TX", "GA", "van"]]))
        stale = self.idx.lanes.quote("Los Angeles, CA", "Phoenix, AZ", "flatbed", 372, NOW)
        self.assertTrue(stale["stale"])

    def test_check_bid(self):
        low = self.idx.lanes.check_bid("Dallas, TX", "Atlanta, GA", "van", 781, 1250, NOW)
        self.assertFalse(low["ok"])
        fair = self.idx.lanes.check_bid("Dallas, TX", "Atlanta, GA", "van", 781, 1700, NOW)
        self.assertTrue(fair["ok"])
        self.assertEqual(fair["flags"], [])

    def test_bad_miles(self):
        with self.assertRaises(ValueError):
            freight.to_quote({"origin": "A, TX", "destination": "B, TX", "equipment": "van",
                              "total_usd": 100, "miles": 0, "at": 0})


class GpuTests(unittest.TestCase):
    def test_formula(self):
        self.assertEqual(gpu.cost_per_useful_hour(2.0, 0.0, 0.5), 2.0)
        self.assertAlmostEqual(gpu.cost_per_useful_hour(2.0, 0.1, 0.5), 2.1)
        self.assertAlmostEqual(gpu.best_interval(0.02, 0.1), (2 * 0.1 / 0.02) ** 0.5)
        self.assertIsNone(gpu.best_interval(0.02, 0))
        # saving at the best interval costs less than saving twice as often
        best = gpu.cost_per_useful_hour(2.0, 0.05, 0.25, 0.1)
        worse = gpu.cost_per_useful_hour(2.0, 0.05, 0.25, 0.1, interval=gpu.best_interval(0.05, 0.1) / 2)
        self.assertLess(best, worse)

    def test_reliability_prior(self):
        r = gpu.Reliability(prior_rate=0.02, prior_hours=50)
        k = ("H100", "x", "spot")
        self.assertAlmostEqual(r.rate(k), 0.02)
        r.add(k, 40, 0)
        self.assertGreater(r.rate(k), 0)  # 40 quiet hours don't prove it never fails
        r.add(k, 10000, 500)
        self.assertAlmostEqual(r.rate(k), 0.05, delta=0.002)

    def test_rank(self):
        idx = example_index()
        opts = idx.market.rank("H100", NOW, 40, 0.25)
        self.assertEqual(opts[0]["provider"], "neocloud-c")
        self.assertEqual(opts[-1]["market"], "on-demand")
        self.assertEqual(opts[-1]["interruptions_per_100h"], 0)
        # a job that has to save often makes the unreliable provider less attractive
        cheap = lambda o: [x for x in o if x["provider"] == "neocloud-c"][0]
        saving = idx.market.rank("H100", NOW, 40, 0.25, save_hours=0.1)
        self.assertGreater(cheap(saving)["cost_per_useful_hour"], cheap(opts)["cost_per_useful_hour"])
        self.assertTrue(all(o["job_cost_low"] <= o["job_cost"] * 1.02 for o in opts))
        self.assertEqual(idx.market.rank("B200", NOW, 1, 0.25), [])


class ApiTests(unittest.TestCase):
    def test_handle(self):
        idx = example_index()
        q = "origin=Dallas, TX&destination=Atlanta, GA&equipment=van&miles=781&now=2026-12-12T18:00:00Z"
        status, body = api.handle(idx, "GET", "/freight/quote", q, None)
        self.assertEqual(status, 200)
        self.assertIn("price", body)
        status, body = api.handle(idx, "GET", "/gpu/rank", "gpu=h100&hours=10&now=2026-12-12T18:00:00Z", None)
        self.assertEqual((status, body["gpu"]), (200, "H100"))
        self.assertEqual(api.handle(idx, "GET", "/nope", "", None)[0], 404)

    def test_post_persists(self):
        store = Store()
        idx = api.Index(store)
        row = {"origin": "Reno, NV", "destination": "Boise, ID", "equipment": "van",
               "total_usd": 1000, "miles": 430, "at": "2026-12-12T10:00:00Z"}
        self.assertEqual(api.handle(idx, "POST", "/freight/quotes", "", [row, row])[0], 201)
        self.assertEqual(len(api.Index(store).lanes.quotes), 2)

    def test_server(self):
        srv = api.make_server(example_index(), port=0)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(base + "/health") as r:
                self.assertTrue(json.loads(r.read())["ok"])
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                opener.open(base + "/freight/quote?origin=Dallas,%20TX")
            self.assertEqual(ctx.exception.code, 400)
        finally:
            srv.shutdown()
            srv.server_close()


class CliTests(unittest.TestCase):
    def test_exit_codes(self):
        import io
        from contextlib import redirect_stdout
        args = ["--freight", os.path.join(EX, "freight_quotes.csv"), "--now", "2026-12-12T18:00:00Z",
                "--from", "Dallas, TX", "--to", "Atlanta, GA", "--miles", "781"]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["freight"] + args), 0)
            self.assertEqual(main(["freight"] + args + ["--bid", "1200"]), 1)
            self.assertEqual(main(["gpu", "--gpu-prices", os.path.join(EX, "gpu_prices.csv"),
                                   "--gpu", "H100", "--hours", "5", "--now", "2026-12-12T18:00:00Z"]), 0)
