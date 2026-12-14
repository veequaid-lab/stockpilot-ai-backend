"""ENGINE 9 — Capital allocation and signal engine.

Combines independently verified engine outputs. Returns BUY, SELL/EXIT, HOLD,
WATCH or NO TRADE. Confidence is research confidence, not a calibrated
probability of profit; no probability is claimed without historical validation.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone


def _round(v: float | None, digits: int = 2) -> float | None:
    return round(v, digits) if v is not None else None


def composite_score(engines: dict) -> tuple[float, dict]:
    weights = {
        "quality": (0.30, engines.get("forensics", {}).get("score")),
        "valuation": (0.22, engines.get("valuation", {}).get("score")),
        "technical": (0.12, engines.get("technical", {}).get("score")),
        "catalyst": (0.09, engines.get("news", {}).get("score")),
        "industry": (0.05, engines.get("industry", {}).get("score")),
        "institutional": (0.04, engines.get("institutional", {}).get("score")),
        "community": (0.03, engines.get("community", {}).get("score")),
        "risk": (0.15, engines.get("adversarial", {}).get("score")),
    }
    total_weight = 0.0
    total = 0.0
    used = {}
    for key, (weight, score) in weights.items():
        if score is None:
            continue
        total += weight * float(score)
        total_weight += weight
        used[key] = {"weight": weight, "score": score}
    if total_weight == 0:
        return 0.0, used
    return round(total / total_weight, 1), used


def build_plan(action: str, price: float, technical: dict, valuation: dict, expires_days: int = 14) -> dict:
    t = technical.get("metrics", {})
    atr = t.get("atr") or price * 0.03
    support = t.get("support") or price * 0.92
    resistance = t.get("resistance") or price * 1.06
    entry_low = max(0.01, price - 0.5 * atr)
    entry_high = price + 0.5 * atr
    stop = max(support * 0.985, price - 2.2 * atr)
    if stop >= price:
        stop = price * 0.93
    risk = price - stop
    if risk <= 0:
        return {}

    # Targets must ascend: T1 is the nearer of trend resistance and 1.5R,
    # T2 is at least 2.5R and strictly above T1, T3 is the higher of fair value
    # and 1.15x T2.
    target1 = min(max(resistance, price + 1.2 * risk), price + 2.0 * risk)
    target2 = max(price + 2.5 * risk, target1 + 0.5 * risk)
    fair = valuation.get("fair_value")
    target3 = max(fair, target2 * 1.15) if fair else None
    if target3 is not None and target3 <= target2:
        target3 = target2 * 1.15
    rr = (target2 - price) / risk if risk > 0 else None
    expires = datetime.now(timezone.utc) + timedelta(days=expires_days)

    confirmation = (
        f"Entry only after a daily close above ${entry_high:.2f} (upper entry band) with volume at or above the "
        f"20-day average, or a controlled pullback into ${entry_low:.2f}–${entry_high:.2f} that holds the 50-day average."
    )
    invalidation = (
        f"Thesis is invalidated on a close below ${stop:.2f} (stop and support zone). Fundamentally it breaks if "
        "revenue growth turns negative, free cash flow turns negative, or a critical adverse filing appears."
    )
    return {
        "entry_price": _round(price),
        "entry_low": _round(entry_low),
        "entry_high": _round(entry_high),
        "stop_loss": _round(stop),
        "target1": _round(target1),
        "target2": _round(target2),
        "target3": _round(target3),
        "risk_reward": _round(rr),
        "confirmation": confirmation,
        "invalidation": invalidation,
        "expires_at": expires,
        "timeframe": "6–18 months (research-led position, not an intraday trade)",
        "atr_used": _round(atr, 3),
        "support_used": _round(support),
    }


def decide(
    company: dict,
    price: float | None,
    engines: dict,
    data_freshness: dict,
    has_open_position: bool = False,
    paper: bool = True,
) -> dict:
    score, components = composite_score(engines)
    forensics = engines.get("forensics", {})
    valuation = engines.get("valuation", {})
    technical = engines.get("technical", {})
    adversarial = engines.get("adversarial", {})
    community = engines.get("community", {})
    news = engines.get("news", {})

    blockers: list[str] = []
    if price is None or price <= 0:
        blockers.append("No current price available.")
    if forensics.get("status") != "ok":
        blockers.append("Annual financial statements are incomplete.")
    if technical.get("status") != "ok":
        blockers.append("Price history is insufficient for risk levels.")
    if data_freshness.get("price_stale"):
        blockers.append(f"Price data is stale ({data_freshness.get('price_age_days')} days old).")
    if adversarial.get("veto"):
        blockers.append("Adversarial engine veto: " + ", ".join(adversarial.get("veto_reasons", [])))
    if valuation.get("status") != "ok":
        blockers.append("Valuation could not be completed from verified fundamentals.")

    coverage_gaps = []
    if community.get("status") != "ok":
        coverage_gaps.append("community APIs not connected")
    if valuation.get("status") != "ok":
        coverage_gaps.append("valuation unavailable")
    if news.get("status") != "ok":
        coverage_gaps.append("no recent news retrieved")
    if valuation.get("comps", {}).get("peer_count", 0) < 2:
        coverage_gaps.append("thin peer comparison")

    # Coverage penalty keeps an incomplete picture from being treated as high confidence.
    confidence = max(0.0, score - 4 * len(coverage_gaps))

    if blockers:
        action = "NO TRADE"
        reason = " ".join(blockers)
    elif score >= 70:
        action = "BUY"
        reason = f"Composite research score {score:.0f}/100 with no veto and complete critical data."
    elif score >= 58:
        action = "WATCH"
        reason = f"Composite research score {score:.0f}/100 is constructive but below the BUY threshold of 70."
    elif score >= 45:
        action = "HOLD" if has_open_position else "NO TRADE"
        reason = f"Composite research score {score:.0f}/100 is neutral; no new position is justified."
    else:
        action = "NO TRADE"
        reason = f"Composite research score {score:.0f}/100 is too weak to justify capital."

    plan = {}
    if action in ("BUY", "WATCH") and price:
        plan = build_plan(action, price, technical, valuation)
        if plan:
            plan["conditional"] = action == "WATCH"
            plan["plan_note"] = (
                "Conditional watchlist levels: do not act until the confirmation conditions are met and the "
                "candidate is re-scored at BUY."
                if action == "WATCH"
                else "Actionable paper-research plan. Confirm entry conditions before acting."
            )
        if action == "BUY" and (not plan or (plan.get("risk_reward") or 0) < 1.5):
            action = "WATCH"
            reason = "Risk/reward from ATR-based levels is below 1.5; moved to WATCH rather than issuing a trade plan."

    bull = []
    if forensics.get("metrics"):
        m = forensics["metrics"]
        if m.get("revenue_growth_yoy") and m["revenue_growth_yoy"] > 0:
            bull.append(f"Revenue growing {m['revenue_growth_yoy']:.1%} year over year")
        if m.get("free_cash_flow") and m["free_cash_flow"] > 0:
            bull.append(f"Positive free cash flow of ${m['free_cash_flow']:,.0f}")
        if m.get("net_margin") and m["net_margin"] > 0.1:
            bull.append(f"Net margin of {m['net_margin']:.1%}")
    if valuation.get("fair_value") and price:
        bull.append(f"Base-case fair value ${valuation['fair_value']:,.2f} versus ${price:,.2f} market price")
    if technical.get("metrics", {}).get("trend") == "uptrend":
        bull.append("Price trend is constructive above key moving averages")

    rationale = {
        "summary": reason,
        "components": components,
        "composite_score": score,
        "research_confidence": round(confidence, 1),
        "confidence_note": "Research confidence reflects evidence quality and coverage. It is not a probability of profit.",
        "blockers": blockers,
        "coverage_gaps": coverage_gaps,
        "bull_case": bull,
        "bear_case": adversarial.get("bear_case", []),
        "risks": adversarial.get("risks", []),
        "community_status": community.get("coverage_note", ""),
        "data_freshness": data_freshness,
        "engine_status": {k: v.get("status") for k, v in engines.items()},
        "paper_mode": paper,
    }

    return {
        "action": action,
        "confidence": round(confidence, 1),
        "composite_score": score,
        "reason": reason,
        "plan": plan,
        "rationale": rationale,
        "components": components,
    }


def exit_signal(previous_signal, current_score: float, risk_score: float, price: float | None, reason: str) -> dict:
    """SELL / EXIT (closing a long), explicitly not a short-selling recommendation."""
    return {
        "action": "SELL",
        "reason": reason,
        "priority": "high",
        "is_short_recommendation": False,
        "note": "SELL/EXIT means close an existing long position. StockPilot does not recommend short selling in this release.",
        "current_score": current_score,
        "risk_score": risk_score,
        "price": price,
    }
