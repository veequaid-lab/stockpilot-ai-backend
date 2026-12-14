"""ENGINE 2 — Technical analysis.

Supporting evidence only. Computed from real daily OHLCV with pandas-ta-classic.
No prediction is claimed from an indicator.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd

try:
    import pandas_ta_classic as ta
except ImportError:  # pragma: no cover
    ta = None

EVIDENCE_SOURCE = "Yahoo Finance daily chart"


def _safe(value) -> float | None:
    try:
        f = float(value)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def analyse(company: dict, bars: list[dict], source_url: str, min_bars: int = 120) -> dict:
    if not bars or len(bars) < 40:
        return {
            "engine": "technical_analysis",
            "status": "insufficient_data",
            "score": None,
            "evidence": [],
            "narrative": "Insufficient price history for a technical assessment.",
        }
    df = pd.DataFrame(bars)
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df["high"] = pd.to_numeric(df["high"], errors="coerce")
    df["low"] = pd.to_numeric(df["low"], errors="coerce")
    df["volume"] = pd.to_numeric(df["volume"], errors="coerce").fillna(0)
    df = df.dropna(subset=["close"]).reset_index(drop=True)
    close, high, low = df["close"], df["high"], df["low"]

    rsi = macd = macd_signal = macd_hist = adx = atr = None
    bb_upper = bb_lower = None
    sma20 = _safe(close.rolling(20).mean().iloc[-1]) if len(df) >= 20 else None
    sma50 = _safe(close.rolling(50).mean().iloc[-1]) if len(df) >= 50 else None
    sma200 = _safe(close.rolling(200).mean().iloc[-1]) if len(df) >= 200 else None

    if ta is not None:
        try:
            rsi = _safe(ta.rsi(close, length=14).iloc[-1])
        except Exception:
            rsi = None
        try:
            macd_df = ta.macd(close, fast=12, slow=26, signal=9)
            if macd_df is not None and not macd_df.empty:
                macd = _safe(macd_df.iloc[-1, 0])
                macd_hist = _safe(macd_df.iloc[-1, 1])
                macd_signal = _safe(macd_df.iloc[-1, 2])
        except Exception:
            pass
        try:
            adx = _safe(ta.adx(high, low, close, length=14).iloc[-1, 0])
        except Exception:
            pass
        try:
            atr = _safe(ta.atr(high, low, close, length=14).iloc[-1])
        except Exception:
            pass
        try:
            bb = ta.bbands(close, length=20, std=2)
            if bb is not None and not bb.empty:
                bb_lower = _safe(bb.iloc[-1, 0])
                bb_upper = _safe(bb.iloc[-1, 2])
        except Exception:
            pass

    price = _safe(close.iloc[-1])
    atr = atr or _safe((high - low).tail(14).mean())
    support = _safe(np.percentile(low.tail(60), 20)) if len(df) >= 30 else _safe(low.tail(20).min())
    resistance = _safe(np.percentile(high.tail(60), 80)) if len(df) >= 30 else _safe(high.tail(20).max())
    volume_avg = _safe(df["volume"].tail(20).mean())
    returns = close.pct_change().dropna()
    volatility = _safe(returns.tail(30).std() * math.sqrt(252)) if len(returns) > 5 else None
    high_1y = _safe(close.tail(252).max())
    drawdown = _safe((price - high_1y) / high_1y) if high_1y else None
    momentum_3m = _safe(close.iloc[-1] / close.iloc[-64] - 1) if len(df) > 64 else None

    if sma50 and sma200 and price:
        trend = "uptrend" if price > sma50 > sma200 else "downtrend" if price < sma50 < sma200 else "mixed"
    elif sma50 and price:
        trend = "uptrend" if price > sma50 else "weak"
    else:
        trend = "unknown"

    score = 50.0
    notes: list[str] = []
    evidence: list[dict] = []

    def add(claim: str, status: str = "VERIFIED") -> None:
        evidence.append(
            {
                "source_name": EVIDENCE_SOURCE,
                "source_url": source_url,
                "publication_date": df["date"].iloc[-1],
                "extracted_claim": claim,
                "supporting": claim,
                "verification_status": status,
                "category": "technical",
            }
        )

    if trend == "uptrend":
        score += 12
        notes.append("price is above both the 50-day and 200-day moving averages (uptrend)")
    elif trend == "downtrend":
        score -= 12
        notes.append("price is below both key moving averages (downtrend)")
    if sma200 and price and price > sma200:
        score += 5
    if rsi is not None:
        if 45 <= rsi <= 65:
            score += 6
            notes.append(f"RSI is neutral at {rsi:.0f}, leaving room in either direction")
        elif rsi > 75:
            score -= 8
            notes.append(f"RSI is overbought at {rsi:.0f}")
        elif rsi < 30:
            score -= 4
            notes.append(f"RSI is oversold at {rsi:.0f}")
    if macd is not None and macd_signal is not None and macd > macd_signal:
        score += 5
        notes.append("MACD is above its signal line")
    if adx is not None and adx > 25 and trend == "uptrend":
        score += 6
        notes.append(f"ADX at {adx:.0f} confirms a directional trend")
    if momentum_3m is not None and momentum_3m > 0.10:
        score += 4
    elif momentum_3m is not None and momentum_3m < -0.15:
        score -= 6
    if drawdown is not None and drawdown < -0.35:
        score -= 5
        notes.append(f"the stock is {drawdown:.0%} below its one-year high")

    score = max(0.0, min(100.0, score))
    add(f"Close {price:.2f} on {df['date'].iloc[-1]}; trend {trend}; RSI {rsi or 'n/a'}")
    add(f"50-day SMA {sma50 or 'n/a'}, 200-day SMA {sma200 or 'n/a'}, ATR {atr or 'n/a'}")

    narrative = (
        f"The tape shows a {trend} with the latest close at ${price:,.2f}. "
        + ("; ".join(notes[:4]).capitalize() if notes else "Indicators are inconclusive.")
        + ". Technicals are treated as supporting evidence, not a standalone reason to trade."
    )

    return {
        "engine": "technical_analysis",
        "status": "ok",
        "score": round(score, 1),
        "price": price,
        "as_of": df["date"].iloc[-1],
        "metrics": {
            "rsi": rsi,
            "macd": macd,
            "macd_signal": macd_signal,
            "macd_hist": macd_hist,
            "sma20": sma20,
            "sma50": sma50,
            "sma200": sma200,
            "adx": adx,
            "atr": atr,
            "bb_upper": bb_upper,
            "bb_lower": bb_lower,
            "support": support,
            "resistance": resistance,
            "volume_avg": volume_avg,
            "volatility": volatility,
            "drawdown": drawdown,
            "momentum_3m": momentum_3m,
            "trend": trend,
        },
        "evidence": evidence,
        "narrative": narrative,
        "source_url": source_url,
        "bars_used": len(df),
        "bars": [{"date": b["date"], "close": b["close"], "volume": b["volume"]} for b in bars[-260:]],
    }
