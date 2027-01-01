# 📈 Market Data Fact-Checker

[![CI](https://github.com/RyMB-007/market-data-fact-checker/actions/workflows/ci.yml/badge.svg)](https://github.com/RyMB-007/market-data-fact-checker/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](https://github.com/RyMB-007/market-data-fact-checker/blob/main/LICENSE)

**CI for price data.** A GitHub Action (and CLI) that checks CSV, Parquet and JSON
datasets when they are committed, and blocks the merge when a vendor glitch would
poison a backtest: bad ticks, missing sessions, unadjusted splits and dividends,
format drift, or history that was quietly rewritten.

**See it work:** [this demo pull request](https://github.com/RyMB-007/market-data-demo/pull/1)
contains a bad vendor file, and the check catches it.

## What a report looks like

From the [demo dataset](https://github.com/RyMB-007/market-data-fact-checker/blob/main/examples/demo) ([full report](https://github.com/RyMB-007/market-data-fact-checker/blob/main/examples/demo/sample-report.md)):

| | Check | Symbol | When | What | Line |
|---|---|---|---|---|--:|
| 🔴 | Missing bars | CRUX | 2023-10-19 → 2023-10-27 | 7 missing session(s) | |
| 🔴 | Bad tick / flash crash | BOLT | 2023-06-27 | `adj_close` 64.37 → 25.388 (-60.6%, 63σ), back to 61.59 1 bar(s) later | 372 |
| 🔴 | Unadjusted split | DYNE | 2023-09-21 | `adj_close` 37.89 → 18.955 (-50.0%, 34σ): consistent with an unadjusted 2-for-1 split | 925 |
| 🔴 | Missing dividend adjustment | ACME | 2023-08-17 | dividend of 1.14 (1.18%) is not reflected in `adj_close`; the ex-date drop will look like a loss | 158 |

## Quick start

1. Copy [`examples/workflows/market-data.yml`](https://github.com/RyMB-007/market-data-fact-checker/blob/main/examples/workflows/market-data.yml) to
   `.github/workflows/` in the repo that holds your data.
2. Optional: copy [`examples/factcheck.yml`](https://github.com/RyMB-007/market-data-fact-checker/blob/main/examples/factcheck.yml) to `.factcheck.yml`
   and adjust it.
3. To make it a real gate, mark the check as **required** in the branch protection rules.
   Without that, a failed check is only a warning.

Common column names (`close`, `PX_LAST`, `4. close`, `AAPL.Close`, …) and the trading
calendar are detected automatically. Files that aren't price data are skipped and listed.

## What it checks

| Severity | Check |
|---|---|
| 🔴 high | **Bad tick**: an impossible move that reverses within 3 bars |
| 🔴 high | **Unadjusted split** (2:1, 10:1, 1:8, …) or **unit error** (×100, ×1000) |
| 🔴 high | **Missing dividend adjustment**: a recorded dividend that `adj_close` ignores |
| 🔴 high | Gap of 5 or more sessions · outlier of 50% or more · high below low · zero or negative price |
| 🔴 high | Unusable dates or numbers · conflicting duplicates · unreadable file · price column gone |
| 🔴 high | **History changed**: existing rows deleted, or old prices altered by 10% or more |
| 🟠 medium | Shorter gaps · missing intraday bars · smaller outliers · extreme high/low wicks · frozen prices |
| 🟠 medium | **Format drift**: mixed date layouts, `$` or thousands separators, symbol spelling |
| 🟠 medium | Small edits to old prices · changed column types · empty prices · data on closed-market days |
| 🟡 low | Routine re-adjustment of old prices · new columns · rows out of order · price moves on zero volume |

By default only high-severity findings block. Run `factcheck rules` for every rule name.

### How "statistically impossible" is decided

A move is flagged when it exceeds **12 robust standard deviations** *and* 10% (3% if it
reverses at once). Volatility is measured with the median absolute deviation, both over
the whole series and over the nearby 41 bars, and the larger one is used. So bad ticks
can't hide by inflating the volatility, and a genuinely wild month isn't flagged just
for being wild.

As a reality check, on a public file of
[S&P 500 prices from 2013 to 2018](https://github.com/plotly/datasets/blob/master/all_stocks_5yr.csv)
(619,040 rows, 505 symbols) it reports 29 high-severity findings. They include bad closes in
several stocks on 2017-09-14, an unadjusted Discovery split, and bars whose close lies
outside their own high/low range. A few are real events, such as Vertex rising 62% in a day.

### Old problems don't block new work

The check compares with the base branch. Problems that were already there are listed but
don't fail the check; only what the change adds does.

### Exceptions are documented

Real extreme moves happen. Accept them in `.factcheck.yml`, with a reason that shows in
every report:

```yaml
ignore:
  - rule: outlier
    symbol: GME
    from: 2021-01-13
    to: 2021-02-10
    reason: Short squeeze; prices confirmed against a second vendor
```

## Action inputs

| Input | Default | |
|---|---|---|
| `scope` | `changed` | `changed` datasets only, or `all` in the repo |
| `fail-on` | `high` | `none`, `low`, `medium` or `high`; overrides the settings file |
| `config` | `.factcheck.yml` | Settings file |
| `comment` | `true` | Post and update one sticky PR comment |
| `base`, `head` | PR base/head, or push before/after | Revisions to compare |
| `python-version` | `3.12` | Python used to run the tool |
| `github-token` | `github.token` | Token for commenting |

Outputs: `failed`, `datasets`, `high`, `medium`, `low`, `report-path`, `json-path`.

## CLI

```bash
pip install git+https://github.com/RyMB-007/market-data-fact-checker@v1
```

```bash
factcheck scan data/                    # check files as they are
factcheck git --base main               # check what this branch changed
factcheck scan prices.parquet --json report.json --fail-on medium
```

Exit codes: `0` passed, `1` bad data found, `2` the check could not run.

## Limitations

* **It can't prove data is right**, only that it isn't obviously wrong. A price that is off
  by 2% looks like a normal day.
* **Missing dividend adjustments** can only be found when the file has both an adjusted
  close and a dividend column. A split is recognised by its size, so a real 50% crash can
  be labelled as one.
* The **inferred calendar** is NYSE, weekdays, 24/5 or 24/7. For other exchanges set
  `calendar`, or local holidays show up as low-severity gaps.
* A glitch in the **latest bars** can't be seen to reverse yet, so it is reported as an
  outlier (medium below 50%) and doesn't block by default.
* Missing bars at the start or end of an intraday session aren't detected, and tick data
  gets no intraday gap check.
* Files are loaded into memory. 619,000 rows take roughly 15 seconds.

## Versioning

Releases follow [semantic versioning](https://semver.org/) and are listed in the
[changelog](https://github.com/RyMB-007/market-data-fact-checker/blob/main/CHANGELOG.md).

* `@v1` always points at the latest `v1.x.y` release. Use it to get fixes automatically.
* `@v1.0.0` (an exact tag) never changes. Use it if you want to upgrade on your own schedule.

## Development

```bash
pip install -e ".[test]"
pytest -q
python examples/make_demo.py            # rebuild the demo data and sample report
```

### Releasing (maintainers)

1. Update `version` in `pyproject.toml` and `__version__` in `factchecker/__init__.py`,
   and move the `[Unreleased]` notes in `CHANGELOG.md` under the new version.
2. Merge to `main`, then publish a GitHub Release with the tag `vX.Y.Z` targeting `main`.
3. The **Release** workflow runs the tests, moves the `vX` tag to the release, and
   publishes the package to PyPI.

## License

[MIT](https://github.com/RyMB-007/market-data-fact-checker/blob/main/LICENSE)
