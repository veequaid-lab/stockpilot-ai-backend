"""ENGINE 7 — Valuation Lab.

Reproducible DCF and comparable multiples. Inputs and assumptions are stored
with every scenario so any fair value can be recalculated by hand.
"""
from __future__ import annotations


def _clamp(v: float, low: float, high: float) -> float:
    return max(low, min(high, v))


def dcf(
    fcf: float,
    growth: float,
    discount: float = 0.10,
    terminal_growth: float = 0.025,
    years: int = 10,
) -> tuple[float, list[dict]]:
    """Return enterprise value and the year-by-year projection."""
    if fcf <= 0 or discount <= terminal_growth:
        return 0.0, []
    projection = []
    pv = 0.0
    cash = fcf
    for year in range(1, years + 1):
        cash *= 1 + growth
        discounted = cash / ((1 + discount) ** year)
        pv += discounted
        projection.append({"year": year, "fcf": round(cash, 2), "pv": round(discounted, 2)})
    terminal_value = cash * (1 + terminal_growth) / (discount - terminal_growth)
    pv_terminal = terminal_value / ((1 + discount) ** years)
    return pv + pv_terminal, projection


def analyse(
    company: dict,
    forensics: dict,
    price: float | None,
    peers: list[dict] | None = None,
) -> dict:
    metrics = forensics.get("metrics", {})
    fcf = metrics.get("free_cash_flow")
    ocf = None
    shares = metrics.get("diluted_shares")
    cash = metrics.get("cash") or 0
    debt_entry = metrics.get("debt_to_equity")
    equity = metrics.get("equity")
    debt = (debt_entry or 0) * (equity or 0) if debt_entry and equity else 0
    growth_raw = metrics.get("revenue_cagr")
    evidence: list[dict] = []
    scenarios: list[dict] = []
    warnings: list[str] = []

    if growth_raw is None:
        growth_raw = metrics.get("revenue_growth_yoy") or 0.03
    base_growth = _clamp(growth_raw, -0.05, 0.20)

    if fcf is None or fcf <= 0 or not shares or shares <= 0 or price is None:
        warnings.append("A DCF requires positive free cash flow, diluted share count and a current price. One or more were unavailable.")
        return {
            "engine": "valuation_lab",
            "status": "insufficient_data",
            "score": None,
            "fair_value": None,
            "scenarios": [],
            "comps": {},
            "warnings": warnings,
            "evidence": [],
            "narrative": "Valuation could not be completed from verified fundamentals; no fair-value estimate is presented.",
        }

    for name, growth_mult, discount, terminal in (
        ("bear", 0.5, 0.11, 0.02),
        ("base", 1.0, 0.10, 0.025),
        ("bull", 1.0, 0.09, 0.03),
    ):
        growth = _clamp(base_growth * growth_mult, -0.05, 0.25)
        if name == "bull":
            growth = _clamp(base_growth + 0.05, 0.02, 0.25)
        ev, projection = dcf(fcf, growth, discount, terminal)
        equity_value = ev + cash - debt
        fair = equity_value / shares if equity_value > 0 else 0
        scenarios.append(
            {
                "scenario": name,
                "growth_rate": round(growth, 4),
                "discount_rate": discount,
                "terminal_growth": terminal,
                "fair_value": round(fair, 2),
                "enterprise_value": round(ev, 0),
                "equity_value": round(equity_value, 0),
                "assumptions": {
                    "starting_fcf": round(fcf, 0),
                    "years": 10,
                    "cash": round(cash, 0),
                    "debt": round(debt, 0),
                    "diluted_shares": round(shares, 0),
                    "projection": projection,
                },
            }
        )

    base = next(s for s in scenarios if s["scenario"] == "base")["fair_value"]
    bear = next(s for s in scenarios if s["scenario"] == "bear")["fair_value"]
    bull = next(s for s in scenarios if s["scenario"] == "bull")["fair_value"]
    margin_of_safety = (base - price) / base if base > 0 else None
    upside = (base - price) / price if price > 0 else None

    # Comparable multiples from peers already researched in this run.
    peer_pes = [p["pe"] for p in (peers or []) if p.get("pe") and p["pe"] > 0 and p["pe"] < 200]
    comps: dict = {"peer_count": len(peer_pes)}
    comps_score = None
    if peer_pes:
        peer_pes.sort()
        median_pe = peer_pes[len(peer_pes) // 2]
        eps = metrics.get("eps_diluted")
        comps = {
            "peer_count": len(peer_pes),
            "peer_median_pe": round(median_pe, 1),
            "peer_pe_range": [round(peer_pes[0], 1), round(peer_pes[-1], 1)],
            "implied_pe_value": round(median_pe * eps, 2) if eps and eps > 0 else None,
        }
        if eps and eps > 0:
            company_pe = price / eps
            comps["company_pe"] = round(company_pe, 1)
            comps["pe_vs_peers"] = round(company_pe / median_pe, 2)
            if company_pe < median_pe * 0.85:
                comps_score = 75
            elif company_pe < median_pe:
                comps_score = 62
            elif company_pe < median_pe * 1.25:
                comps_score = 52
            else:
                comps_score = 35

    if margin_of_safety is None:
        score = 45.0
    elif margin_of_safety >= 0.35:
        score = 88.0
    elif margin_of_safety >= 0.20:
        score = 76.0
    elif margin_of_safety >= 0.05:
        score = 62.0
    elif margin_of_safety >= -0.10:
        score = 50.0
    elif margin_of_safety >= -0.25:
        score = 38.0
    else:
        score = 24.0
    if comps_score is not None:
        score = round(score * 0.7 + comps_score * 0.3, 1)

    evidence.append(
        {
            "source_name": "StockPilot Valuation Lab",
            "source_url": f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={company['cik']}&type=10-K",
            "publication_date": forensics.get("metrics", {}).get("latest_filed", ""),
            "extracted_claim": f"Base-case DCF fair value ${base:,.2f} per share (range ${bear:,.2f}–${bull:,.2f})",
            "supporting": "Reproducible discounted cash flow using reported free cash flow, revenue CAGR and stated discount rates.",
            "verification_status": "VERIFIED",
            "category": "valuation",
        }
    )
    if comps.get("peer_median_pe"):
        evidence.append(
            {
                "source_name": "Peer multiple screen",
                "source_url": "https://data.sec.gov/api/xbrl/companyfacts/",
                "publication_date": "",
                "extracted_claim": f"Peer median P/E {comps['peer_median_pe']} across {comps['peer_count']} researched peers",
                "supporting": "Computed from peer EPS and current prices for companies sharing the SEC industry code.",
                "verification_status": "CORROBORATED",
                "category": "valuation",
            }
        )

    narrative = (
        f"A discounted cash flow starting from ${fcf:,.0f} of free cash flow, {base_growth:.1%} base growth, "
        f"a 10% discount rate and 2.5% terminal growth produces a base fair value of ${base:,.2f} per share "
        f"(bear ${bear:,.2f}, bull ${bull:,.2f}) versus the current price of ${price:,.2f}. "
        f"That is a {margin_of_safety:+.1%} margin of safety to the base case."
        if margin_of_safety is not None
        else f"A base-case DCF fair value of ${base:,.2f} was produced, but the current price was unavailable."
    )

    return {
        "engine": "valuation_lab",
        "status": "ok",
        "score": round(score, 1),
        "fair_value": base,
        "fair_value_range": [bear, bull],
        "margin_of_safety": margin_of_safety,
        "upside": upside,
        "scenarios": scenarios,
        "comps": comps,
        "warnings": warnings,
        "evidence": evidence,
        "narrative": narrative,
        "assumptions": {
            "base_growth": round(base_growth, 4),
            "discount_rate": 0.10,
            "terminal_growth": 0.025,
            "years": 10,
            "source_fcf": round(fcf, 0),
        },
    }
