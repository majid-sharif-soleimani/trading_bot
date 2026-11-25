"""Exploratory strategy study (docs/research/strategy-study-protocol.md). Not production code.

Downloads free data into reports/research/data (git-ignored), applies the pre-registered rules
and prints Markdown tables. Run: python research/strategy_study.py
"""

import io
import json
import math
import urllib.parse
import urllib.request
import zipfile
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from tradingbot.data.riksbank import RiksbankFxSource

DATA = Path(__file__).resolve().parent.parent / "reports" / "research" / "data"
END = pd.Timestamp("2026-10-31")
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
FRENCH = "https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/ftp/"
COST = 0.0025
CRISES = {
    "2000-09..2002-09": ("2000-09", "2002-09"),
    "2007-11..2009-02": ("2007-11", "2009-02"),
    "2020-02..2020-03": ("2020-02", "2020-03"),
    "2022": ("2022-01", "2022-12"),
}


def fetch(url: str, name: str) -> bytes:
    path = DATA / name
    if not path.exists():
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        path.write_bytes(urllib.request.urlopen(request, timeout=60).read())
    return path.read_bytes()


def daily(ticker: str) -> pd.Series:
    """Daily adjusted closes up to END, exchange-local dates."""
    quoted = urllib.parse.quote(ticker)
    url = f"{YAHOO}{quoted}?period1=0&period2=1795132800&interval=1d&events=div%2Csplits"
    raw = json.loads(fetch(url, f"yahoo_{quoted}.json"))["chart"]["result"][0]
    stamps = (
        pd.to_datetime(np.array(raw["timestamp"]), unit="s", utc=True)
        .tz_convert(raw["meta"]["exchangeTimezoneName"])
        .tz_localize(None)
        .normalize()
    )
    adj = raw["indicators"]["adjclose"][0]["adjclose"]
    s = pd.Series(adj, index=stamps, dtype=float).dropna()
    return s[~s.index.duplicated(keep="last")].loc[:END]


def month_end(s: pd.Series) -> pd.Series:
    return s.resample("ME").last()


def monthly(ticker: str) -> pd.Series:
    """Monthly returns; the first partial month is dropped by pct_change."""
    return month_end(daily(ticker)).pct_change(fill_method=None).dropna()


def eur_sek() -> pd.Series:
    path = DATA / "eursek.csv"
    if not path.exists():
        rates = RiksbankFxSource().daily_rates("EUR", "SEK", date(2009, 1, 1), END.date())
        pd.Series({r.day: float(r.rate) for r in rates}).to_csv(path, header=False)
    s = pd.read_csv(path, header=None, index_col=0, parse_dates=True).iloc[:, 0]
    return month_end(s)


def clean_start(prices: pd.Series) -> pd.Timestamp:
    """First day of the month after the last daily move above 15% in the first year (protocol)."""
    moves = prices.pct_change(fill_method=None).loc[: prices.index[0] + pd.DateOffset(years=1)]
    last = moves[moves.abs() > 0.15].index.max()
    return pd.Timestamp.min if pd.isna(last) else last + pd.offsets.MonthBegin(1)


def monthly_sek(ticker: str) -> pd.Series:
    prices = daily(ticker)
    returns = (month_end(prices) * eur_sek()).pct_change(fill_method=None).dropna()
    return returns.loc[clean_start(prices) :]


def french(name: str, columns: dict[str, str], section: str | None = None) -> pd.DataFrame:
    """Monthly percentages of the first (or named) value-weighted table as fractions."""
    blob = zipfile.ZipFile(io.BytesIO(fetch(f"{FRENCH}{name}_CSV.zip", f"{name}.zip")))
    lines = blob.read(blob.namelist()[0]).decode("latin-1").splitlines()
    start = 0
    if section:
        start = next(i for i, x in enumerate(lines) if section in x) + 1
    header = next(i for i in range(start, len(lines)) if lines[i].startswith(","))
    names = [x.strip() for x in lines[header].split(",")][1:]
    rows = {}
    for x in lines[header + 1 :]:
        parts = [p.strip() for p in x.split(",")]
        if len(parts[0]) != 6 or not parts[0].isdigit():
            break
        rows[pd.Period(parts[0], "M").to_timestamp("M").normalize()] = [float(p) for p in parts[1:]]
    table = pd.DataFrame.from_dict(rows, orient="index", columns=names)
    table = table.where(table > -99)[list(columns)].rename(columns=columns) / 100
    return table.loc[:END].dropna()


def drift(weights: pd.Series, returns: pd.Series) -> pd.Series:
    grown = weights * (1 + returns)
    return grown / grown.sum()


def run(targets: pd.DataFrame, returns: pd.DataFrame) -> pd.Series:
    """Portfolio returns; `targets` row t is decided at the end of t-1 and NaN means hold."""
    held = pd.Series(0.0, index=returns.columns)
    out = {}
    for t in targets.index:
        want = targets.loc[t]
        cost = 0.0
        if not want.isna().any():
            cost = COST * float((want - held).abs().sum())
            held = want
        r = returns.loc[t]
        out[t] = (1 - cost) * (1 + float((held * r).sum())) - 1
        held = drift(held, r)
    return pd.Series(out)


def january(weights: dict[str, float], returns: pd.DataFrame) -> pd.DataFrame:
    t = pd.DataFrame(np.nan, index=returns.index, columns=returns.columns)
    for i, day in enumerate(returns.index):
        if i == 0 or day.month == 1:
            t.loc[day] = pd.Series(weights)
    return t


def stats(r: pd.Series, cash: pd.Series) -> dict[str, float]:
    wealth = (1 + r).cumprod()
    peak = wealth.cummax().clip(lower=1.0)
    excess = r - cash.reindex(r.index)
    return {
        "cagr": float(wealth.iloc[-1]) ** (12 / len(r)) - 1,
        "vol": float(r.std(ddof=1)) * math.sqrt(12),
        "sharpe": float(excess.mean() / excess.std(ddof=1)) * math.sqrt(12),
        "dd": float((1 - wealth / peak).max()),
    }


def newey_west_t(x: pd.Series, lags: int = 6) -> float:
    v = x.to_numpy()
    d = v - v.mean()
    n = len(d)
    s = float(d @ d) / n
    for k in range(1, lags + 1):
        s += 2 * (1 - k / (lags + 1)) * float(d[k:] @ d[:-k]) / n
    return float(v.mean() / math.sqrt(s / n))


def one_sided_p(t: float) -> float:
    return 0.5 * math.erfc(t / math.sqrt(2))


def holm(p: dict[str, float]) -> dict[str, float]:
    out: dict[str, float] = {}
    worst = 0.0
    for i, (k, v) in enumerate(sorted(p.items(), key=lambda kv: kv[1])):
        worst = max(worst, min(1.0, (len(p) - i) * v))
        out[k] = worst
    return out


def verdict(s: dict[str, float], b: dict[str, float], p_holm: float) -> str:
    if s["cagr"] > b["cagr"] and s["sharpe"] > b["sharpe"]:
        return "BEATS, significant" if p_holm < 0.05 else "BEATS, not significant"
    if s["cagr"] < b["cagr"] and (s["sharpe"] > b["sharpe"] or s["dd"] <= 0.6 * b["dd"]):
        return "SAFER"
    return "FAILS"


def build() -> dict[str, tuple[str, pd.Series, pd.Series, pd.Series, str]]:
    """id -> (name, returns, benchmark returns, cash, primary start month)."""
    irx = month_end(daily("^IRX")) / 100 / 12
    cash = irx.shift(1).dropna()
    us = pd.concat(
        {
            k: monthly(k)
            for k in ("VFINX", "VGTSX", "VGSIX", "VFITX", "PCRIX", "VBMFX", "VUSTX", "GC=F")
        },
        axis=1,
    )
    us["cash"] = cash
    stocks = us[["VFINX", "VGTSX"]].dropna()
    world = 0.6 * stocks["VFINX"] + 0.4 * stocks["VGTSX"]
    methods: dict[str, tuple[str, pd.Series, pd.Series, pd.Series, str]] = {}

    etf = {k: monthly_sek(f"{k}.DE") for k in ("EUNL", "IS3R", "IS3Q", "IQQ0", "IS3S")}
    pair = pd.concat({k: etf[k] for k in ("EUNL", "IS3R")}, axis=1).dropna()
    core = run(january({"EUNL": 0.7, "IS3R": 0.3}, pair), pair)
    methods["E1"] = ("Core + momentum 70/30", core, etf["EUNL"], cash, "2014-11")
    for i, (k, name, start) in enumerate(
        (
            ("IS3R", "Momentum ETF", "2014-11"),
            ("IS3Q", "Quality ETF", "2014-11"),
            ("IQQ0", "Minimum volatility ETF", "2013-01"),
            ("IS3S", "Value ETF", "2014-11"),
        )
    ):
        methods[f"E{i + 2}"] = (name, etf[k], etf["EUNL"], cash, start)

    five = us[["VFINX", "VGTSX", "VGSIX", "VFITX", "PCRIX", "cash"]].dropna()
    index = (1 + five.drop(columns="cash")).cumprod()
    above = (index > index.rolling(10).mean()).where(index.rolling(10).mean().notna())
    signal = above.shift(1).dropna().astype(float)
    gtaa = 0.2 * signal
    gtaa["cash"] = 1 - gtaa.sum(axis=1)
    methods["T6a"] = ("Faber GTAA (5 assets)", run(gtaa, five), world, cash, "2007-03")

    two = pd.DataFrame({"world": world, "cash": cash}).dropna()
    windex = (1 + two["world"]).cumprod()
    sma = windex.rolling(10).mean()
    on = (windex > sma).where(sma.notna()).shift(1).dropna().astype(float)
    timing = pd.DataFrame({"world": on, "cash": 1 - on})
    methods["T6b"] = ("Faber on world stocks", run(timing, two), world, cash, "2007-03")

    gem = us[["VFINX", "VGTSX", "VBMFX", "cash"]].dropna()
    year = (1 + gem).rolling(12).apply(np.prod, raw=True) - 1
    t7 = pd.DataFrame(0.0, index=gem.index, columns=gem.columns)
    for day in gem.index:
        y = year.loc[day]
        if y.isna().any():
            t7.loc[day] = np.nan
        elif y["VFINX"] > y["cash"]:
            t7.loc[day, "VFINX" if y["VFINX"] > y["VGTSX"] else "VGTSX"] = 1.0
        else:
            t7.loc[day, "VBMFX"] = 1.0
    t7 = t7.shift(1).dropna()
    methods["T7"] = ("Dual momentum (GEM)", run(t7, gem), world, cash, "2014-12")

    perm = us[["VFINX", "VUSTX", "GC=F", "cash"]].dropna()
    w9 = dict.fromkeys(perm.columns, 0.25)
    methods["T9"] = ("Permanent portfolio", run(january(w9, perm), perm), world, cash, "2000-10")
    allw = us[["VFINX", "VUSTX", "VFITX", "GC=F", "PCRIX"]].dropna()
    w10 = dict(zip(allw.columns, (0.3, 0.4, 0.15, 0.075, 0.075), strict=True))
    methods["T10"] = ("All Weather", run(january(w10, allw), allw), world, cash, "2014-12")

    ret = daily("VFINX").pct_change(fill_method=None).dropna()
    variance = ret.pow(2).resample("ME").sum().iloc[1:]  # full months only
    weight = (variance.expanding(60).mean() / variance).clip(upper=1.0).shift(1).dropna()
    vol_two = us[["VFINX", "cash"]].dropna()
    weight = weight.reindex(vol_two.index).dropna()
    vm = pd.DataFrame({"VFINX": weight, "cash": 1 - weight})
    methods["T12"] = (
        "Volatility-managed stocks",
        run(vm, vol_two),
        us["VFINX"].dropna(),
        cash,
        "2017-07",
    )

    methods["L8"] = ("Trend futures, live AQMIX", monthly("AQMIX"), world, cash, "2010-02")
    methods["L8b"] = ("Trend futures, live RYMFX", monthly("RYMFX"), world, cash, "2007-04")

    ff = french("F-F_Research_Data_Factors", {"Mkt-RF": "mkt", "RF": "rf"})
    market = ff["mkt"] + ff["rf"]
    f_cash = ff["rf"]

    def net(r: pd.Series, drag: float) -> pd.Series:
        return r - drag / 12

    vw = "Value Weight"
    mom = french("10_Portfolios_Prior_12_2", {"Hi PRIOR": "x"}, vw)["x"]
    op = french("Portfolios_Formed_on_OP", {"Hi 20": "x"}, vw)["x"]
    var = french("Portfolios_Formed_on_VAR", {"Lo 20": "x"}, vw)["x"]
    bm = french("Portfolios_Formed_on_BE-ME", {"Hi 20": "x"}, vw)["x"]
    corner = french("25_Portfolios_BEME_OP_5x5", {"HiBM HiOP": "x"}, vw)["x"]
    methods["F2"] = ("Momentum top decile", net(mom, 0.010), market, f_cash, "1993-04")
    methods["F3"] = ("Quality top quintile", net(op, 0.0035), market, f_cash, "2013-05")
    methods["F4"] = ("Low volatility quintile", net(var, 0.0035), market, f_cash, "2006-03")
    methods["F5"] = ("Value top quintile", net(bm, 0.0035), market, f_cash, "1992-07")
    methods["F11"] = ("Formula approximation", net(corner, 0.0035), market, f_cash, "2006-01")
    return methods


def align(*series: pd.Series) -> list[pd.Series]:
    frame = pd.concat(series, axis=1, sort=True).dropna()
    return [frame.iloc[:, i] for i in range(frame.shape[1])]


def pct(x: float) -> str:
    return f"{x * 100:.2f}%"


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    methods = build()
    rows, pvals = {}, {}
    for key, (name, r, b, cash, start) in methods.items():
        rr, bb, cc = align(r.loc[start:END], b, cash)
        t = newey_west_t(rr - bb)
        rows[key] = (name, rr, stats(rr, cc), stats(bb, cc), t, float((rr - bb).mean() * 12))
        if key != "L8b":
            pvals[key] = one_sided_p(t)
    adjusted = holm(pvals)
    adjusted["L8b"] = float("nan")
    print("## Primary windows\n")
    print(
        "| Id | Method | Window | CAGR | Bench | Sharpe | Bench | Max DD | Bench "
        "| Active/yr | t | Holm p | Verdict |\n|" + "---|" * 13
    )
    for key, (name, rr, s, b, t, active) in rows.items():
        v = verdict(s, b, adjusted[key] if key != "L8b" else 1.0)
        window = f"{rr.index[0]:%Y-%m}..{rr.index[-1]:%Y-%m}"
        p = "n/a" if math.isnan(adjusted[key]) else f"{adjusted[key]:.2f}"
        print(
            f"| {key} | {name} | {window} | {pct(s['cagr'])} | {pct(b['cagr'])} "
            f"| {s['sharpe']:.2f} | {b['sharpe']:.2f} | {pct(s['dd'])} | {pct(b['dd'])} "
            f"| {pct(active)} | {t:.2f} | {p} | {v} |"
        )
    print("\n## Earlier window (before publication or launch)\n")
    print("| Id | Window | CAGR | Bench | Sharpe | Bench | Max DD | Bench |\n|" + "---|" * 8)
    for key, (_, r, b, cash, start) in methods.items():
        cut = pd.Timestamp(start) - pd.offsets.Day(1)
        rr, bb, cc = align(r.loc[:cut], b, cash)
        if len(rr) < 24:
            continue
        s, q = stats(rr, cc), stats(bb, cc)
        print(
            f"| {key} | {rr.index[0]:%Y-%m}..{rr.index[-1]:%Y-%m} | {pct(s['cagr'])} "
            f"| {pct(q['cagr'])} | {s['sharpe']:.2f} | {q['sharpe']:.2f} "
            f"| {pct(s['dd'])} | {pct(q['dd'])} |"
        )
    print("\n## Crises (method / benchmark total return)\n")
    print("| Id | " + " | ".join(CRISES) + " |\n|" + "---|" * (len(CRISES) + 1))
    for key, (_, r, b, _, _) in methods.items():
        cells = []
        for first, last in CRISES.values():
            rr, bb = align(r.loc[first:last], b)
            months = len(pd.period_range(first, last, freq="M"))
            if len(rr) < months:
                cells.append("n/a")
            else:
                cells.append(f"{pct((1 + rr).prod() - 1)} / {pct((1 + bb).prod() - 1)}")
        print(f"| {key} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
