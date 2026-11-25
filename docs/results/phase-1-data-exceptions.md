# Phase 1: data-quality exceptions

Source: daily bars from Yahoo, FX from the Riksbank, universe in `config/universe.yaml` (T1.6).
Report generated on 2026-11-22. It has 46 findings: 43 gaps, 2 unmatched raw jumps and 1 adjusted-price jump.
Each class of finding is explained below and is accepted for the reason given.
Running the sync a second time writes and deletes nothing.

## Handled at ingest (no longer in the report)

- **Filler bars on non-trading days.** Yahoo returns zero-volume bars on exchange holidays. Most fall on Swedish holidays in 2005-06, 2013 and 2017-18, plus a few Xetra holidays: 2015-12-25, Whit Monday 2017-06-05, 2017-10-03, Reformation Day 2017-10-31 and Whit Monday 2018-05-21.
  The sync drops any bar on a non-trading day that has zero volume, and it reports how many it dropped.
  If such a bar has volume, the sync keeps it and the report flags it as `calendar_disagreement`. None occur in the current data.
- **Cut history (`history_start`).** The sync does not store bars before an instrument's `history_start`, and it deletes any stored ones.
  - XMEU starts on 2009-01-02. Yahoo's 2008 bars have zero volume and sit at a different price level, which produces a false -26% move on 2009-01-02.
  - VOLV-B starts on 2008-01-02. In 2007 Volvo split its shares 6:1, and one of the six shares was a redemption share redeemed for SEK 25. Yahoo's adjusted close does not include redemption cash. The rule is the same for every stock: history starts after the last redemption-share split. Its adjusted close moved -1.0% that day, but the cut applies under the same rule.
- **Unusable vendor rows.** The Yahoo adapter skips rows that are empty or impossible (zero open, low above high). They show up as gaps, listed below.

## Remaining findings

### Gaps: missing at Yahoo (43)

On each of these dates the exchange was open, but Yahoo has no usable bar.
Requirement for the Phase 2 backtest engine: on a trading day with no bar, it must carry the instrument's last value forward and must not trade that instrument that day.

- **XSTO, all SEK instruments (INVE-B, VOLV-B, HM-B, SEB-A, XACT-SVERIGE), 2013-05-10, 2019-06-10, 2019-06-17 and 2019-08-05.** Nasdaq Stockholm was open; Yahoo has no bar.
- **XACT-SVERIGE in 2009:** 2009-01-05, 03-06, 03-19, 03-26, 04-09, 04-30 and 05-20 have a zero open; 2018-05-09 has low above high. These rows were skipped.
- **2025-10-24 (EUNL, IS3N, XACT-SVERIGE) and 2026-03-06 (EUNL, IS3N, XMEU).** Yahoo returns empty rows on these dates. A refetch on 2026-11-22 returned the same empty rows.
- **Xetra 2011-10-03, 2012-10-03 and 2013-10-03 (EUNL, XGLE, XMEU).** The calendar treats German Unity Day as a trading day in those years, and Yahoo has no bar. This may be an `exchange_calendars` error. Either way, nothing traded on those days.

### Unmatched raw jumps (2): genuine splits

- INVE-B on 2021-05-19 was a 4:1 split. The raw close falls by about 75% and the adjusted close is continuous, which is correct. Keep.
- HM-B on 2010-06-01 was a 2:1 split. The raw close falls by 50.1% and the adjusted close moves -0.2% (SEB-A -0.9%, VOLV-B +1.1% that day), which is correct. Keep.

### Adjusted-price jump (1): genuine, keep

- SEB-A rose 26.1% on 2009-03-10. This was the bank-stock rally after the 2008-09 crisis, so it is a real move and is kept.

## Corporate-action check

For each stock, the adjusted-close move on each ex-date was compared with the move the holder actually had: the raw move plus the cash or shares received.
The events come from the Swedish Tax Agency's share history (Skatteverket aktiehistorik).

- **VOLV-B (from 2008):** no redemption programme or spin-off since 2007. Its extraordinary dividends are in adj_close correctly; for example, on 2021-06-30 adj_close is 4.4% above raw, against SEK 9.50 on SEK 215.
- **HM-B:** the only event since 2005 is the plain 2:1 split in 2010. On all 29 dividend ex-dates, adj_close/raw matches 1 / (1 - dividend / previous close), within 0.2 percentage points.

### Why Atlas Copco (ATCO-A) was excluded

Yahoo's adj_close leaves out Atlas Copco's redemption-share cash, and the owner replaced the stock with HM-B.
The missed redemptions are listed below. Yahoo's raw closes before 2018-06-13 are scaled down by about 0.775 for the Epiroc spin-off.

| Date | Event | Raw move | adj_close move | Expected adj move | OMXS30 | Verdict |
|---|---|---|---|---|---|---|
| 2011-05-11 | 2:1 split with redemption, SEK 5 per share | -2.0% | -2.0% | about +0.9% | +0.5% | wrong: about 2.9% too low |
| 2015-05-15 | 2:1 split with redemption, SEK 6 per share | -3.4% | -3.4% | about -1.0% | -0.3% | wrong: about 2.4% too low |
| 2018-05-09 | 2:1 split with redemption, SEK 8 per share | -0.5% | +2.6% | about +2.5% | +0.5% | correct: Yahoo books it as a dividend |
| 2018-06-13 | Epiroc spin-off, 1 Epiroc share per share | -1.1% (pre-scaled) | -1.1% | about 0% | -0.1% | continuous within about 1% |
| 2022-05-13 | 5:1 split (4 shares plus 1 redemption share), SEK 8 | -75.0% | +0.1% | +2.0% | +1.9% | wrong: about 1.8% too low |

Total understatement is about 7%. Earlier redemptions in 2005 and 2007 added about -4% and -13%.

## Usage notes

- **Benchmark.** EUNL is the benchmark. Its first bar is 2009-09-25, so any backtest measured against it starts on or after that date.
- **Distributing fund.** XACT-SVERIGE pays an annual dividend. A backtest uses either `adj_close` (dividends reinvested) or raw close plus cash dividends, never both.
- **XACT-SVERIGE before 2013-06-12.** The stored series has no dividends before 2013-06-12 (the adjustment factor is constant). The 2010, 2011 and 2012 dividends are restored from the issuer's releases in `config/supplemental_dividends.yaml`, applied in `load_inputs`; 2009 and earlier are not restored; they lie outside all lookbacks of the gate window (from 2011-01-03); runs starting earlier stay understated. Without the restoration, returns would be understated by the missing dividend yield. See the decision recorded in `PROGRESS.md`.
- **Survivorship and selection bias.** The four stocks (Investor, Volvo, H&M, SEB) were chosen in 2026 because they are large and successful today. Stock-only backtests are therefore biased upwards and are not evidence for gate decisions. Gate decisions rest on the ETFs.
- **Free data.** Yahoo data is not authoritative. Before real money is used, the history should be cross-checked against a second source, for example IBKR historical data.
