"""Pure performance metrics for a backtest equity curve or any dated value series.

Conventions (all Decimal, computed in a local context of 50 digits):
- Value path: `[(d0, V0)] + points`. For a backtest V0 is the initial SEK cash dated at the
  first session and `points` is the whole equity curve (the first return is against the
  initial cash). For a benchmark series V0 is the first value and `points` the rest.
- calendar_days = last date - d0. CAGR = (V_end/V0)^(365.25/calendar_days) - 1, None for
  no points or calendar_days == 0. Powers use exp/ln.
- Max drawdown is a positive fraction against the running peak (V0 included). Recovery is
  measured from the trough to the first later value >= that peak; `recovered` is False if
  none exists (the day/session counts are then None). Longest drawdown is peak to recovery,
  or to the end, in sessions (index steps in the path).
- Daily simple returns r_t = V_t/V_{t-1} - 1. Sharpe and Sortino use 252 periods a year,
  rf_daily = (1+rf)^(1/252) - 1, excess = r - rf_daily. Sharpe uses the sample stdev
  (n-1). Sortino uses downside deviation sqrt(sum(min(excess, 0)^2)/N), N = all returns.
  Both are None for fewer than 2 returns or a zero denominator.
- Calmar = CAGR / max drawdown (None if either is undefined or the drawdown is 0).
- Profit factor is day-based: sum of positive daily SEK P&L over |sum of negative daily SEK
  P&L|, so it includes costs, dividends and FX. Trades are portfolio rebalances, not round
  trips. None if there is no losing day.
- Trades are fills (buys and sells also counted separately). Traded value in SEK =
  notional * implied FX, implied FX = sek_equiv / converted_ccy (1 for SEK trades).
  Turnover = (traded value / 2) / average portfolio value / years, years =
  calendar_days / 365.25; the initial buy-in is included and inflates short runs.
- Costs in SEK: commission*fx + slippage_cost*fx + fx_fee per fill, each component summed
  and rounded to 0.01 HALF_UP; the total is the sum of the rounded components.
  Cost share = total costs / gross profit, gross profit = (V_end - V0) + total costs; None
  if gross profit <= 0.
- External cash flows (`flows`, dated at the close, after the first point) are not P&L: returns
  are (V_t - flow_t)/V_{t-1} - 1, but 0 when V_{t-1} < 100 SEK (a few SEK left after a payout
  would give noise returns; `low_capital_sessions` counts them), and total return, CAGR,
  drawdown, Sharpe and Sortino use the path they chain from V0. Start, end and average value,
  the daily P&L without the flow, trades and costs stay in SEK. Without flows the path is the
  values themselves and the 100 SEK rule does not apply. A
  benchmark series must start at its start value on the backtest's first-session date so
  that both windows match.
- Ratios are returned at full precision; money amounts are rounded to 0.01.

No database, clock or network.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext
from itertools import pairwise
from types import MappingProxyType

from tradingbot.backtest.engine import BacktestResult, EquityPoint, Fill
from tradingbot.domain.side import Side

_CTX = Context(prec=50)
_CENT = Decimal("0.01")
_ZERO = Decimal(0)
_ONE = Decimal(1)
_MIN_CAPITAL = Decimal(100)  # SEK, for a return of a series with flows
_PERIODS = Decimal(252)
_DAYS_PER_YEAR = Decimal("365.25")
# A standard deviation below this is numerical noise from Decimal division: treat as zero.
_ZERO_VOL = Decimal("1e-30")


@dataclass(frozen=True)
class Metrics:
    start_value: Decimal
    end_value: Decimal
    calendar_days: int
    sessions: int
    total_return: Decimal
    cagr: Decimal | None
    max_drawdown: Decimal
    drawdown_peak_date: date | None
    drawdown_trough_date: date | None
    recovered: bool
    recovery_calendar_days: int | None
    recovery_sessions: int | None
    longest_drawdown_sessions: int
    sharpe: Decimal | None
    sortino: Decimal | None
    calmar: Decimal | None
    profit_factor: Decimal | None
    n_trades: int
    n_buys: int
    n_sells: int
    turnover: Decimal | None
    total_traded_sek: Decimal
    commission_sek: Decimal
    slippage_sek: Decimal
    fx_fee_sek: Decimal
    total_costs_sek: Decimal
    cost_share: Decimal | None


def compute_metrics(
    result: BacktestResult,
    initial_cash_sek: Decimal,
    *,
    risk_free_annual: Decimal = _ZERO,
) -> Metrics:
    """Metrics of a backtest: equity curve against the initial cash, plus fill statistics."""
    return curve_metrics(
        result.equity_curve, result.fills, initial_cash_sek, risk_free_annual=risk_free_annual
    )


def curve_metrics(
    curve: Sequence[EquityPoint],
    fills: Sequence[Fill],
    initial_cash_sek: Decimal,
    *,
    risk_free_annual: Decimal = _ZERO,
    flows: Mapping[date, Decimal] = MappingProxyType({}),
) -> Metrics:
    """`compute_metrics` for an equity curve that is not a `BacktestResult` (e.g. one trader's)."""
    if not curve:
        raise ValueError("equity curve is empty")
    points = [(p.session, p.total_value_sek) for p in curve]
    return _compute(curve[0].session, initial_cash_sek, points, fills, risk_free_annual, flows)


def flow_adjusted(
    path: Sequence[tuple[date, Decimal]], flows: Mapping[date, Decimal]
) -> list[tuple[date, Decimal]]:
    """The path with r_t = (V_t - flow_t) / V_{t-1} - 1 (0 below 100 SEK), from the first value."""
    if not flows:
        return list(path)
    out = [path[0]]
    with localcontext(_CTX):
        for (_, before), (d, value) in pairwise(path):
            growth = (value - flows.get(d, _ZERO)) / before if before >= _MIN_CAPITAL else _ONE
            out.append((d, out[-1][1] * growth))
    return out


def low_capital_sessions(
    path: Sequence[tuple[date, Decimal]], flows: Mapping[date, Decimal]
) -> int:
    """Sessions whose return `flow_adjusted` sets to 0 although there was some capital."""
    return sum(0 < v < _MIN_CAPITAL for _, v in path[:-1]) if flows else 0


def value_series_metrics(
    series: Sequence[tuple[date, Decimal]],
    *,
    risk_free_annual: Decimal = _ZERO,
    fills: Sequence[Fill] = (),
) -> Metrics:
    """Same metrics for a value series (e.g. a benchmark); the first value is the start."""
    if not series:
        raise ValueError("value series is empty")
    first_day, first_value = series[0]
    rest = list(series[1:])
    if rest and rest[0][0] <= first_day:
        raise ValueError(f"dates must be strictly ascending: {rest[0][0]} after {first_day}")
    return _compute(first_day, first_value, rest, fills, risk_free_annual)


def _compute(
    start_date: date,
    start_value: Decimal,
    points: list[tuple[date, Decimal]],
    fills: Sequence[Fill],
    rf_annual: Decimal,
    flows: Mapping[date, Decimal] = MappingProxyType({}),
) -> Metrics:
    path = [(start_date, start_value), *points]
    adjusted = flow_adjusted(path, flows)
    if start_value <= 0 or any(v <= 0 for _, v in adjusted):
        raise ValueError(f"values must be positive (start {start_value}, points {points})")
    if rf_annual <= -1:
        raise ValueError(f"risk-free rate must be > -1, got {rf_annual}")
    days = [d for d, _ in points]
    if any(a >= b for a, b in pairwise(days)) or (days and days[0] < start_date):
        raise ValueError(f"dates must be strictly ascending: {days} (start {start_date})")

    values = [v for _, v in path]
    index = [v for _, v in adjusted]
    end_value = values[-1]
    calendar_days = (path[-1][0] - start_date).days
    with localcontext(_CTX):
        total_return = index[-1] / start_value - _ONE
        cagr = _cagr(start_value, index[-1], calendar_days) if points else None
        returns = [b / a - _ONE for a, b in pairwise(index)]
        pnl = [b - a - flows.get(d, _ZERO) for (_, a), (d, b) in pairwise(path)]
        dd = _drawdowns(adjusted)
        sharpe, sortino = _risk_ratios(returns, rf_annual)
        calmar = cagr / dd.max_drawdown if cagr is not None and dd.max_drawdown > 0 else None
        gains = sum((x for x in pnl if x > 0), _ZERO)
        losses = -sum((x for x in pnl if x < 0), _ZERO)
        profit_factor = gains / losses if losses > 0 else None
        avg_value = sum(values[1:], _ZERO) / len(points) if points else start_value
        traded = sum((_traded_sek(f) for f in fills), _ZERO)
        turnover = (
            traded / 2 / avg_value / (Decimal(calendar_days) / _DAYS_PER_YEAR)
            if calendar_days > 0
            else None
        )
        commission = _cent(sum((f.costs.commission * _fx(f) for f in fills), _ZERO))
        slippage = _cent(sum((f.costs.slippage_cost * _fx(f) for f in fills), _ZERO))
        fx_fee = _cent(sum((f.costs.fx_fee for f in fills), _ZERO))
        total_costs = commission + slippage + fx_fee
        gross = sum(pnl, _ZERO) + total_costs
        cost_share = total_costs / gross if gross > 0 else None
        return Metrics(
            start_value=start_value,
            end_value=end_value,
            calendar_days=calendar_days,
            sessions=len(points),
            total_return=total_return,
            cagr=cagr,
            max_drawdown=dd.max_drawdown,
            drawdown_peak_date=dd.peak_date,
            drawdown_trough_date=dd.trough_date,
            recovered=dd.recovered,
            recovery_calendar_days=dd.recovery_days,
            recovery_sessions=dd.recovery_sessions,
            longest_drawdown_sessions=dd.longest,
            sharpe=sharpe,
            sortino=sortino,
            calmar=calmar,
            profit_factor=profit_factor,
            n_trades=len(fills),
            n_buys=sum(1 for f in fills if f.side is Side.BUY),
            n_sells=sum(1 for f in fills if f.side is Side.SELL),
            turnover=turnover,
            total_traded_sek=_cent(traded),
            commission_sek=commission,
            slippage_sek=slippage,
            fx_fee_sek=fx_fee,
            total_costs_sek=total_costs,
            cost_share=cost_share,
        )


def _cent(x: Decimal) -> Decimal:
    return x.quantize(_CENT, rounding=ROUND_HALF_UP)


def annualised(total_return: Decimal, calendar_days: int) -> Decimal | None:
    with localcontext(_CTX):
        return _cagr(_ONE, _ONE + total_return, calendar_days)


def _cagr(start: Decimal, end: Decimal, calendar_days: int) -> Decimal | None:
    if calendar_days == 0:
        return None
    exponent = _DAYS_PER_YEAR / Decimal(calendar_days)
    return ((end / start).ln() * exponent).exp() - _ONE


def _fx(f: Fill) -> Decimal:
    c = f.costs
    where = f"{f.symbol} {f.session}"
    if c.commission_currency != c.currency:
        raise ValueError(
            f"{where}: commission currency {c.commission_currency} != trade currency {c.currency}"
        )
    if c.currency == "SEK":
        return _ONE
    if c.converted_ccy == 0:
        raise ValueError(f"{where}: converted_ccy is 0, cannot imply FX")
    return c.sek_equiv / c.converted_ccy


def _traded_sek(f: Fill) -> Decimal:
    return f.costs.notional * _fx(f)


def _risk_ratios(
    returns: list[Decimal], rf_annual: Decimal
) -> tuple[Decimal | None, Decimal | None]:
    n = len(returns)
    if n < 2:
        return None, None
    rf_daily = ((_ONE + rf_annual).ln() / _PERIODS).exp() - _ONE
    excess = [r - rf_daily for r in returns]
    mean = sum(excess, _ZERO) / n
    annual = _PERIODS.sqrt()
    var = sum(((x - mean) ** 2 for x in excess), _ZERO) / (n - 1)
    stdev = var.sqrt()
    sharpe = mean / stdev * annual if stdev > _ZERO_VOL else None
    down = (sum((min(x, _ZERO) ** 2 for x in excess), _ZERO) / n).sqrt()
    sortino = mean / down * annual if down > _ZERO_VOL else None
    return sharpe, sortino


@dataclass(frozen=True)
class _Drawdown:
    max_drawdown: Decimal
    peak_date: date | None
    trough_date: date | None
    recovered: bool
    recovery_days: int | None
    recovery_sessions: int | None
    longest: int


def _drawdowns(path: list[tuple[date, Decimal]]) -> _Drawdown:
    peak, peak_idx = path[0][1], 0
    worst = _ZERO
    worst_peak_idx = worst_trough_idx = 0
    longest = 0
    underwater = False  # peak_idx is the start of the current underwater episode
    for i, (_, v) in enumerate(path[1:], start=1):
        if v >= peak:
            if underwater:
                longest = max(longest, i - peak_idx)
            underwater = False
            peak, peak_idx = v, i
            continue
        underwater = True
        dd = (peak - v) / peak
        if dd > worst:
            worst, worst_peak_idx, worst_trough_idx = dd, peak_idx, i
    if underwater:
        longest = max(longest, len(path) - 1 - peak_idx)
    if worst == 0:
        return _Drawdown(_ZERO, None, None, True, 0, 0, longest)
    level = path[worst_peak_idx][1]
    rec_idx = next((j for j in range(worst_trough_idx + 1, len(path)) if path[j][1] >= level), None)
    return _Drawdown(
        worst,
        path[worst_peak_idx][0],
        path[worst_trough_idx][0],
        rec_idx is not None,
        None if rec_idx is None else (path[rec_idx][0] - path[worst_trough_idx][0]).days,
        None if rec_idx is None else rec_idx - worst_trough_idx,
        longest,
    )
