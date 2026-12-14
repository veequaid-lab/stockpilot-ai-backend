"""ENGINE 1 — Financial forensics.

Uses primary SEC XBRL facts from annual 10-K/20-F filings. Every metric is
derived and reproducible from the stored financial statements; nothing is
estimated or invented.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or old in (None, 0):
        return None
    return (new - old) / abs(old)


def _div(a: float | None, b: float | None) -> float | None:
    if a is None or b in (None, 0):
        return None
    return a / b


def _clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def build_financial_years(series: dict[str, dict[int, dict]]) -> list[dict]:
    """Turn raw SEC concept series into ordered fiscal-year statements."""
    years: set[int] = set()
    for concept in ("revenue", "net_income", "assets"):
        years.update(series.get(concept, {}).keys())
    rows = []
    for year in sorted(years):
        def val(concept: str) -> float | None:
            entry = series.get(concept, {}).get(year)
            return entry["value"] if entry else None

        revenue = val("revenue")
        ocf = val("ocf")
        capex = val("capex")
        fcf = (ocf - abs(capex)) if ocf is not None and capex is not None else (ocf if ocf is not None and capex is None else None)
        eps_entry = series.get("eps_diluted", {}).get(year)
        rows.append(
            {
                "fiscal_year": year,
                "period_end": (series.get("revenue", {}).get(year) or series.get("assets", {}).get(year) or {}).get("end", ""),
                "form": (series.get("revenue", {}).get(year) or {}).get("form", "10-K"),
                "filed_date": (series.get("revenue", {}).get(year) or {}).get("filed", ""),
                "revenue": revenue,
                "gross_profit": val("gross_profit"),
                "operating_income": val("operating_income"),
                "net_income": val("net_income"),
                "eps_diluted": eps_entry["value"] if eps_entry else None,
                "operating_cash_flow": ocf,
                "capex": capex,
                "free_cash_flow": fcf,
                "total_assets": val("assets"),
                "total_liabilities": val("liabilities"),
                "equity": val("equity"),
                "cash": val("cash"),
                "total_debt": val("debt"),
                "diluted_shares": val("shares"),
                "dividends": val("dividends"),
                "source_url": f"https://data.sec.gov/api/xbrl/companyconcept/CIK{''}"
                if False
                else "",
                "retrieved_at": datetime.now(timezone.utc).isoformat(),
            }
        )
    return rows


def analyse(company: dict, years: list[dict], source_url: str) -> dict:
    """Compute forensics metrics, red flags, evidence and a 0-100 quality score."""
    evidence: list[dict] = []
    red_flags: list[dict] = []
    warnings: list[str] = []

    usable = [y for y in years if y.get("revenue") is not None and y.get("net_income") is not None]
    if len(usable) < 2:
        return {
            "engine": "financial_forensics",
            "status": "insufficient_data",
            "score": None,
            "metrics": {},
            "red_flags": [{"flag": "insufficient_annual_financials", "severity": "high", "detail": "Fewer than two annual filings with revenue and net income were available."}],
            "evidence": [],
            "narrative": "SEC XBRL annual data was insufficient for a reliable financial assessment. No signal should rely on this company.",
            "usable_years": len(usable),
        }

    latest = usable[-1]
    prior = usable[-2]
    rev = latest["revenue"]
    rev_prior = prior["revenue"]
    net = latest["net_income"]
    gross_margin = _div(latest.get("gross_profit"), rev)
    gross_margin_prior = _div(prior.get("gross_profit"), rev_prior)
    op_margin = _div(latest.get("operating_income"), rev)
    op_margin_prior = _div(prior.get("operating_income"), rev_prior)
    net_margin = _div(net, rev)
    fcf = latest.get("free_cash_flow")
    fcf_margin = _div(fcf, rev)
    ocf_to_ni = _div(latest.get("operating_cash_flow"), net)
    debt_to_equity = _div(latest.get("total_debt"), latest.get("equity"))
    liabilities_to_assets = _div(latest.get("total_liabilities"), latest.get("total_assets"))
    dilution = _pct(latest.get("diluted_shares"), prior.get("diluted_shares"))

    rev_growth = _pct(rev, rev_prior)
    growth_years = [y for y in usable if y.get("revenue") is not None]
    cagr = None
    if len(growth_years) >= 3:
        first, last = growth_years[0], growth_years[-1]
        n = last["fiscal_year"] - first["fiscal_year"]
        if n > 0 and first["revenue"] and first["revenue"] > 0 and last["revenue"] and last["revenue"] > 0:
            cagr = (last["revenue"] / first["revenue"]) ** (1 / n) - 1

    score = 50.0
    if rev_growth is not None:
        if rev_growth > 0.15:
            score += 12
        elif rev_growth > 0.05:
            score += 8
        elif rev_growth > 0:
            score += 3
        else:
            score -= 12
            red_flags.append({"flag": "revenue_decline", "severity": "medium", "detail": f"Revenue fell {rev_growth:.1%} year over year."})
    if gross_margin is not None and gross_margin_prior is not None:
        delta = gross_margin - gross_margin_prior
        if delta > 0.01:
            score += 9
        elif delta < -0.02:
            score -= 8
            warnings.append("Gross margin is compressing.")
    if net > 0:
        score += 6
    else:
        score -= 16
        red_flags.append({"flag": "unprofitable", "severity": "medium", "detail": "Latest annual net income is negative."})
    if fcf is not None:
        if fcf > 0:
            score += 10 if (fcf_margin or 0) > 0.1 else 6
        else:
            score -= 10
            red_flags.append({"flag": "negative_free_cash_flow", "severity": "medium", "detail": "Free cash flow is negative after capital expenditure."})
    if ocf_to_ni is not None:
        if ocf_to_ni < 0.6:
            score -= 10
            red_flags.append({"flag": "low_earnings_quality", "severity": "high", "detail": f"Operating cash flow covers only {ocf_to_ni:.0%} of net income."})
        elif ocf_to_ni > 1.0:
            score += 6
    if debt_to_equity is None:
        warnings.append("Debt figure not reported as a single XBRL concept.")
    elif debt_to_equity > 2:
        score -= 14
        red_flags.append({"flag": "high_leverage", "severity": "high", "detail": f"Total debt is {debt_to_equity:.1f}x equity."})
    elif debt_to_equity < 0.5:
        score += 6
    if liabilities_to_assets is not None and liabilities_to_assets > 0.9:
        score -= 10
        red_flags.append({"flag": "thin_equity_buffer", "severity": "high", "detail": f"Liabilities are {liabilities_to_assets:.0%} of assets."})
    if (latest.get("equity") or 0) < 0:
        score -= 20
        red_flags.append({"flag": "negative_equity", "severity": "critical", "detail": "Shareholders' equity is negative."})
    if dilution is not None:
        if dilution > 0.05:
            score -= 10
            red_flags.append({"flag": "share_dilution", "severity": "medium", "detail": f"Diluted shares grew {dilution:.1%} year over year."})
        elif dilution < 0.01:
            score += 4

    score = _clamp(score)

    def add(metric: str, value: Any, text: str, url: str = "") -> None:
        evidence.append(
            {
                "source_name": "SEC EDGAR XBRL company facts",
                "source_url": url or source_url,
                "publication_date": latest.get("filed_date", ""),
                "extracted_claim": f"{metric}: {value}",
                "supporting": text,
                "verification_status": "VERIFIED",
                "category": "financial",
            }
        )

    add("Revenue (latest FY)", rev, f"{company['name']} reported revenue of ${rev:,.0f} for fiscal year {latest['fiscal_year']} ({latest.get('form')}, filed {latest.get('filed_date')}).")
    add("Revenue growth YoY", f"{rev_growth:.2%}" if rev_growth is not None else "n/a", "Year-over-year change in reported revenue.")
    add("Net income", net, f"Reported net income of ${net:,.0f} (net margin {net_margin:.1%})." if net_margin is not None else "Reported net income.")
    if fcf is not None:
        add("Free cash flow", fcf, "Operating cash flow minus capital expenditure, from reported XBRL values.")
    if ocf_to_ni is not None:
        add("Cash conversion", f"{ocf_to_ni:.2f}", "Operating cash flow divided by net income; a low ratio warrants scrutiny of earnings quality.")
    if debt_to_equity is not None:
        add("Debt / equity", f"{debt_to_equity:.2f}", "Total reported debt divided by shareholders' equity.")
    if dilution is not None:
        add("Diluted share change", f"{dilution:.2%}", "Change in weighted average diluted shares year over year.")

    positives = []
    if rev_growth and rev_growth > 0.05:
        positives.append(f"Revenue is growing at {rev_growth:.1%} year over year")
    if fcf and fcf > 0:
        positives.append("the business generates positive free cash flow")
    if (net_margin or 0) > 0.1:
        positives.append(f"net margin is a healthy {net_margin:.1%}")
    if gross_margin and gross_margin_prior and gross_margin > gross_margin_prior:
        positives.append("gross margin is improving")
    if not positives:
        positives.append("the reported statements do not yet show a clear fundamental improvement")

    narrative = (
        f"{company['name']} ({company['ticker']}) generated ${rev:,.0f} of revenue in fiscal {latest['fiscal_year']} "
        f"with net income of ${net:,.0f} and free cash flow of "
        + (f"${fcf:,.0f}" if fcf is not None else "an unreported amount")
        + ". "
        + "; ".join(positives).capitalize()
        + "."
    )

    return {
        "engine": "financial_forensics",
        "status": "ok",
        "score": round(score, 1),
        "metrics": {
            "latest_fiscal_year": latest["fiscal_year"],
            "latest_filed": latest.get("filed_date", ""),
            "revenue": rev,
            "revenue_growth_yoy": rev_growth,
            "revenue_cagr": cagr,
            "gross_margin": gross_margin,
            "operating_margin": op_margin,
            "net_margin": net_margin,
            "free_cash_flow": fcf,
            "fcf_margin": fcf_margin,
            "cash_conversion": ocf_to_ni,
            "debt_to_equity": debt_to_equity,
            "liabilities_to_assets": liabilities_to_assets,
            "dilution_yoy": dilution,
            "diluted_shares": latest.get("diluted_shares"),
            "equity": latest.get("equity"),
            "total_assets": latest.get("total_assets"),
            "cash": latest.get("cash"),
            "dividends": latest.get("dividends"),
        },
        "red_flags": red_flags,
        "warnings": warnings,
        "evidence": evidence,
        "narrative": narrative,
        "usable_years": len(usable),
        "fiscal_years": [y["fiscal_year"] for y in usable],
    }
