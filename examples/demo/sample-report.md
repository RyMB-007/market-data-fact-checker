<!-- market-data-fact-checker -->
## ❌ Market data check failed

**1** dataset(s), **993** rows checked: 🔴 8 high · 🟠 3 medium · 🟡 1 low. Blocks at `high` or above.

| Dataset | Rows | Symbols | From | To | Bars | Calendar | 🔴 | 🟠 | 🟡 |
|---|--:|--:|---|---|---|---|--:|--:|--:|
| data/prices.csv | 993 | 4 | 2023-01-03 | 2023-12-29 | daily | NYSE (inferred) | 8 | 3 | 1 |

### data/prices.csv

| | Check | Symbol | When | What | Line |
|---|---|---|---|---|--:|
| 🔴 | Missing bars | CRUX | 2023-10-19 → 2023-10-27 | 7 missing session(s) |  |
| 🔴 | Bad tick / flash crash | BOLT | 2023-06-27 | `adj_close` 64.37 → 25.388 (-60.6%, 63σ), back to 61.59 1 bar(s) later | 372 |
| 🔴 | Unadjusted split | DYNE | 2023-09-21 | `adj_close` 37.89 → 18.955 (-50.0%, 34σ): consistent with an unadjusted 2-for-1 split | 925 |
| 🔴 | Inconsistent OHLC bar | CRUX | 2023-03-30 | high 312.85 is below the open/close (314.38) | 562 |
| 🔴 | Missing dividend adjustment | ACME | 2023-08-17 | dividend of 1.14 (1.18%) is not reflected in `adj_close`; the ex-date drop will look like a loss | 158 |
| 🔴 | History deleted | CRUX | 2023-10-19 → 2023-10-27 | 7 existing row(s) removed |  |
| 🔴 | History rewritten | BOLT | 2023-06-27 | `low`, `close`, `adj_close`: 1 existing value(s) changed; largest 62.96 → 25.184 on 2023-06-27 | 372 |
| 🔴 | History rewritten | DYNE | 2023-09-21 → 2023-12-29 | `open`, `high`, `low`, `close`, `adj_close`: 70 existing value(s) changed; largest 37.4 → 18.7 on 2023-09-21 | 925 |
| 🟠 | Formatting drift |  |  | 80 date(s) in `date` use MM/DD/YYYY or DD/MM/YYYY while the rest use YYYY-MM-DD: '12/01/2023', '12/04/2023', '12/05/2023' | 232 |
| 🟠 | Formatting drift |  |  | 80 value(s) in `volume` carry currency signs or thousands separators: '4,506,706', '511,315', '2,434,879' | 232 |
| 🟠 | History rewritten | CRUX | 2023-03-30 | `high`: 1 existing value(s) changed; largest 315.10 → 312.85 on 2023-03-30 | 562 |
| 🟡 | History rewritten | ACME | 2023-01-03 → 2023-08-16 | `adj_close`: rescaled by 1.01197 up to 2023-08-16: looks like a dividend or split adjustment | 2 |
