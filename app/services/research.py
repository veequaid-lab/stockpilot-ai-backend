"""Research orchestration: discovery -> nine engines -> evidence -> signal.

Every stage persists its raw inputs so a signal can be audited and recomputed.
Jobs are checkpointed per company; a resumed run skips completed work.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..engines import (
    adversarial,
    community_engine,
    forensics,
    industry_engine,
    institutional_engine,
    news_engine,
    signal_engine,
    technical,
    valuation,
)
from ..models import (
    Company,
    EngineStatusRow,
    FinancialStatement,
    JobLog,
    NewsArticle,
    PriceBar,
    ResearchCandidate,
    ResearchJob,
    ResearchRun,
    Signal,
    TechnicalIndicatorRow,
    Thesis,
    ValuationScenario,
)
from ..providers.registry import community as community_provider
from ..providers.registry import news as news_provider
from ..providers.registry import sec, yahoo
from . import evidence as evidence_service
from .discovery import screen_universe, sync_universe

log = logging.getLogger("stockpilot.research")
settings = get_settings()

ENGINES = [
    "financial_forensics",
    "technical_analysis",
    "community_intelligence",
    "news_catalyst",
    "industry_intelligence",
    "institutional_insider",
    "valuation_lab",
    "adversarial_research",
    "capital_allocation",
]

_run_lock = threading.Lock()


def _set_engine(db: Session, run_id: int, engine: str, status: str, progress: float = 0, message: str = "") -> None:
    row = db.scalar(select(EngineStatusRow).where(EngineStatusRow.run_id == run_id, EngineStatusRow.engine == engine))
    if row:
        row.status = status
        row.progress = progress
        row.message = message
        row.updated_at = datetime.now(timezone.utc)
    else:
        db.add(EngineStatusRow(run_id=run_id, engine=engine, status=status, progress=progress, message=message))
    db.commit()


def _log(db: Session, level: str, source: str, message: str, meta: dict | None = None) -> None:
    db.add(JobLog(level=level, source=source, message=message[:4000], meta=meta or {}))
    db.commit()


def _save_financials(db: Session, company: Company, years: list[dict], source_url: str) -> None:
    for year in years:
        existing = db.scalar(
            select(FinancialStatement).where(
                FinancialStatement.company_id == company.id,
                FinancialStatement.fiscal_year == year["fiscal_year"],
                FinancialStatement.form == (year.get("form") or "10-K"),
            )
        )
        if existing:
            continue
        db.add(
            FinancialStatement(
                company_id=company.id,
                fiscal_year=year["fiscal_year"],
                period_end=year.get("period_end", ""),
                form=year.get("form") or "10-K",
                revenue=year.get("revenue"),
                gross_profit=year.get("gross_profit"),
                operating_income=year.get("operating_income"),
                net_income=year.get("net_income"),
                eps_diluted=year.get("eps_diluted"),
                operating_cash_flow=year.get("operating_cash_flow"),
                capex=year.get("capex"),
                free_cash_flow=year.get("free_cash_flow"),
                total_assets=year.get("total_assets"),
                total_liabilities=year.get("total_liabilities"),
                equity=year.get("equity"),
                cash=year.get("cash"),
                total_debt=year.get("total_debt"),
                diluted_shares=year.get("diluted_shares"),
                source_url=source_url,
                filed_date=year.get("filed_date", ""),
            )
        )
    db.commit()


def _save_bars(db: Session, company: Company, bars: list[dict]) -> int:
    existing_dates = set(
        db.scalars(select(PriceBar.date).where(PriceBar.company_id == company.id)).all()
    )
    added = 0
    for bar in bars:
        try:
            bar_date = date.fromisoformat(bar["date"])
        except ValueError:
            continue
        if bar_date in existing_dates:
            continue
        db.add(
            PriceBar(
                company_id=company.id,
                date=bar_date,
                open=float(bar.get("open") or bar["close"]),
                high=float(bar.get("high") or bar["close"]),
                low=float(bar.get("low") or bar["close"]),
                close=float(bar["close"]),
                volume=float(bar.get("volume") or 0),
            )
        )
        added += 1
    db.commit()
    return added


def _peer_rows(db: Session, company: Company) -> list[dict]:
    if not company.sic:
        return []
    peers = db.scalars(
        select(Company).where(Company.sic == company.sic, Company.id != company.id, Company.is_active == True)  # noqa: E712
    ).all()
    out = []
    for peer in peers:
        statements = db.scalars(
            select(FinancialStatement)
            .where(FinancialStatement.company_id == peer.id)
            .order_by(FinancialStatement.fiscal_year.desc())
            .limit(3)
        ).all()
        if not statements:
            continue
        latest = statements[0]
        growth = None
        if len(statements) > 1 and statements[1].revenue:
            growth = (latest.revenue - statements[1].revenue) / abs(statements[1].revenue)
        pe = None
        if peer.last_price and latest.eps_diluted and latest.eps_diluted > 0:
            pe = peer.last_price / latest.eps_diluted
        out.append(
            {
                "ticker": peer.ticker,
                "name": peer.name,
                "revenue": latest.revenue,
                "revenue_growth": growth,
                "pe": pe,
                "source_url": latest.source_url or f"https://data.sec.gov/submissions/CIK{peer.cik}.json",
            }
        )
    return out


def _persist_news(db: Session, company: Company, articles: list[dict]) -> None:
    for article in articles:
        if db.scalar(select(NewsArticle).where(NewsArticle.url == article["url"])):
            continue
        db.add(
            NewsArticle(
                company_id=company.id,
                title=article["title"],
                url=article["url"],
                publisher=article.get("publisher", ""),
                published_at=article.get("published_at", ""),
                event_date=article.get("event_date", ""),
                category=article.get("category", "general"),
                summary=article.get("summary", ""),
                duplicate_of=article.get("duplicate_of", ""),
                sentiment=article.get("sentiment", "neutral"),
            )
        )
    db.commit()


def _persist_community(db: Session, company: Company, discovery: dict) -> None:
    from ..models import CommunitySource

    for source in discovery.get("sources", []):
        existing = db.scalar(
            select(CommunitySource).where(
                CommunitySource.company_id == company.id,
                CommunitySource.platform == source["platform"],
                CommunitySource.name == source["name"],
            )
        )
        if existing:
            existing.status = source.get("status", existing.status)
            existing.url = source.get("url", existing.url)
        else:
            db.add(
                CommunitySource(
                    company_id=company.id,
                    platform=source["platform"],
                    name=source["name"],
                    url=source["url"],
                    relevance=source.get("relevance", "industry"),
                    status=source.get("status", "integration_required"),
                    notes=source.get("notes", ""),
                    last_checked=datetime.now(timezone.utc),
                )
            )
    db.commit()


def _freshness(price_date: str | None, latest_filing: str | None) -> dict:
    today = date.today()
    price_age = None
    if price_date:
        try:
            price_age = (today - date.fromisoformat(price_date)).days
        except ValueError:
            price_age = None
    filing_age = None
    if latest_filing:
        try:
            filing_age = (today - date.fromisoformat(latest_filing)).days
        except ValueError:
            filing_age = None
    return {
        "price_date": price_date,
        "price_age_days": price_age,
        "price_stale": price_age is None or price_age > 7,
        "latest_filing": latest_filing,
        "filing_age_days": filing_age,
        "filing_stale": filing_age is None or filing_age > 550,
    }


def research_candidate(db: Session, run: ResearchRun, company: Company, job: ResearchJob) -> dict:
    started = datetime.now(timezone.utc)
    job.status = "running"
    job.started_at = started
    job.attempts += 1
    db.commit()

    candidate = db.scalar(
        select(ResearchCandidate).where(
            ResearchCandidate.run_id == run.id, ResearchCandidate.company_id == company.id
        )
    )
    if candidate is None:
        candidate = ResearchCandidate(run_id=run.id, company_id=company.id)
        db.add(candidate)
        db.commit()

    meta = sec.meta(company.cik)
    company.sic = meta.get("sic") or company.sic
    company.sic_description = meta.get("sic_description") or company.sic_description
    company.industry = company.sic_description
    db.commit()

    years_meta = sec.annual_series(company.cik)
    years = forensics.build_financial_years(years_meta)
    companyfacts_url = f"https://data.sec.gov/api/xbrl/companyfacts/CIK{company.cik}.json"
    _save_financials(db, company, years, companyfacts_url)

    _set_engine(db, run.id, "financial_forensics", "running", 20)
    forensic = forensics.analyse(company.__dict__ | {"cik": company.cik}, years, companyfacts_url)
    _set_engine(db, run.id, "financial_forensics", "complete", 100, f"score={forensic.get('score')}")

    meta_info = sec.recent_filings(company.cik, limit=60)
    filings = meta_info

    chart_data = yahoo.bars(company.ticker, "3y")
    price = chart_data.get("price") or (chart_data["bars"][-1]["close"] if chart_data["bars"] else None)
    _save_bars(db, company, chart_data["bars"])
    company.last_price = price
    company.price_updated_at = datetime.now(timezone.utc)
    recent_bars = chart_data["bars"][-30:]
    if recent_bars:
        company.avg_dollar_volume = sum(b["close"] * b["volume"] for b in recent_bars) / len(recent_bars)
    db.commit()

    _set_engine(db, run.id, "technical_analysis", "running", 30)
    technical_result = technical.analyse(
        company.__dict__, chart_data["bars"], chart_data["source_url"], settings.min_bars
    )
    if technical_result.get("status") == "ok":
        t = technical_result["metrics"]
        db.add(
            TechnicalIndicatorRow(
                company_id=company.id,
                as_of=technical_result["as_of"],
                close=technical_result["price"],
                rsi=t.get("rsi"),
                macd=t.get("macd"),
                macd_signal=t.get("macd_signal"),
                sma20=t.get("sma20"),
                sma50=t.get("sma50"),
                sma200=t.get("sma200"),
                adx=t.get("adx"),
                atr=t.get("atr"),
                bb_upper=t.get("bb_upper"),
                bb_lower=t.get("bb_lower"),
                support=t.get("support"),
                resistance=t.get("resistance"),
                volume_avg=t.get("volume_avg"),
                volatility=t.get("volatility"),
                drawdown=t.get("drawdown"),
                trend=t.get("trend", "unknown"),
                payload={k: v for k, v in t.items() if k != "bars"},
            )
        )
        db.commit()
    _set_engine(db, run.id, "technical_analysis", "complete", 100, f"score={technical_result.get('score')}")

    # Liquidity / manipulation sanity checks (real price + volume).
    rejection = ""
    if technical_result.get("status") != "ok" or len(chart_data["bars"]) < settings.min_bars:
        rejection = "insufficient_price_history"
    elif price is None or price < settings.min_price:
        rejection = "price_below_minimum"
    elif (company.avg_dollar_volume or 0) < settings.min_avg_dollar_volume:
        rejection = "illiquid_average_dollar_volume"
    else:
        t = technical_result["metrics"]
        if (t.get("volatility") or 0) > 2.0:
            rejection = "extreme_volatility_manipulation_risk"
        elif (t.get("momentum_3m") or 0) > 3.0:
            rejection = "extreme_price_move_manipulation_risk"

    if rejection:
        candidate.stage = "rejected"
        candidate.rejection_reason = rejection
        candidate.decision = "NO TRADE"
        candidate.composite_score = 0
        candidate.fundamental_score = forensic.get("score") or 0
        candidate.payload = {"rejected": rejection, "screening": candidate.payload.get("screening", {}) if candidate.payload else {}}
        job.status = "completed"
        job.finished_at = datetime.now(timezone.utc)
        job.checkpoint = {"rejected": rejection}
        db.commit()
        return {"ticker": company.ticker, "decision": "NO TRADE", "rejected": rejection}

    _set_engine(db, run.id, "community_intelligence", "running", 20)
    community_raw = community_provider.discover(company.ticker, company.name, company.sic_description or "")
    _persist_community(db, company, community_raw)
    community_result = community_engine.analyse(company.__dict__, community_raw)
    _set_engine(db, run.id, "community_intelligence", "complete", 100, community_result["status"])

    _set_engine(db, run.id, "news_catalyst", "running", 20)
    try:
        articles = news_provider.catalysts(company.name, company.ticker, limit=18)
        news_result = news_engine.analyse(company.__dict__, articles)
        _persist_news(db, company, articles)
    except Exception as exc:  # news outage must not fabricate data
        _log(db, "warning", "news", f"News retrieval failed for {company.ticker}: {exc}")
        news_result = news_engine.analyse(company.__dict__, [])
    _set_engine(db, run.id, "news_catalyst", "complete", 100, news_result["status"])

    _set_engine(db, run.id, "industry_intelligence", "running", 30)
    peers = _peer_rows(db, company)
    industry_result = industry_engine.analyse(company.__dict__, peers, forensic)
    _set_engine(db, run.id, "industry_intelligence", "complete", 100, f"peers={len(peers)}")

    _set_engine(db, run.id, "institutional_insider", "running", 30)
    institutional_result = institutional_engine.analyse(company.__dict__, filings)
    _set_engine(db, run.id, "institutional_insider", "complete", 100, institutional_result["status"])

    _set_engine(db, run.id, "valuation_lab", "running", 45)
    valuation_result = valuation.analyse(company.__dict__, forensic, price, peers)
    if valuation_result.get("scenarios"):
        for scenario in valuation_result["scenarios"]:
            db.add(
                ValuationScenario(
                    company_id=company.id,
                    run_id=run.id,
                    scenario=scenario["scenario"],
                    growth_rate=scenario["growth_rate"],
                    discount_rate=scenario["discount_rate"],
                    terminal_growth=scenario["terminal_growth"],
                    fair_value=scenario["fair_value"],
                    assumptions=scenario["assumptions"],
                )
            )
        db.commit()
    _set_engine(db, run.id, "valuation_lab", "complete", 100, valuation_result["status"])

    _set_engine(db, run.id, "adversarial_research", "running", 60)
    adversarial_result = adversarial.analyse(
        company.__dict__, forensic, valuation_result, technical_result, news_result, institutional_result, price
    )
    _set_engine(db, run.id, "adversarial_research", "complete", 100, f"veto={adversarial_result['veto']}")

    freshness = _freshness(
        technical_result.get("as_of"),
        forensic.get("metrics", {}).get("latest_filed"),
    )
    engines = {
        "forensics": forensic,
        "technical": technical_result,
        "community": community_result,
        "news": news_result,
        "industry": industry_result,
        "institutional": institutional_result,
        "valuation": valuation_result,
        "adversarial": adversarial_result,
    }

    prior_buy = db.scalar(
        select(Signal)
        .where(Signal.company_id == company.id, Signal.action == "BUY", Signal.status == "active")
        .order_by(Signal.created_at.desc())
    )
    decision = signal_engine.decide(
        company.__dict__,
        price,
        engines,
        freshness,
        has_open_position=prior_buy is not None,
        paper=settings.paper_mode,
    )

    rationale = decision["rationale"]
    rationale.update(
        {
            "why_selected": (
                f"Automatically shortlisted from the SEC universe with a screening score of "
                f"{candidate.fundamental_score:.0f}: revenue growth {candidate.payload.get('screening', {}).get('revenue_growth', 0):.1%}, "
                f"cash conversion {candidate.payload.get('screening', {}).get('cash_conversion', 0):.2f}."
            ),
            "financial_evidence": forensic.get("narrative", ""),
            "technical_read": technical_result.get("narrative", ""),
            "news_read": news_result.get("narrative", ""),
            "community_read": community_result.get("narrative", ""),
            "industry_read": industry_result.get("narrative", ""),
            "institutional_read": institutional_result.get("narrative", ""),
            "valuation_read": valuation_result.get("narrative", ""),
            "adversarial_read": adversarial_result.get("narrative", ""),
            "data_sources": {
                "financials": companyfacts_url,
                "prices": chart_data["source_url"],
                "filings": f"https://data.sec.gov/submissions/CIK{company.cik}.json",
                "news": "Google News RSS (publisher links retained)",
            },
        }
    )

    # Persist evidence from every engine.
    for engine_result in engines.values():
        for item in engine_result.get("evidence", []):
            evidence_service.save_evidence(db, company.id, run.id, item)
    if adversarial_result.get("risks"):
        evidence_service.save_contradiction(
            db,
            company.id,
            "Adversarial review raised: " + "; ".join(r["risk"] for r in adversarial_result["risks"][:5]),
            severity="high" if adversarial_result.get("veto") else "medium",
        )
    if forensic.get("red_flags") and valuation_result.get("score") and valuation_result["score"] > 60:
        evidence_service.save_contradiction(
            db,
            company.id,
            "Attractive valuation is contradicted by: " + "; ".join(f["detail"] for f in forensic["red_flags"][:3]),
            severity="medium",
        )

    # Candidate fields
    candidate.stage = "researched"
    candidate.decision = decision["action"]
    candidate.rejection_reason = "; ".join(rationale.get("blockers", []))[:2000]
    candidate.fundamental_score = forensic.get("score") or 0
    candidate.quality_score = forensic.get("score") or 0
    candidate.valuation_score = valuation_result.get("score") or 0
    candidate.technical_score = technical_result.get("score") or 0
    candidate.catalyst_score = news_result.get("score") or 0
    candidate.industry_score = industry_result.get("score") or 0
    candidate.community_score = community_result.get("score")
    candidate.institutional_score = institutional_result.get("score") or 0
    candidate.risk_score = adversarial_result.get("risk_score") or 0
    candidate.composite_score = decision["composite_score"]
    candidate.payload = {
        "screening": candidate.payload.get("screening", {}) if candidate.payload else {},
        "price": price,
        "price_date": technical_result.get("as_of"),
        "chart": technical_result.get("bars", [])[-180:],
        "metrics": forensic.get("metrics", {}),
        "technical": technical_result.get("metrics", {}),
        "valuation": {
            "fair_value": valuation_result.get("fair_value"),
            "range": valuation_result.get("fair_value_range"),
            "margin_of_safety": valuation_result.get("margin_of_safety"),
            "scenarios": valuation_result.get("scenarios", []),
            "comps": valuation_result.get("comps", {}),
            "assumptions": valuation_result.get("assumptions", {}),
            "status": valuation_result.get("status"),
            "narrative": valuation_result.get("narrative"),
        },
        "news": {
            "articles": news_result.get("articles", []),
            "events": news_result.get("events", []),
            "narrative": news_result.get("narrative"),
        },
        "community": {
            "sources": community_result.get("sources", []),
            "discussions": community_result.get("discussions", []),
            "narrative": community_result.get("narrative"),
            "integration_status": community_result.get("integration_status"),
        },
        "industry": {
            "sic_description": industry_result.get("sic_description"),
            "competitors": industry_result.get("competitors", []),
            "narrative": industry_result.get("narrative"),
        },
        "institutional": {
            "events": institutional_result.get("events", []),
            "summary": institutional_result.get("summary", {}),
            "narrative": institutional_result.get("narrative"),
        },
        "adversarial": {
            "risks": adversarial_result.get("risks", []),
            "bear_case": adversarial_result.get("bear_case", []),
            "veto": adversarial_result.get("veto"),
            "narrative": adversarial_result.get("narrative"),
        },
        "forensics": {
            "narrative": forensic.get("narrative"),
            "red_flags": forensic.get("red_flags", []),
            "fiscal_years": forensic.get("fiscal_years", []),
        },
        "rationale": rationale,
        "freshness": freshness,
        "engine_status": {k: v.get("status") for k, v in engines.items()},
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
    db.commit()

    thesis = Thesis(
        company_id=company.id,
        run_id=run.id,
        direction="long",
        summary=forensic.get("narrative", "")[:2000],
        bull=rationale.get("bull_case", []),
        bear=rationale.get("bear_case", []),
        invalidation=decision["plan"].get("invalidation", "") if decision["plan"] else "",
    )
    db.add(thesis)

    signal_row = None
    recent_duplicate = db.scalar(
        select(Signal)
        .where(
            Signal.company_id == company.id,
            Signal.action == decision["action"],
            Signal.created_at >= datetime.now(timezone.utc) - timedelta(hours=20),
        )
        .order_by(Signal.created_at.desc())
    )
    existing_plan_valid = bool(
        recent_duplicate
        and recent_duplicate.entry_low is not None
        and (recent_duplicate.target1 or 0) < (recent_duplicate.target2 or 0)
    )
    reuse_existing = bool(
        recent_duplicate
        and (recent_duplicate.rationale or {}).get("composite_score") == decision["composite_score"]
        and (not decision["plan"] or existing_plan_valid)
    )
    if recent_duplicate and not reuse_existing and recent_duplicate.action == decision["action"]:
        # Retain the old analysis for accountability but stop showing an
        # obsolete plan as active.
        recent_duplicate.status = "superseded"
        db.flush()
    if not reuse_existing:
        plan = decision["plan"]
        signal_row = Signal(
            company_id=company.id,
            run_id=run.id,
            action=decision["action"],
            confidence=decision["confidence"],
            entry_price=plan.get("entry_price") if plan else None,
            entry_low=plan.get("entry_low") if plan else None,
            entry_high=plan.get("entry_high") if plan else None,
            stop_loss=plan.get("stop_loss") if plan else None,
            target1=plan.get("target1") if plan else None,
            target2=plan.get("target2") if plan else None,
            target3=plan.get("target3") if plan else None,
            risk_reward=plan.get("risk_reward") if plan else None,
            timeframe=plan.get("timeframe", "") if plan else "",
            confirmation=plan.get("confirmation", "") if plan else "",
            invalidation=plan.get("invalidation", "") if plan else "",
            expires_at=plan.get("expires_at") if plan else None,
            price_at_signal=price,
            data_timestamp=technical_result.get("as_of", ""),
            rationale=rationale,
            paper=settings.paper_mode,
            status="active",
        )
        db.add(signal_row)
        db.flush()
    elif recent_duplicate:
        signal_row = recent_duplicate

    # SELL / EXIT for an invalidated open BUY (not a short recommendation).
    exit_action = None
    if prior_buy and decision["action"] != "BUY":
        if decision["composite_score"] < 50 or adversarial_result.get("risk_score", 0) >= 70:
            existing_sell = db.scalar(
                select(Signal).where(
                    Signal.company_id == company.id,
                    Signal.action == "SELL",
                    Signal.created_at >= datetime.now(timezone.utc) - timedelta(hours=20),
                )
            )
            if not existing_sell:
                sell_reason = (
                    f"Exit signal for an open BUY: research score fell to {decision['composite_score']:.0f} "
                    f"with risk score {adversarial_result.get('risk_score', 0):.0f}. "
                    + ("; ".join(adversarial_result.get("veto_reasons", [])))
                )
                sell_plan = signal_engine.build_plan("SELL", price, technical_result, valuation_result) if price else {}
                exit_action = "SELL"
                prior_buy.status = "invalidated"
                db.add(
                    Signal(
                        company_id=company.id,
                        run_id=run.id,
                        action="SELL",
                        confidence=decision["confidence"],
                        entry_price=sell_plan.get("entry_price"),
                        entry_low=sell_plan.get("entry_low"),
                        entry_high=sell_plan.get("entry_high"),
                        stop_loss=sell_plan.get("stop_loss"),
                        target1=sell_plan.get("target1"),
                        target2=sell_plan.get("target2"),
                        target3=sell_plan.get("target3"),
                        risk_reward=sell_plan.get("risk_reward"),
                        timeframe="Exit existing long position",
                        confirmation="Exit on any liquidity; SELL/EXIT is not a short-selling recommendation.",
                        invalidation=sell_reason,
                        price_at_signal=price,
                        data_timestamp=technical_result.get("as_of", ""),
                        rationale={**rationale, "exit_reason": sell_reason, "is_short_recommendation": False},
                        paper=settings.paper_mode,
                        status="active",
                    )
                )
                db.flush()

    db.commit()

    if signal_row and signal_row.action in ("BUY", "SELL"):
        try:
            from .notifications import notify_signal

            notify_signal(db, signal_row, company, run)
        except Exception as exc:  # notification failure must not lose the signal
            _log(db, "error", "notifications", f"Notification failed for {company.ticker}: {exc}")

    job.status = "completed"
    job.finished_at = datetime.now(timezone.utc)
    job.checkpoint = {"decision": decision["action"], "score": decision["composite_score"], "exit": exit_action}
    run.investigated += 1
    if exit_action:
        run.signals_generated += 1
    elif signal_row:
        run.signals_generated += 1
    db.commit()
    _set_engine(db, run.id, "capital_allocation", "complete", 100, decision["action"])

    return {
        "ticker": company.ticker,
        "decision": decision["action"],
        "score": decision["composite_score"],
        "exit": exit_action,
        "price": price,
    }


def run_research(run_id: int, resume: bool = False) -> None:
    """Execute a research run end-to-end. Safe to resume from per-company checkpoints."""
    if not _run_lock.acquire(blocking=False):
        log.warning("Another research run is already executing; run %s skipped.", run_id)
        return
    db = SessionLocal()
    try:
        run = db.get(ResearchRun, run_id)
        if not run:
            return
        run.status = "running"
        run.started_at = datetime.now(timezone.utc)
        run.error = ""
        db.commit()
        _log(db, "info", "research", f"Run {run.id} started (mode={run.mode}, resume={resume})")

        for engine in ENGINES:
            _set_engine(db, run.id, engine, "pending", 0)

        if not resume or not db.scalar(select(ResearchCandidate).where(ResearchCandidate.run_id == run.id)):
            stats = screen_universe(db, run)
            _log(db, "info", "discovery", f"Screen complete: {stats}")
        else:
            _log(db, "info", "research", "Resuming from checkpoint; skipping screening")

        jobs = db.scalars(
            select(ResearchJob).where(ResearchJob.run_id == run.id, ResearchJob.status.in_(("queued", "failed")))
        ).all()
        total = max(1, len(jobs))
        for index, job in enumerate(jobs):
            company = db.get(Company, job.company_id)
            if not company:
                job.status = "failed"
                job.error = "company missing"
                db.commit()
                continue
            run.stage = f"researching {company.ticker}"
            run.investigated_update = None  # noqa: F841
            db.commit()
            success = False
            for attempt in range(2):
                try:
                    result = research_candidate(db, run, company, job)
                    _log(db, "info", "research", f"{company.ticker}: {result}")
                    success = True
                    break
                except Exception as exc:
                    db.rollback()
                    log.exception("Research failed for %s", company.ticker)
                    job = db.get(ResearchJob, job.id)
                    job.attempts = (job.attempts or 0) + 1
                    job.error = str(exc)[:2000]
                    db.commit()
                    _log(db, "error", "research", f"{company.ticker} attempt {attempt + 1} failed: {exc}")
            if not success:
                job.status = "failed"
                job.finished_at = datetime.now(timezone.utc)
                db.commit()
            run.stage = f"researched {index + 1}/{total}"
            db.commit()

        run.status = "completed"
        run.stage = "complete"
        run.finished_at = datetime.now(timezone.utc)
        db.commit()
        _log(db, "info", "research", f"Run {run.id} completed")
        try:
            from .notifications import notify_cycle_complete

            notify_cycle_complete(db, run)
        except Exception:
            pass
    except Exception as exc:
        log.exception("Run %s failed", run_id)
        db.rollback()
        run = db.get(ResearchRun, run_id)
        if run:
            run.status = "failed"
            run.error = str(exc)[:4000]
            run.finished_at = datetime.now(timezone.utc)
            db.commit()
    finally:
        db.close()
        _run_lock.release()


def create_run(db: Session, kind: str = "manual", mode: str | None = None, cycle_key: str | None = None) -> ResearchRun:
    mode = mode or settings.research_mode
    cycle_key = cycle_key or f"{kind}-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}"
    existing = db.scalar(select(ResearchRun).where(ResearchRun.cycle_key == cycle_key))
    if existing:
        return existing
    run = ResearchRun(kind=kind, mode=mode, cycle_key=cycle_key, status="queued", stage="queued")
    db.add(run)
    db.commit()
    return run


def start_run_async(run_id: int, resume: bool = False) -> None:
    thread = threading.Thread(target=run_research, args=(run_id, resume), daemon=True, name=f"research-{run_id}")
    thread.start()


def startup_recovery(db: Session) -> int:
    """Mark interrupted runs so they can be resumed explicitly."""
    stuck = db.scalars(select(ResearchRun).where(ResearchRun.status == "running")).all()
    for run in stuck:
        run.status = "interrupted"
        run.stats = {**(run.stats or {}), "recovery_note": "Server restarted during this run. Resume to continue from completed companies."}
    db.commit()
    return len(stuck)
