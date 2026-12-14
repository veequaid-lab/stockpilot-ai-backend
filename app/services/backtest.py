"""Historical backtesting and walk-forward validation.

Two levels are supported:

* ``run_backtest`` — a single company, used by ``/api/backtest/{ticker}``.
* ``run_portfolio_backtest`` — the same transparent trend rule applied across a
  basket of names (by default the companies the app has actually signalled),
  aggregated into an equal-weight equity curve and compared against an
  equal-weight buy-and-hold benchmark and the S&P 500.

The rule is evaluated on real daily prices with a 70/30 chronological
in-sample / out-of-sample split. This validates the *mechanics* of a
rules-based signal, not the full fundamental engine, and is labelled
accordingly. Transaction costs and slippage are excluded.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Backtest, Company, Signal
from ..providers.registry import yahoo

TRADING_DAYS = 252

STRATEGY_DESCRIPTION = (
    "Long when close>SMA200, SMA50>SMA200, RSI 45-70 and close>SMA50; "
    "exit below SMA50, 2xATR stop, 4xATR target."
)


def _rsi(series: pd.Series, length: int = 14) -> pd.Series:
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(length).mean()
    loss = -delta.clip(upper=0).rolling(length).mean()
    rs = gain / loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


def _prepare(company_ticker: str, range_: str = "5y") -> pd.DataFrame | None:
    """Fetch and enrich daily bars, or return None when history is unusable."""
    try:
        data = yahoo.bars(company_ticker, range_)
    except Exception:
        return None
    bars = data.get("bars") or []
    if len(bars) < 400:
        return None

    df = pd.DataFrame(bars)
    df["close"] = pd.to_numeric(df["close"])
    df["high"] = pd.to_numeric(df["high"])
    df["low"] = pd.to_numeric(df["low"])
    df["sma50"] = df["close"].rolling(50).mean()
    df["sma200"] = df["close"].rolling(200).mean()
    df["rsi"] = _rsi(df["close"])
    tr = pd.concat(
        [
            df["high"] - df["low"],
            (df["high"] - df["close"].shift()).abs(),
            (df["low"] - df["close"].shift()).abs(),
        ],
        axis=1,
    ).max(axis=1)
    df["atr"] = tr.rolling(14).mean()
    df = df.dropna(subset=["sma200", "atr", "rsi"]).reset_index(drop=True)
    if len(df) < 120:
        return None
    return df


def _simulate(df: pd.DataFrame, atr_mult_stop: float = 2.0, atr_mult_target: float = 4.0) -> dict:
    """Run the trend rule over ``df`` and return dated daily strategy returns.

    Only same-day closes and intrabar stop/target levels are used; no future
    data is consulted.
    """
    dates: list[str] = []
    returns: list[float] = []
    trades: list[dict] = []
    in_position = False
    entry = stop = target = 0.0
    entry_date = ""
    days_in_market = 0

    for i in range(1, len(df)):
        row = df.iloc[i]
        prev = df.iloc[i - 1]
        day_return = 0.0

        if in_position:
            days_in_market += 1
            exit_price: float | None = None
            reason = ""
            if float(row["low"]) <= stop:
                exit_price, reason = stop, "stop"
            elif float(row["high"]) >= target:
                exit_price, reason = target, "target"
            elif float(row["close"]) < float(row["sma50"]):
                exit_price, reason = float(row["close"]), "trend_exit"

            if exit_price is not None:
                day_return = exit_price / float(prev["close"]) - 1
                trades.append(
                    {
                        "entry": round(entry, 4),
                        "exit": round(exit_price, 4),
                        "entry_date": entry_date,
                        "exit_date": row["date"],
                        "reason": reason,
                        "return": exit_price / entry - 1,
                    }
                )
                in_position = False
            else:
                day_return = float(row["close"]) / float(prev["close"]) - 1

        if not in_position:
            atr = float(row["atr"])
            if (
                float(row["close"]) > float(row["sma200"])
                and float(row["sma50"]) > float(row["sma200"])
                and 45 <= float(row["rsi"]) <= 70
                and float(row["close"]) > float(row["sma50"])
                and not math.isnan(atr)
            ):
                in_position = True
                entry = float(row["close"])
                stop = entry - atr_mult_stop * atr
                target = entry + atr_mult_target * atr
                entry_date = row["date"]

        dates.append(row["date"])
        returns.append(day_return)

    if in_position:
        last = df.iloc[-1]
        trades.append(
            {
                "entry": round(entry, 4),
                "exit": round(float(last["close"]), 4),
                "entry_date": entry_date,
                "exit_date": last["date"],
                "reason": "open_at_end",
                "return": float(last["close"]) / entry - 1,
            }
        )

    return {
        "dates": dates,
        "returns": returns,
        "trades": trades,
        "days_in_market": days_in_market,
        "days": len(dates),
    }


def _stats(returns: list[float], trades: list[dict], start_equity: float = 1.0) -> dict:
    equity = start_equity
    peak = start_equity
    max_dd = 0.0
    curve = [start_equity]
    for r in returns:
        equity *= 1 + r
        peak = max(peak, equity)
        if peak > 0:
            max_dd = min(max_dd, equity / peak - 1)
        curve.append(equity)

    rets = pd.Series(returns) if returns else pd.Series([], dtype=float)
    std = rets.std() if len(rets) > 1 else None
    sharpe = (rets.mean() / std * math.sqrt(TRADING_DAYS)) if std and std > 0 else None
    wins = [t for t in trades if t["return"] > 0]

    return {
        "trade_count": len(trades),
        "win_rate": round(len(wins) / len(trades) * 100, 2) if trades else None,
        "avg_return": round(float(np.mean([t["return"] for t in trades])) * 100, 2) if trades else None,
        "total_return": round(float(equity - start_equity) * 100, 2),
        "max_drawdown": round(float(max_dd) * 100, 2),
        "sharpe": round(float(sharpe), 2) if sharpe else None,
        "curve": curve,
        "trades": trades,
    }


def _run_segment(df: pd.DataFrame, atr_mult_stop: float = 2.0, atr_mult_target: float = 4.0) -> dict:
    sim = _simulate(df, atr_mult_stop, atr_mult_target)
    stats = _stats(sim["returns"], sim["trades"])
    return {
        "trades": stats["trades"],
        "trade_count": stats["trade_count"],
        "win_rate": stats["win_rate"],
        "avg_return": stats["avg_return"],
        "total_return": stats["total_return"],
        "max_drawdown": stats["max_drawdown"],
        "sharpe": stats["sharpe"],
        "equity_curve": [
            {"date": date, "equity": round(value, 4)}
            for date, value in zip(sim["dates"], stats["curve"][1:])
        ],
    }


def run_backtest(db: Session, company: Company, strategy: str = "trend_valuation") -> dict:
    df = _prepare(company.ticker, "5y")
    if df is None:
        return {"error": "Insufficient history for a meaningful backtest (need 400+ daily bars).", "status": "insufficient_data"}

    split = int(len(df) * 0.7)
    in_sample = _run_segment(df.iloc[:split].reset_index(drop=True))
    out_sample = _run_segment(df.iloc[split:].reset_index(drop=True))
    benchmark = round((df["close"].iloc[-1] / df["close"].iloc[0] - 1) * 100, 2)

    payload = {
        "strategy": STRATEGY_DESCRIPTION,
        "look_ahead_note": "Rules use only same-day closes and intrabar stop/target checks; no future data is used.",
        "period": {"start": df["date"].iloc[0], "end": df["date"].iloc[-1], "bars": len(df)},
        "in_sample": in_sample,
        "out_of_sample": out_sample,
        "benchmark_buy_and_hold_pct": benchmark,
        "walk_forward_note": "70/30 chronological split. Out-of-sample results are the honest estimate; in-sample results are optimistic by construction.",
        "survivorship_note": "Single-company backtests are not a portfolio simulation and exclude transaction costs and slippage.",
        "status": "ok",
    }
    db.add(
        Backtest(
            company_id=company.id,
            strategy=strategy,
            start_date=df["date"].iloc[0],
            end_date=df["date"].iloc[-1],
            trades=out_sample["trade_count"],
            win_rate=out_sample["win_rate"],
            avg_return=out_sample["avg_return"],
            max_drawdown=out_sample["max_drawdown"],
            sharpe=out_sample["sharpe"],
            benchmark_return=benchmark,
            payload=payload,
        )
    )
    db.commit()
    return payload


# --------------------------------------------------------------------- portfolio


def _select_universe(db: Session, limit: int, source: str) -> list[Company]:
    """Pick tickers to evaluate.

    ``signals`` uses the companies the research engine has actually signalled.
    ``liquidity`` falls back to the most liquid active names.
    """
    if source == "signals":
        rows = db.execute(
            select(Company)
            .join(Signal, Signal.company_id == Company.id)
            .group_by(Company.id)
            .order_by(Company.avg_dollar_volume.desc().nullslast())
            .limit(limit)
        ).scalars().all()
        if len(rows) >= 5:
            return rows

    return db.scalars(
        select(Company)
        .where(Company.is_active.is_(True), Company.avg_dollar_volume.is_not(None))
        .order_by(Company.avg_dollar_volume.desc())
        .limit(limit)
    ).all()


def _pct_change_curve(closes: list[float]) -> list[float]:
    out = [0.0]
    for i in range(1, len(closes)):
        prev = closes[i - 1]
        out.append((closes[i] / prev - 1) if prev else 0.0)
    return out


def run_portfolio_backtest(db: Session, limit: int = 25, source: str = "signals", range_: str = "3y") -> dict:
    """Equal-weight portfolio backtest of the trend rule across a basket."""
    companies = _select_universe(db, max(3, min(limit, 60)), source)
    if not companies:
        return {"status": "insufficient_data", "error": "No companies available to backtest. Run discovery first."}

    per_ticker: list[dict] = []
    strategy_by_date: dict[str, list[float]] = {}
    bench_by_date: dict[str, list[float]] = {}
    evaluated: list[str] = []
    skipped: list[str] = []

    for company in companies:
        df = _prepare(company.ticker, range_)
        if df is None:
            skipped.append(company.ticker)
            continue

        dates = list(df["date"].iloc[1:])
        closes = [float(x) for x in df["close"].iloc[1:]]

        sim = _simulate(df)
        strat_returns = sim["returns"]
        bench_returns = _pct_change_curve(closes)

        for date, r in zip(dates, strat_returns):
            strategy_by_date.setdefault(date, []).append(r)
        for date, r in zip(dates, bench_returns):
            bench_by_date.setdefault(date, []).append(r)

        # Per-name metrics for the detail table.
        split = int(len(sim["returns"]) * 0.7)
        in_stats = _stats(sim["returns"][:split], [t for t in sim["trades"] if t["exit_date"] <= (dates[split - 1] if split else dates[0])])
        out_stats = _stats(sim["returns"][split:], [t for t in sim["trades"] if t["exit_date"] > (dates[split - 1] if split else dates[0])])
        total = _stats(sim["returns"], sim["trades"])

        per_ticker.append(
            {
                "ticker": company.ticker,
                "name": company.name,
                "trade_count": total["trade_count"],
                "win_rate": total["win_rate"],
                "total_return_pct": total["total_return"],
                "max_drawdown_pct": total["max_drawdown"],
                "exposure_pct": round(sim["days_in_market"] / max(1, sim["days"]) * 100, 1),
                "in_sample_return_pct": in_stats["total_return"],
                "out_of_sample_return_pct": out_stats["total_return"],
                "benchmark_return_pct": round((closes[-1] / closes[0] - 1) * 100, 2) if closes else None,
            }
        )
        evaluated.append(company.ticker)

    if not evaluated:
        return {"status": "insufficient_data", "error": "None of the selected tickers had enough price history."}

    dates_sorted = sorted(set().union(*[set(v.keys()) for v in (strategy_by_date, bench_by_date)]))
    strategy_returns: list[float] = []
    benchmark_returns: list[float] = []
    for date in dates_sorted:
        s_vals = strategy_by_date.get(date) or []
        b_vals = bench_by_date.get(date) or []
        strategy_returns.append(sum(s_vals) / len(s_vals) if s_vals else 0.0)
        benchmark_returns.append(sum(b_vals) / len(b_vals) if b_vals else 0.0)

    # Market benchmark: S&P 500 over the same window.
    market_returns: list[float] = [0.0] * len(dates_sorted)
    market_start = market_end = None
    try:
        spy = yahoo.bars("SPY", range_)
        spy_bars = {b["date"]: float(b["close"]) for b in spy.get("bars") or []}
        spy_dates = [b["date"] for b in spy.get("bars") or []]
        aligned = [spy_bars[d] for d in spy_dates if d in set(dates_sorted)]
        if len(aligned) > 2:
            market_start, market_end = aligned[0], aligned[-1]
            spy_prev = None
            spy_lookup: dict[str, float] = {}
            for d in dates_sorted:
                if d in spy_bars:
                    strong = spy_bars[d]
                    spy_lookup[d] = (strong / spy_prev - 1) if spy_prev else 0.0
                    spy_prev = strong
            market_returns = [spy_lookup.get(d, 0.0) for d in dates_sorted]
    except Exception:
        pass

    def _curve(returns: list[float]) -> list[float]:
        eq = 1.0
        out = [1.0]
        for r in returns:
            eq *= 1 + r
            out.append(eq)
        return out

    strat_curve = _curve(strategy_returns)
    bench_curve = _curve(benchmark_returns)
    market_curve = _curve(market_returns)

    equity_curve = [
        {
            "date": date,
            "strategy": round((strat_curve[i + 1] - 1) * 100, 2),
            "benchmark": round((bench_curve[i + 1] - 1) * 100, 2),
            "market": round((market_curve[i + 1] - 1) * 100, 2),
        }
        for i, date in enumerate(dates_sorted)
    ]

    def _annualized(returns: list[float]) -> float:
        eq = 1.0
        for r in returns:
            eq *= 1 + r
        years = len(returns) / TRADING_DAYS
        if years <= 0 or eq <= 0:
            return 0.0
        return round((eq ** (1 / years) - 1) * 100, 2)

    split = int(len(dates_sorted) * 0.7)
    is_stats = _stats(strategy_returns[:split], [])
    oos_stats = _stats(strategy_returns[split:], [])
    oos_bench = (bench_curve[-1] / bench_curve[split] - 1) * 100 if split < len(bench_curve) else 0.0
    total_equity = strat_curve[-1]

    peak = 1.0
    max_dd = 0.0
    for v in strat_curve:
        peak = max(peak, v)
        max_dd = min(max_dd, v / peak - 1)

    rets = pd.Series(strategy_returns)
    std = rets.std() if len(rets) > 1 else None
    sharpe = (rets.mean() / std * math.sqrt(TRADING_DAYS)) if std and std > 0 else None

    trade_count = sum(t["trade_count"] for t in per_ticker)
    win_rates = [t["win_rate"] for t in per_ticker if t["win_rate"] is not None]
    total_return_pct = round((total_equity - 1) * 100, 2)
    benchmark_return_pct = round((bench_curve[-1] - 1) * 100, 2)
    market_return_pct = round((market_curve[-1] - 1) * 100, 2)

    return {
        "status": "ok",
        "strategy": STRATEGY_DESCRIPTION,
        "period": {
            "start": dates_sorted[0],
            "end": dates_sorted[-1],
            "trading_days": len(dates_sorted),
            "years": round(len(dates_sorted) / TRADING_DAYS, 2),
        },
        "universe": {
            "source": source,
            "requested": len(companies),
            "evaluated": len(evaluated),
            "tickers": evaluated,
            "skipped": skipped,
        },
        "metrics": {
            "total_return_pct": total_return_pct,
            "benchmark_return_pct": benchmark_return_pct,
            "market_return_pct": market_return_pct,
            "alpha_vs_benchmark_pct": round(total_return_pct - benchmark_return_pct, 2),
            "alpha_vs_market_pct": round(total_return_pct - market_return_pct, 2),
            "annualized_return_pct": _annualized(strategy_returns),
            "max_drawdown_pct": round(max_dd * 100, 2),
            "sharpe": round(float(sharpe), 2) if sharpe else None,
            "trade_count": trade_count,
            "avg_win_rate_pct": round(sum(win_rates) / len(win_rates), 2) if win_rates else None,
            "in_sample_return_pct": is_stats["total_return"],
            "out_of_sample_return_pct": oos_stats["total_return"],
            "out_of_sample_benchmark_pct": round(oos_bench, 2),
        },
        "equity_curve": equity_curve,
        "per_ticker": sorted(per_ticker, key=lambda t: (t["total_return_pct"] or 0), reverse=True),
        "notes": {
            "walk_forward": "70/30 chronological split. Out-of-sample results are the honest estimate.",
            "method": "Equal-weight average of per-name daily returns; names out of the market earn cash (0%).",
            "costs": "Excludes transaction costs, slippage and survivorship bias. Not investment advice.",
        },
    }
