# Test fixtures

The `yahoo_*.json` files are hand-built in the response shape of Yahoo's chart
endpoint (`chart.result[0].{meta,timestamp,events,indicators}`).

- `yahoo_aapl_split.json`: AAPL 4:1 split on 2020-08-31; close and volume values
  follow real data, other fields (open/high/low, adjclose factor) are synthetic.
- `yahoo_dividend.json`, `yahoo_nulls.json`, `yahoo_tokyo.json`,
  `yahoo_error.json`: fully synthetic.

The `riksbank_*.json` files are synthetic, in the response shape of the Riksbank
SWEA Observations endpoint (`[{"date", "value"}]`). The values are invented and
are not real fixings. `riksbank_eur_midsummer.json` omits the weekend and
Midsummer Eve (2024-06-21, a Friday) as the real series would.
