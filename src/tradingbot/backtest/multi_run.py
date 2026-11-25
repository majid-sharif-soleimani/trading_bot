"""Run a multi-trader backtest twice (enforced, monitor) plus the benchmark. Pure.

Every run is recorded, reconciled and P&L-checked in memory. See docs/design/multi-trader.md.
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from tradingbot.backtest.costs import CostConfig
from tradingbot.backtest.inputs import BacktestInputs
from tradingbot.backtest.multi_engine import run_multi_backtest
from tradingbot.backtest.multi_ledger import check_broker_id_length, reconcile_run, record_run
from tradingbot.backtest.multi_pnl import MarketData, decompose_run
from tradingbot.backtest.multi_report import MultiReport, report_run
from tradingbot.backtest.multi_traders import engine_trader
from tradingbot.backtest.multi_types import EngineTrader, MultiResult, check_shares
from tradingbot.backtest.run import SeriesRun, check_window, run_benchmark
from tradingbot.risk import RiskConfig
from tradingbot.traders.config import TraderConfig, budget_share_on


class MultiConfigError(ValueError):
    """Bad input found before any simulation (run id, shares, traders, instruments)."""


class RunIdTooLongError(MultiConfigError):
    """The run id (or a trader id or symbol) makes broker ids too long."""


def default_run_id(
    *,
    start: date,
    end: date,
    cash: Decimal,
    traders: Sequence[TraderConfig],
    risk: RiskConfig,
    costs: CostConfig,
    benchmark_symbol: str,
    data_snapshot: str,
) -> str:
    """Short deterministic id (`mb` + 8 hex digits) of the experiment's inputs.

    Covers the window (`end` as simulated), cash in cents, the enabled traders in file order, the
    risk and cost config values, the benchmark and the data snapshot. It does not cover the code
    version, file names, comments or disabled traders: after a code change, pass `--run-id`.
    """
    payload = {
        "v": 1,
        "start": start.isoformat(),
        "end": end.isoformat(),
        "cash": format(cash, ".2f"),
        "traders": [t.model_dump(mode="json") for t in traders if t.enabled],
        "risk": risk.model_dump(mode="json"),
        "costs": costs.model_dump(mode="json"),
        "benchmark": benchmark_symbol,
        "data": data_snapshot,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()
    return f"mb{digest[:8]}"


@dataclass(frozen=True)
class RunOutput:
    result: MultiResult
    report: MultiReport
    risk: RiskConfig


@dataclass(frozen=True)
class MultiBacktest:
    start: date
    end: date
    cash: Decimal
    data_snapshot: str
    traders: tuple[tuple[TraderConfig, Decimal], ...]  # enabled traders with their start share
    enforced: RunOutput  # the headline, the only run for the gate
    monitor: RunOutput  # diagnostic: both drawdown limits 1
    benchmark: SeriesRun
    market: MarketData
    instrument_ids: Mapping[str, int]


def trip_texts(result: MultiResult) -> tuple[str, ...]:
    """Every rule 3 and 4 trip with its trader and first session."""
    system = result.trips.system
    return (
        *((f"rule 4 system {system}",) if system else ()),
        *(f"rule 3 {t} {day}" for t, day in sorted(result.trips.traders.items())),
    )


def monitor_config(risk: RiskConfig) -> RiskConfig:
    """The same limits except that neither drawdown rule can trip."""
    return risk.model_copy(
        update={"trader_max_drawdown": Decimal(1), "system_max_drawdown": Decimal(1)}
    )


def traded_symbols(configs: Sequence[TraderConfig]) -> list[str]:
    return sorted({s for c in configs if c.enabled for s in c.universe})


def market_data(inputs: BacktestInputs, symbols: Sequence[str]) -> MarketData:
    return MarketData(
        {s: inputs.bars[s] for s in symbols},
        inputs.fx_rates,
        {s: inputs.corporate_actions[s] for s in symbols},
    )


def run_checked(
    inputs: BacktestInputs,
    traders: Sequence[EngineTrader],
    risk: RiskConfig,
    *,
    benchmark_symbol: str,
    run_id: str,
    start: date,
    end: date,
    cash: Decimal,
    cost_config: CostConfig,
    instrument_ids: Mapping[str, int] | None = None,
) -> RunOutput:
    """One run, recorded, reconciled and P&L-checked in memory; raises if any check fails.

    Raises before simulating if the benchmark cannot start on the window's first session.

    `instrument_ids` default to synthetic ids, which is fine when nothing is stored.
    """
    check_window(inputs, benchmark_symbol, start, end)
    symbols = sorted({s for t in traders for s in t.symbols})
    if unknown := sorted(set(symbols) - {i.symbol for i in inputs.instruments}):
        raise ValueError(f"unknown symbols: {', '.join(unknown)}")
    ids = instrument_ids or {s: n for n, s in enumerate(symbols, 1)}
    market = market_data(inputs, symbols)
    result = run_multi_backtest(
        traders=traders,
        risk_config=risk,
        run_id=run_id,
        instruments=[i for i in inputs.instruments if i.symbol in symbols],
        bars=market.bars,
        fx_rates=inputs.fx_rates,
        sessions=inputs.sessions,
        start=start,
        end=end,
        initial_cash_sek=cash,
        cost_config=cost_config,
        corporate_actions=market.corporate_actions,
        data_snapshot=inputs.data_snapshot,
    )
    entries = [e for p in record_run(result, ids) for e in p.entries]
    reconcile_run(result, entries, ids)
    decompose_run(result, entries, ids, market)
    return RunOutput(result, report_run(result), risk)


def run_multi(
    inputs: BacktestInputs,
    configs: Sequence[TraderConfig],
    risk: RiskConfig,
    *,
    benchmark_symbol: str,
    run_id: str,
    start: date,
    end: date,
    cash: Decimal,
    cost_config: CostConfig,
    instrument_ids: Mapping[str, int] | None = None,
) -> MultiBacktest:
    """Raise ValueError (or a reconciliation or P&L error) before returning anything.

    `instrument_ids` default to synthetic ids, which is fine when nothing is stored.
    """
    enabled = [c for c in configs if c.enabled]
    if not enabled:
        raise MultiConfigError("no enabled traders in the traders file")
    if not run_id:
        raise MultiConfigError("run id must not be empty")
    symbols = traded_symbols(configs)
    ids = dict(instrument_ids or {s: n for n, s in enumerate(symbols, 1)})
    if missing := sorted(set(symbols) - set(ids)):
        raise MultiConfigError(f"no instrument id for {', '.join(missing)}")
    try:
        check_broker_id_length(run_id, [c.id for c in enabled], symbols)
    except ValueError as exc:
        raise RunIdTooLongError(str(exc)) from None
    try:
        check_shares(run_id, [engine_trader(c, start, end) for c in enabled])
    except ValueError as exc:
        raise MultiConfigError(str(exc)) from None
    market = market_data(inputs, symbols)

    def one(limits: RiskConfig) -> RunOutput:
        return run_checked(
            inputs,
            [engine_trader(c, start, end) for c in enabled],
            limits,
            benchmark_symbol=benchmark_symbol,
            run_id=run_id,
            start=start,
            end=end,
            cash=cash,
            cost_config=cost_config,
            instrument_ids=ids,
        )

    enforced = one(risk)
    monitor = one(monitor_config(risk))  # in memory only, never stored
    bench = run_benchmark(
        inputs, benchmark_symbol, start=start, end=end, cash=cash, cost_config=cost_config
    )
    first = enforced.result.equity_curve[0].session
    shares = tuple((c, budget_share_on(c, first)) for c in enabled)
    return MultiBacktest(
        start, end, cash, inputs.data_snapshot, shares, enforced, monitor, bench, market, ids
    )
