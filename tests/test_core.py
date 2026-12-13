import random
import unittest

from rateindex.core import (DAY, Quote, decay, effective_n, estimate, percentile, pooled,
                            weighted_median, weighted_quantile)


def quotes(key, values, now, age=1.0):
    return [Quote(key, v, now - age * DAY) for v in values]


class CoreTests(unittest.TestCase):
    NOW = 1000 * DAY

    def test_weighted_median(self):
        self.assertEqual(weighted_median([1, 2, 3, 4], [1, 1, 1, 1]), 2.5)
        self.assertEqual(weighted_median([1, 2, 3], [1, 1, 5]), 3)
        self.assertEqual(weighted_quantile([1, 2, 3, 4], [1, 1, 1, 1], 0.25), 1)
        with self.assertRaises(ValueError):
            weighted_median([1], [0])

    def test_decay_and_effective_n(self):
        self.assertAlmostEqual(decay(14, 14), 0.5)
        self.assertEqual(decay(-3, 14), 1.0)
        self.assertAlmostEqual(effective_n([1, 1, 1, 1]), 4)
        self.assertAlmostEqual(effective_n([1, 0, 0]), 1)
        self.assertEqual(percentile([1, 2, 3], 0.5), 2)

    def test_recent_quotes_count_more(self):
        old = [Quote(("k",), 1.0, self.NOW - 60 * DAY) for _ in range(5)]
        new = [Quote(("k",), 2.0, self.NOW - 1 * DAY) for _ in range(3)]
        self.assertEqual(estimate(old + new, self.NOW, half_life_days=7).value, 2.0)
        self.assertEqual(estimate(old + new, self.NOW, half_life_days=1000).value, 1.0)

    def test_outliers_dropped(self):
        rng = random.Random(3)
        qs = quotes(("k",), [rng.gauss(2.0, 0.1) for _ in range(30)] + [0.2, 21.0], self.NOW)
        e = estimate(qs, self.NOW)
        self.assertEqual(sorted(q.value for q in e.outliers), [0.2, 21.0])
        self.assertLess(e.low, e.value)
        self.assertGreater(e.high, e.value)
        self.assertAlmostEqual(e.value, 2.0, delta=0.08)
        self.assertLessEqual(e.spread[0], e.value)
        self.assertGreaterEqual(e.spread[1], e.value)

    def test_identical_values_are_not_outliers(self):
        e = estimate(quotes(("k",), [5, 5, 5, 5, 5.2], self.NOW), self.NOW)
        self.assertEqual(e.value, 5)
        self.assertEqual(len(e.outliers), 1)  # 5.2 is far when everything else is exactly 5
        e = estimate(quotes(("k",), [5, 9], self.NOW), self.NOW)
        self.assertEqual(e.outliers, [])

    def test_thin_and_stale(self):
        e = estimate(quotes(("k",), [1, 2], self.NOW, age=30), self.NOW)
        self.assertTrue(e.thin)
        self.assertTrue(e.stale)
        e = estimate(quotes(("k",), [1] * 20, self.NOW, age=1), self.NOW)
        self.assertFalse(e.thin or e.stale)

    def test_band_is_reproducible(self):
        qs = quotes(("k",), [1, 2, 3, 4, 5, 6, 7], self.NOW)
        a, b = estimate(qs, self.NOW, seed=1), estimate(qs, self.NOW, seed=1)
        self.assertEqual((a.low, a.high), (b.low, b.high))


class PoolingTests(unittest.TestCase):
    NOW = 1000 * DAY

    def test_thin_key_leans_on_broad(self):
        broad = quotes(("*",), [2.0] * 30 + [2.1] * 30, self.NOW)
        thin = quotes(("a",), [3.0], self.NOW)
        e = pooled([(("a",), thin), (("*",), broad)], self.NOW, prior_strength=5)
        self.assertTrue(2.0 < e.value < 2.4)
        self.assertEqual(e.borrowed_from, [("*",)])
        self.assertGreaterEqual(e.high, 3.0)  # the band still covers the lane's own quote

    def test_rich_key_stands_alone(self):
        own = quotes(("a",), [3.0] * 20, self.NOW)
        broad = quotes(("*",), [2.0] * 50, self.NOW)
        e = pooled([(("a",), own), (("*",), broad)], self.NOW)
        self.assertEqual((e.value, e.borrowed_from), (3.0, []))

    def test_empty_key_uses_next_level(self):
        mid = quotes(("TX",), [2.5] * 10, self.NOW)
        e = pooled([(("a",), []), (("TX",), mid), (("*",), quotes(("*",), [9] * 10, self.NOW))], self.NOW)
        self.assertEqual((e.n, e.value, e.borrowed_from, e.key), (0, 2.5, [("TX",)], ("a",)))
        with self.assertRaises(ValueError):
            pooled([(("a",), [])], self.NOW)
