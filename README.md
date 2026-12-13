# rate-index

A fair price, with an honest band, from quotes that are sparse, noisy and
getting older. Two uses share one estimator:

- **Freight lanes:** rate per mile for (origin, destination, equipment),
  a price for a load, and a check on carrier bids that look too good.
- **GPU capacity:** expected cost of a job per provider, counting spot
  interruptions and restart time, not just the list price.

Standard library only. Python 3.9+.

## See it run

All output below is from running the CLI and API on the synthetic data in `examples/`, evaluated as of `2026-12-12T18:00:00Z`.

![Terminal: freight rates for three lanes and a flagged carrier bid](docs/images/freight-cli.png)

1. **Rate with a band:** Dallas to Atlanta has 47 quotes, so the rate comes with a tight 90% band.
2. **Outliers dropped:** bids at $21.51/mi and $0.22/mi are left out by the robust z-score.
3. **Thin lane:** Chicago to Atlanta has only 2 quotes, so it is blended with the IL to GA and all-van levels.
4. **No quotes:** Fort Worth to Atlanta has none, so it falls back to the TX to GA state pair.
5. **Bid check:** a $1,250 bid is 73% of the lane rate, gets flagged, and the command exits with code 1.

![Terminal: H100 providers ranked by expected job cost](docs/images/gpu-cli.png)

1. **Columns:** list price, interruptions per 100 hours, cost per useful hour after restarts and saves, and total job cost with a 90% band.
2. **Cheapest spot:** neocloud-c is interrupted most often but still has the lowest expected cost for this job.
3. **On-demand:** no interruptions, but about 4x the cost of the best spot option.
4. **No saving needed:** with `--save-min 0` (a job that can pause), the save overhead drops out and every spot cost falls.

![Terminal: the JSON API answering a quote, taking new loads, and re-quoting](docs/images/json-api.png)

1. **Server:** `rate-index serve` loads the CSVs and keeps posted rows in `rates.db`.
2. **Thin quote:** the Chicago to Atlanta lane starts with 2 quotes and borrowed levels.
3. **Post loads:** two new loads are added with `POST /freight/quotes`.
4. **Re-quote:** the same request now counts 4 quotes and the rate moves.
5. **GPU ranking:** `GET /gpu/rank` returns the same order as the CLI.

To reproduce: `pip install .`, `python examples/make_examples.py`, then the commands shown in each image (the API image uses a server on port 9140).

## How the estimate works

For one key:

1. Each quote is weighted by `0.5 ** (age / half_life)`, so last week counts more than last month.
2. Outliers are dropped by a robust z-score (weighted median and MAD). A
   $16,800 load on a $1,700 lane is a typo, not a signal.
3. The rate is the weighted median of what's left.
4. A bootstrap that resamples by weight gives a 90% band, and the middle
   half of quotes gives the typical range.
5. The result is marked **thin** when the effective sample size is small,
   and **stale** when the newest quote is old.

A thin key borrows from broader ones: a lane from its state pair, then from
every lane with that equipment. Each level is blended in proportion to how
much data it has, and the band is widened to cover the lane's own quotes,
so borrowing never makes the answer look surer than it is.

## Freight

```bash
pip install .
python examples/make_examples.py
rate-index freight --freight examples/freight_quotes.csv --now 2026-12-12T18:00:00Z \
    --from "Dallas, TX" --to "Atlanta, GA" --miles 781
```

```
Dallas, TX -> Atlanta, GA, van, 781 mi
  rate      $2.20/mi  (90% band $2.14 to $2.23)
  price     $1,720  (band $1,670 to $1,740; middle half of loads $1,620 to $1,770)
  based on  47 quotes, 36.2 effective after time decay
  ignored outlier 21.51/mi (bid)
  ignored outlier 0.22/mi (bid)
```

A lane with two loads leans on its region, and a lane with none says so:

```
Chicago, IL -> Atlanta, GA, van, 716 mi
  rate      $2.28/mi  (90% band $2.26 to $2.61)
  thin: blended with IL -> GA -> van, * -> * -> van

Fort Worth, TX -> Atlanta, GA, van, 810 mi
  rate      $2.14/mi  (90% band $2.11 to $2.21)
  no quotes on this lane: using TX -> GA -> van
```

Checking a carrier's bid:

```
$ rate-index freight ... --from "Dallas, TX" --to "Atlanta, GA" --miles 781 --bid 1250
bid $1.60/mi vs lane $2.20/mi (73%): CHECK THIS CARRIER
  - bid is 27% under the lane rate; verify the carrier before tendering (authority age, contact changes, call back on a known number)
```

A bid far under market can be a sign of double brokering or a stolen
carrier identity, which Verisk CargoNet expects to drive more cargo theft.
The exit code is 1 for a flagged bid.

## GPU capacity

On spot capacity, each interruption costs a restart plus the work since the
last save:

```
cost per useful hour = price * (1 + rate * (restart + interval / 2)) + price * save / interval
```

The best save interval is `sqrt(2 * save / rate)` (Young, 1974). A job that
can pause without saving its own state has `save = 0`. Interruption rates
come from logs of hours run, with a gamma prior, so 40 quiet hours aren't
read as "never fails".

```
$ rate-index gpu --gpu-prices examples/gpu_prices.csv --gpu-logs examples/gpu_logs.csv \
    --now 2026-12-12T18:00:00Z --gpu H100 --hours 40 --save-min 6
H100 for 40 hours of work, 15 min per restart, 6 min per save
  provider     market     list $/h int/100h $/useful h  job cost  90% band
  neocloud-c   spot           1.52     8.32      1.748     69.90  68.45 to 72.07
  cloud-b      spot           2.12     1.68      2.248     89.94  86.10 to 90.70
  cloud-a      spot           2.43     0.37      2.496     99.85  98.34 to 101.24
  cloud-a      on-demand      6.88     0.00      6.877    275.08  262.37 to 279.99
```

## JSON API

```bash
rate-index serve --freight examples/freight_quotes.csv --gpu-prices examples/gpu_prices.csv \
    --gpu-logs examples/gpu_logs.csv --db rates.db
```

| Route | What |
|---|---|
| `GET /freight/quote?origin=&destination=&equipment=&miles=` | rate, price and band |
| `GET /freight/check-bid?...&bid=` | bid against the lane rate |
| `GET /gpu/rank?gpu=&hours=&restart_min=&save_min=` | providers by expected job cost |
| `POST /freight/quotes`, `/gpu/prices`, `/gpu/interruptions` | add data (one row or a list) |
| `GET /health` | counts |

Every GET takes `now=` to replay an answer as of a past time. Posted rows
are kept in the SQLite file given by `--db`.

## Data

All example data is synthetic, made by `examples/make_examples.py`. The
provider names are made up and none of the prices are real quotes.

| File | Columns |
|---|---|
| freight quotes | origin, destination, equipment, total_usd, miles, at, source, weight (optional) |
| GPU prices | gpu, provider, market (spot or on-demand), usd_per_hour, at, source |
| GPU logs | gpu, provider, market, hours, interruptions |

`at` is ISO 8601 or unix seconds.

## Limits

- Freight rates are all-in; fuel is not split out, and seasonality is only
  handled through time decay.
- Lanes are named by market as given. Nearby markets are not merged
  except through the state-pair fallback.
- The GPU model assumes interruptions arrive at a steady rate. Real
  interruptions cluster, so the band is a floor on the uncertainty.

## License

MIT
