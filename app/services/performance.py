"""Permanent signal accountability.

Signals are never deleted or rewritten. This service appends price checks,
measures maximum adverse/favourable excursion and compares against a benchmark.
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Company, Signal, SignalHistory
from ..providers.registry import yahoo

log = logging.getLogger("stockpilot.performance")


def _bars_after(symbol: str, start: date) -> list[dict]:
    data = yahoo.bars(symbol, "3y")
    return [b for b in data["bars"] if b["date"] >= start.isoformat()]


def update_signal(db: Session, signal: Signal) -> SignalHistory | None:
    company = db.get(Company, signal.company_id)
    if not company or not signal.price_at_signal:
        return None
    created = (signal.created_at or datetime.now(timezone.utc)).date()
    try:
        bars = _bars_after(company.ticker, created)
    except Exception as exc:
        log.warning("Performance price check failed for %s: %s", company.ticker, exc)
        return None
    if not bars:
        return None
    closes = [b["close"] for b in bars]
    current = closes[-1]
    low = min(b["low"] for b in bars)
    high = max(b["high"] for b in bars)
    entry = signal.price_at_signal
    return_pct = (current - entry) / entry * 100
    mae = (low - entry) / entry * 100
    mfe = (high - entry) / entry * 100

    benchmark = None
    try:
        spy = _bars_after("SPY", created)
        if spy:
            benchmark = (spy[-1]["close"] - spy[0]["close"]) / spy[0]["close"] * 100
    except Exception:
        benchmark = None

    outcome = "open"
    if signal.action == "BUY":
        if signal.stop_loss and low <= signal.stop_loss:
            outcome = "stopped_out"
        elif signal.target1 and high >= signal.target1:
            outcome = "target1_reached"
        elif signal.expires_at and datetime.now(timezone.utc) > signal.expires_at.replace(tzinfo=signal.expires_at.tzinfo or timezone.utc):
            outcome = "expired"
    if outcome != "open":
        signal.status = "closed" if outcome in ("stopped_out", "expired") else "target_hit"

    history = SignalHistory(
        signal_id=signal.id,
        checked_at=datetime.now(timezone.utc),
        price=round(current, 4),
        return_pct=round(return_pct, 2),
        benchmark_return_pct=round(benchmark, 2) if benchmark is not None else None,
        mae_pct=round(mae, 2),
        mfe_pct=round(mfe, 2),
        outcome=outcome,
        note=f"{len(bars)} trading days observed since signal.",
    )
    db.add(history)
    db.commit()
    return history


def update_all_signals(db: Session) -> dict:
    signals = db.scalars(select(Signal).where(Signal.status.in_(("active", "target_hit")))).all()
    updated = 0
    for signal in signals:
        if update_signal(db, signal):
            updated += 1
    return {"signals_checked": len(signals), "updated": updated}


def summary(db: Session) -> dict:
    from ..models import SignalHistory

    histories = db.scalars(select(SignalHistory).order_by(SignalHistory.checked_at.desc())).all()
    latest_by_signal: dict[int, SignalHistory] = {}
    for h in histories:
        latest_by_signal.setdefault(h.signal_id, h)
    completed = [h for h in latest_by_signal.values() if h.outcome in ("stopped_out", "target1_reached", "expired")]
    wins = [h for h in completed if (h.return_pct or 0) > 0]
    returns = [h.return_pct for h in latest_by_signal.values() if h.return_pct is not None]
    benchmark = [h.benchmark_return_pct for h in latest_by_signal.values() if h.benchmark_return_pct is not None]
    avg_mae = sum(h.mae_pct for h in latest_by_signal.values() if h.mae_pct is not None) / len([h for h in latest_by_signal.values() if h.mae_pct is not None]) if latest_by_signal else 0
    avg_mfe = sum(h.mfe_pct for h in latest_by_signal.values() if h.mfe_pct is not None) / len([h for h in latest_by_signal.values() if h.mfe_pct is not None]) if latest_by_signal else 0

    return {
        "tracked_signals": len(latest_by_signal),
        "closed_signals": len(completed),
        "wins": len(wins),
        "win_rate": round(len(wins) / len(completed) * 100, 2) if completed else None,
        "avg_return_pct": round(sum(returns) / len(returns), 2) if returns else None,
        "avg_benchmark_pct": round(sum(benchmark) / len(benchmark), 2) if benchmark else None,
        "avg_max_adverse_excursion_pct": round(avg_mae, 2) if latest_by_signal else None,
        "avg_max_favourable_excursion_pct": round(avg_mfe, 2) if latest_by_signal else None,
        "validation_status": "paper_research_mode",
        "calibration_note": "Win rate is descriptive history only. No calibrated probability is claimed until walk-forward validation on a larger sample is complete.",
        "history": [
            {
                "signal_id": h.signal_id,
                "checked_at": h.checked_at.isoformat(),
                "price": h.price,
                "return_pct": h.return_pct,
                "benchmark_return_pct": h.benchmark_return_pct,
                "mae_pct": h.mae_pct,
                "mfe_pct": h.mfe_pct,
                "outcome": h.outcome,
            }
            for h in list(latest_by_signal.values())[:100]
        ],
    }
