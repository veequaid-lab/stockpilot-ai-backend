"""Automatic stock discovery.

The screener never requires a ticker from the user. It loads the official SEC
listing universe (NYSE/Nasdaq), then screens every filer in bulk using XBRL
frames for revenue growth, profitability and cash generation. Liquidity and
price sanity checks happen after the shortlist, when real price history is
fetched.

Exchange expansion is data-driven: adding an exchange adapter and its
companies to the universe is enough for the rest of the pipeline.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Company, Exchange, ResearchCandidate, ResearchJob, ResearchRun
from ..providers.registry import sec

log = logging.getLogger("stockpilot.discovery")
settings = get_settings()

SUPPORTED_EXCHANGES = {"Nasdaq", "NYSE"}


def _company_for_cik(db: Session, cik: str) -> Company | None:
    return db.scalar(select(Company).where(Company.cik == cik))


def sync_universe(db: Session, limit: int | None = None) -> dict:
    exchanges = [
        Exchange(code="NASDAQ", name="Nasdaq Stock Market", country="US", enabled=True, coverage_status="active"),
        Exchange(code="NYSE", name="New York Stock Exchange", country="US", enabled=True, coverage_status="active"),
        Exchange(code="LSE", name="London Stock Exchange", country="GB", enabled=False, coverage_status="planned"),
        Exchange(code="TSX", name="Toronto Stock Exchange", country="CA", enabled=False, coverage_status="planned"),
        Exchange(code="ASX", name="Australian Securities Exchange", country="AU", enabled=False, coverage_status="planned"),
        Exchange(code="XETRA", name="Frankfurt / Xetra", country="DE", enabled=False, coverage_status="planned"),
        Exchange(code="TSE", name="Tokyo Stock Exchange", country="JP", enabled=False, coverage_status="planned"),
        Exchange(code="JSE", name="Johannesburg Stock Exchange", country="ZA", enabled=False, coverage_status="planned"),
    ]
    for exchange in exchanges:
        if not db.scalar(select(Exchange).where(Exchange.code == exchange.code)):
            db.add(exchange)
    db.flush()

    rows = sec.universe()
    upserted = 0
    considered = 0
    # Several listings can share one SEC filer (e.g. GOOG/GOOGL). Filings are
    # per CIK, so the research entity is one company per CIK.
    seen_ciks: set[str] = set()
    for row in rows:
        if row["exchange"] not in SUPPORTED_EXCHANGES:
            continue
        if not row["ticker"] or not row["ticker"].replace(".", "").replace("-", "").isalnum():
            continue
        if row["cik"] in seen_ciks:
            continue
        seen_ciks.add(row["cik"])
        considered += 1
        if limit and considered > limit:
            break
        company = _company_for_cik(db, row["cik"])
        if company:
            company.ticker = row["ticker"]
            company.name = row["name"]
            company.exchange = row["exchange"]
            company.is_active = True
        else:
            db.add(
                Company(
                    cik=row["cik"],
                    ticker=row["ticker"],
                    name=row["name"],
                    exchange=row["exchange"],
                    is_active=True,
                )
            )
        upserted += 1
    db.commit()
    log.info("universe synced: %s companies considered=%s", upserted, considered)
    return {"upserted": upserted, "considered": considered, "active_companies": len(db.scalars(select(Company.id)).all())}


def screen_universe(db: Session, run: ResearchRun) -> dict:
    """Bulk screen using official XBRL annual frames."""
    if not db.scalar(select(Company.id).limit(1)):
        sync_universe(db)

    latest_year = datetime.now(timezone.utc).year - 1
    periods = {"current": f"CY{latest_year}", "prior": f"CY{latest_year - 1}"}
    run.stage = "screening"
    db.commit()

    revenue_now = sec.frames_with_fallback("revenue", periods["current"])
    revenue_prior = sec.frames_with_fallback("revenue", periods["prior"])
    net_income = sec.frames_with_fallback("net_income", periods["current"])
    ocf = sec.frames_with_fallback("ocf", periods["current"])
    equity = {}
    # Balance-sheet frame for the latest period (instant concept).
    try:
        equity = sec.frames("StockholdersEquity", f"CY{latest_year}Q4I")
    except Exception:  # pragma: no cover - frame may not exist yet
        equity = {}

    companies = db.scalars(select(Company).where(Company.is_active == True)).all()  # noqa: E712
    by_cik = {c.cik.lstrip("0"): c for c in companies}

    rejections: dict[str, int] = {}
    scored: list[dict] = []
    scanned = 0

    for cik_key, company in by_cik.items():
        cik_int = int(cik_key) if cik_key.isdigit() else None
        if cik_int is None:
            continue
        scanned += 1
        rev = revenue_now.get(cik_int) or revenue_prior.get(cik_int)
        rev_now = revenue_now.get(cik_int)
        rev_old = revenue_prior.get(cik_int)
        ni = net_income.get(cik_int)
        cash = ocf.get(cik_int)

        def reject(reason: str) -> None:
            rejections[reason] = rejections.get(reason, 0) + 1

        if not rev_now or not rev_old or float(rev_old.get("val") or 0) <= 0:
            reject("missing_comparable_revenue")
            continue
        if not ni or not cash:
            reject("missing_profitability_or_cashflow")
            continue
        rev_now_val = float(rev_now["val"])
        rev_old_val = float(rev_old["val"])
        if rev_now_val < 10_000_000:
            reject("revenue_below_10m")
            continue
        growth = (rev_now_val - rev_old_val) / rev_old_val
        if growth < -0.5:
            reject("revenue_collapse")
            continue
        ni_val = float(ni["val"])
        ocf_val = float(cash["val"])
        net_margin = ni_val / rev_now_val if rev_now_val else 0
        ocf_margin = ocf_val / rev_now_val if rev_now_val else 0
        conversion = ocf_val / ni_val if ni_val > 0 else 0
        eq = equity.get(cik_int)
        equity_val = float(eq["val"]) if eq else None
        if equity_val is not None and equity_val < 0:
            reject("negative_equity")
            continue

        score = 20.0
        score += 30 * max(0.0, min(1.0, growth / 0.25))
        score += 22 * max(0.0, min(1.0, net_margin / 0.15))
        score += 16 * max(0.0, min(1.0, ocf_margin / 0.15))
        score += 10 * max(0.0, min(1.0, conversion / 1.0))
        if rev_now_val > 1_000_000_000:
            score += 5
        elif rev_now_val > 100_000_000:
            score += 2
        if growth < 0:
            score -= 12
        if ni_val < 0:
            score -= 10

        scored.append(
            {
                "company": company,
                "score": round(min(score, 100.0), 2),
                "growth": growth,
                "net_margin": net_margin,
                "ocf_margin": ocf_margin,
                "conversion": conversion,
                "revenue": rev_now_val,
                "net_income": ni_val,
                "ocf": ocf_val,
                "equity": equity_val,
                "accession": rev_now.get("accn", ""),
            }
        )

    scored.sort(key=lambda s: s["score"], reverse=True)
    shortlist = scored[: settings.max_candidates_per_run]

    run.scanned = scanned
    run.discovered = len(scored)
    run.rejected = sum(rejections.values())
    run.shortlisted = len(shortlist)
    run.stats = {
        "periods": periods,
        "rejection_reasons": rejections,
        "universe_companies": len(companies),
        "screened_at": datetime.now(timezone.utc).isoformat(),
        "frame_sources": {
            "revenue": f"https://data.sec.gov/api/xbrl/frames/us-gaap/RevenueFromContractWithCustomerExcludingAssessedTax/USD/{periods['current']}.json",
            "net_income": f"https://data.sec.gov/api/xbrl/frames/us-gaap/NetIncomeLoss/USD/{periods['current']}.json",
            "operating_cash_flow": f"https://data.sec.gov/api/xbrl/frames/us-gaap/NetCashProvidedByUsedInOperatingActivities/USD/{periods['current']}.json",
        },
    }
    run.stage = "shortlisted"
    db.commit()

    for entry in shortlist:
        existing = db.scalar(
            select(ResearchCandidate).where(
                ResearchCandidate.run_id == run.id, ResearchCandidate.company_id == entry["company"].id
            )
        )
        if existing:
            continue
        db.add(
            ResearchCandidate(
                run_id=run.id,
                company_id=entry["company"].id,
                stage="shortlisted",
                fundamental_score=entry["score"],
                payload={
                    "screening": {
                        "revenue_growth": round(entry["growth"], 4),
                        "net_margin": round(entry["net_margin"], 4),
                        "ocf_margin": round(entry["ocf_margin"], 4),
                        "cash_conversion": round(entry["conversion"], 3),
                        "revenue": entry["revenue"],
                        "net_income": entry["net_income"],
                        "operating_cash_flow": entry["ocf"],
                        "equity": entry["equity"],
                        "revenue_frame_accession": entry["accession"],
                    }
                },
            )
        )
        db.add(ResearchJob(run_id=run.id, company_id=entry["company"].id, status="queued", checkpoint={}))
    db.commit()
    return {"scanned": scanned, "discovered": len(scored), "shortlisted": len(shortlist), "rejected": run.rejected}
