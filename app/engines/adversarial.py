"""ENGINE 8 — Adversarial research.

Actively tries to disprove the investment case. This engine can veto a BUY
even when every other engine is constructive.
"""
from __future__ import annotations

VETO_PATTERNS = (
    "fraud", "accounting irregularit", "restatement", "going concern", "bankruptcy",
    "delisting", "sec investigation", "doj investigation", "class action",
)


def analyse(
    company: dict,
    forensics: dict,
    valuation: dict,
    technical: dict,
    news: dict,
    institutional: dict,
    price: float | None,
) -> dict:
    risks: list[dict] = []
    bear_points: list[str] = []
    veto = False
    critical: list[str] = []

    for flag in forensics.get("red_flags", []):
        risks.append(
            {
                "risk": flag["flag"].replace("_", " "),
                "severity": flag.get("severity", "medium"),
                "detail": flag.get("detail", ""),
                "source": "Financial forensics",
            }
        )
        bear_points.append(flag.get("detail", flag["flag"]))
        if flag.get("severity") == "critical":
            veto = True
            critical.append(flag["flag"])

    metrics = forensics.get("metrics", {})
    if metrics.get("revenue_growth_yoy") is not None and metrics["revenue_growth_yoy"] < -0.10:
        risks.append({"risk": "steep revenue decline", "severity": "high", "detail": f"Revenue contracted {metrics['revenue_growth_yoy']:.1%} year over year.", "source": "Financial forensics"})
    if metrics.get("cash_conversion") is not None and metrics["cash_conversion"] < 0.5:
        bear_points.append("accounting profit is not converting into cash")

    if valuation.get("status") == "ok" and valuation.get("margin_of_safety") is not None:
        mos = valuation["margin_of_safety"]
        if mos < -0.25:
            risks.append({"risk": "valuation premium", "severity": "high", "detail": f"The base-case DCF sits {abs(mos):.0%} below the current price.", "source": "Valuation Lab"})
            bear_points.append("the current price already exceeds the base-case intrinsic value")
        comps = valuation.get("comps", {})
        if comps.get("pe_vs_peers") and comps["pe_vs_peers"] > 1.6:
            risks.append({"risk": "multiple expansion", "severity": "medium", "detail": f"The stock trades at {comps['pe_vs_peers']:.1f}x the peer median P/E.", "source": "Valuation Lab"})

    if technical.get("status") == "ok":
        t = technical.get("metrics", {})
        if t.get("trend") == "downtrend":
            risks.append({"risk": "negative price trend", "severity": "medium", "detail": "Price is below its 50- and 200-day moving averages.", "source": "Technical analysis"})
            bear_points.append("the price trend is broken")
        if t.get("drawdown") is not None and t["drawdown"] < -0.40:
            risks.append({"risk": "severe drawdown", "severity": "medium", "detail": f"Shares are {abs(t['drawdown']):.0%} below the one-year high.", "source": "Technical analysis"})
        if t.get("rsi") is not None and t["rsi"] > 78:
            risks.append({"risk": "overbought", "severity": "low", "detail": f"RSI is {t['rsi']:.0f}, raising entry risk.", "source": "Technical analysis"})
        if t.get("volatility") is not None and t["volatility"] > 0.6:
            risks.append({"risk": "high volatility", "severity": "medium", "detail": f"Annualised 30-day volatility is {t['volatility']:.0%}.", "source": "Technical analysis"})

    for article in news.get("articles", []):
        text = f"{article.get('title', '')} {article.get('summary', '')}".lower()
        if article.get("sentiment") == "negative":
            for pattern in VETO_PATTERNS:
                if pattern in text:
                    veto = True
                    critical.append(pattern)
            risks.append(
                {
                    "risk": "negative news development",
                    "severity": "high" if article.get("category") in {"legal", "regulatory", "earnings"} else "medium",
                    "detail": article.get("title", ""),
                    "source": article.get("publisher", "News"),
                    "source_url": article.get("url", ""),
                    "published_at": article.get("published_at", ""),
                }
            )
            bear_points.append(f"news flow includes: {article.get('title', '')}")

    if institutional.get("status") == "ok" and not institutional.get("events"):
        risks.append({"risk": "no recent ownership disclosures", "severity": "low", "detail": "No recent insider or institutional filings were found in the SEC index.", "source": "Institutional engine"})

    penalties = {"low": 5, "medium": 10, "high": 18, "critical": 30}
    risk_score = 20 + sum(penalties.get(r["severity"], 5) for r in risks)
    risk_score = max(0.0, min(100.0, risk_score))
    if veto:
        risk_score = max(risk_score, 85.0)

    if not bear_points:
        bear_points.append("No material disconfirming evidence surfaced in this cycle, which itself argues for a wider margin of safety.")

    narrative = (
        f"The adversarial review identified {len(risks)} risk factors"
        + (f" including critical issues: {', '.join(sorted(set(critical)))}" if critical else "")
        + f". Aggregate downside-risk score is {risk_score:.0f}/100. "
        + ("This engine vetoes a BUY recommendation." if veto else "No veto was triggered, but the listed risks remain live.")
    )

    return {
        "engine": "adversarial_research",
        "status": "ok",
        "score": round(100 - risk_score, 1),
        "risk_score": round(risk_score, 1),
        "risks": risks,
        "bear_case": bear_points[:12],
        "veto": veto,
        "veto_reasons": sorted(set(critical)),
        "narrative": narrative,
        "evidence": [],
    }
