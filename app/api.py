"""Public and administrative API."""
from __future__ import annotations

import csv
import io
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import (
    AppSetting,
    CommunitySource,
    Company,
    Device,
    EngineStatusRow,
    Evidence,
    FinancialStatement,
    JobLog,
    NewsArticle,
    Notification,
    ProviderConfig,
    ResearchCandidate,
    ResearchJob,
    ResearchRun,
    Signal,
    SignalHistory,
    TechnicalIndicatorRow,
    Thesis,
    ValuationScenario,
)
from .providers.registry import provider_status, yahoo
from .services.backtest import run_backtest, run_portfolio_backtest
from .services.performance import summary as performance_summary
from .services.performance import update_all_signals
from .services.research import create_run, start_run_async
from .services.scheduler import scheduler_status

settings = get_settings()
router = APIRouter(prefix="/api")
admin_router = APIRouter(prefix="/api/admin")

PUBLIC_NOTE = (
    "Research output in paper mode. Prices may be delayed. Signals are research conclusions, "
    "not investment advice, and confidence is not a probability of profit."
)


def require_admin(x_admin_key: str | None = Header(default=None)) -> None:
    if not x_admin_key or not secrets.compare_digest(x_admin_key, settings.admin_api_key):
        raise HTTPException(status_code=401, detail="Invalid or missing X-Admin-Key")


def _company(company: Company) -> dict:
    return {
        "id": company.id,
        "ticker": company.ticker,
        "name": company.name,
        "exchange": company.exchange,
        "sic": company.sic,
        "sic_description": company.sic_description,
        "industry": company.industry,
        "currency": company.currency,
        "price": company.last_price,
        "avg_dollar_volume": company.avg_dollar_volume,
        "price_updated_at": company.price_updated_at.isoformat() if company.price_updated_at else None,
    }


def _signal(signal: Signal, company: Company | None) -> dict:
    return {
        "id": signal.id,
        "ticker": company.ticker if company else "",
        "name": company.name if company else "",
        "exchange": company.exchange if company else "",
        "action": signal.action,
        "confidence": signal.confidence,
        "status": signal.status,
        "paper": signal.paper,
        "price": signal.price_at_signal,
        "data_timestamp": signal.data_timestamp,
        "created_at": signal.created_at.isoformat() if signal.created_at else None,
        "expires_at": signal.expires_at.isoformat() if signal.expires_at else None,
        "entry_price": signal.entry_price,
        "entry_low": signal.entry_low,
        "entry_high": signal.entry_high,
        "stop_loss": signal.stop_loss,
        "target1": signal.target1,
        "target2": signal.target2,
        "target3": signal.target3,
        "risk_reward": signal.risk_reward,
        "timeframe": signal.timeframe,
        "confirmation": signal.confirmation,
        "invalidation": signal.invalidation,
        "rationale": signal.rationale,
    }


def latest_run(db: Session) -> ResearchRun | None:
    return db.scalar(select(ResearchRun).order_by(ResearchRun.id.desc()))


def _run_payload(run: ResearchRun | None) -> dict:
    if not run:
        return {"status": "none", "stage": "no research cycle has run", "scanned": 0, "discovered": 0, "investigated": 0, "rejected": 0, "shortlisted": 0, "signals_generated": 0}
    return {
        "id": run.id,
        "kind": run.kind,
        "mode": run.mode,
        "cycle_key": run.cycle_key,
        "status": run.status,
        "stage": run.stage,
        "scanned": run.scanned,
        "discovered": run.discovered,
        "investigated": run.investigated,
        "rejected": run.rejected,
        "shortlisted": run.shortlisted,
        "signals_generated": run.signals_generated,
        "stats": run.stats,
        "error": run.error,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "created_at": run.created_at.isoformat() if run.created_at else None,
    }


def _market_overview() -> list[dict]:
    instruments = [
        ("SPY", "S&P 500"),
        ("QQQ", "Nasdaq 100"),
        ("DIA", "Dow Jones"),
        ("IWM", "Russell 2000"),
        ("^VIX", "CBOE Volatility"),
    ]
    out = []
    for symbol, name in instruments:
        try:
            data = yahoo.bars(symbol, "3mo")
            bars = data["bars"]
            if not bars:
                raise ValueError("no bars")
            price = bars[-1]["close"]
            prev = bars[-2]["close"] if len(bars) > 1 else price
            closes = [b["close"] for b in bars[-20:]]
            mean = sum(closes) / len(closes)
            variance = sum((c - mean) ** 2 for c in closes) / max(1, len(closes) - 1)
            vol = (variance ** 0.5 / mean * (252 ** 0.5) * 100) if mean else 0
            out.append(
                {
                    "symbol": symbol,
                    "name": name,
                    "price": round(price, 2),
                    "change_pct": round((price - prev) / prev * 100, 2) if prev else None,
                    "volatility_20d": round(vol, 2),
                    "as_of": bars[-1]["date"],
                    "source_url": data["source_url"],
                    "status": "live",
                }
            )
        except Exception:
            out.append({"symbol": symbol, "name": name, "price": None, "change_pct": None, "volatility_20d": None, "status": "unavailable"})
    return out


def _active_signals(db: Session) -> list[dict]:
    rows = db.execute(
        select(Signal, Company)
        .join(Company, Signal.company_id == Company.id)
        .where(Signal.status.in_(("active", "target_hit")))
        .order_by(Signal.created_at.desc())
        .limit(300)
    ).all()
    seen: set[tuple[int, str]] = set()
    out = []
    for signal, company in rows:
        key = (company.id, signal.action)
        if key in seen:
            continue
        seen.add(key)
        out.append(_signal(signal, company))
    return out


@router.get("/health")
def health(db: Session = Depends(get_db)):
    db.execute(select(1))
    return {
        "status": "ok",
        "app": settings.app_name,
        "environment": settings.environment,
        "paper_mode": settings.paper_mode,
        "database": settings.database_url.split(":")[0],
        "scheduler": scheduler_status(),
        "time": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/config")
def config():
    return {
        "app_name": settings.app_name,
        "tagline": "Discover. Investigate. Decide.",
        "paper_mode": settings.paper_mode,
        "research_mode": settings.research_mode,
        "research_time": f"{settings.research_hour:02d}:{settings.research_minute:02d}",
        "timezone": settings.timezone,
        "max_candidates_per_run": settings.max_candidates_per_run,
        "scheduler": scheduler_status(),
        "providers": provider_status(),
        "email_optional": True,
        "note": PUBLIC_NOTE,
    }


@router.get("/providers")
def providers():
    return {"providers": provider_status()}


@router.get("/dashboard")
def dashboard(db: Session = Depends(get_db)):
    run = latest_run(db)
    signals = _active_signals(db)
    grouped = {k: [] for k in ("BUY", "SELL", "HOLD", "WATCH", "NO TRADE")}
    for signal in signals:
        grouped.setdefault(signal["action"], []).append(signal)

    candidate_rows = []
    if run:
        rows = db.execute(
            select(ResearchCandidate, Company)
            .join(Company, ResearchCandidate.company_id == Company.id)
            .where(ResearchCandidate.run_id == run.id, ResearchCandidate.stage == "researched")
            .order_by(ResearchCandidate.composite_score.desc())
            .limit(8)
        ).all()
        for candidate, company in rows:
            payload = candidate.payload or {}
            candidate_rows.append(
                {
                    "ticker": company.ticker,
                    "name": company.name,
                    "exchange": company.exchange,
                    "decision": candidate.decision,
                    "score": candidate.composite_score,
                    "confidence": (payload.get("rationale") or {}).get("research_confidence"),
                    "price": payload.get("price"),
                    "fair_value": (payload.get("valuation") or {}).get("fair_value"),
                    "margin_of_safety": (payload.get("valuation") or {}).get("margin_of_safety"),
                    "top_evidence": ((payload.get("rationale") or {}).get("bull_case") or [])[:2],
                    "risk_count": len((payload.get("adversarial") or {}).get("risks") or []),
                    "industry": company.sic_description,
                }
            )

    news_rows = db.execute(
        select(NewsArticle, Company)
        .join(Company, NewsArticle.company_id == Company.id)
        .order_by(NewsArticle.created_at.desc())
        .limit(12)
    ).all()
    intelligence = [
        {
            "ticker": company.ticker,
            "name": company.name,
            "title": article.title,
            "publisher": article.publisher,
            "published_at": article.published_at,
            "category": article.category,
            "sentiment": article.sentiment,
            "url": article.url,
        }
        for article, company in news_rows
    ]

    engine_rows = []
    if run:
        engine_rows = [
            {"engine": row.engine, "status": row.status, "progress": row.progress, "message": row.message}
            for row in db.scalars(select(EngineStatusRow).where(EngineStatusRow.run_id == run.id)).all()
        ]

    counts = {
        "companies": db.scalar(select(func.count(Company.id))),
        "signals": db.scalar(select(func.count(Signal.id))),
        "evidence": db.scalar(select(func.count(Evidence.id))),
        "news": db.scalar(select(func.count(NewsArticle.id))),
        "runs": db.scalar(select(func.count(ResearchRun.id))),
    }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "paper_mode": settings.paper_mode,
        "research": _run_payload(run),
        "engine_status": engine_rows,
        "signals": grouped,
        "signal_counts": {k: len(v) for k, v in grouped.items()},
        "candidates": candidate_rows,
        "intelligence": intelligence,
        "market_overview": _market_overview(),
        "counts": counts,
        "scheduler": scheduler_status(),
        "note": PUBLIC_NOTE,
    }


@router.get("/signals")
def list_signals(action: str | None = None, limit: int = Query(50, le=200), db: Session = Depends(get_db)):
    rows = db.execute(
        select(Signal, Company).join(Company, Signal.company_id == Company.id).order_by(Signal.created_at.desc()).limit(limit)
    ).all()
    out = [_signal(signal, company) for signal, company in rows]
    if action:
        out = [s for s in out if s["action"].upper() == action.upper()]
    return {"signals": out, "count": len(out), "note": PUBLIC_NOTE}


@router.get("/signals/{signal_id}")
def get_signal(signal_id: int, db: Session = Depends(get_db)):
    signal = db.get(Signal, signal_id)
    if not signal:
        raise HTTPException(404, "Signal not found")
    company = db.get(Company, signal.company_id)
    history = [
        {
            "checked_at": h.checked_at.isoformat(),
            "price": h.price,
            "return_pct": h.return_pct,
            "mae_pct": h.mae_pct,
            "mfe_pct": h.mfe_pct,
            "outcome": h.outcome,
        }
        for h in db.scalars(select(SignalHistory).where(SignalHistory.signal_id == signal.id).order_by(SignalHistory.checked_at)).all()
    ]
    return {"signal": _signal(signal, company), "history": history, "note": PUBLIC_NOTE}


@router.get("/companies/search")
def search_companies(q: str = Query(..., min_length=1), db: Session = Depends(get_db)):
    pattern = f"%{q.upper()}%"
    rows = db.scalars(
        select(Company).where((Company.ticker.like(pattern)) | (Company.name.ilike(f"%{q}%"))).limit(20)
    ).all()
    return {"companies": [_company(c) for c in rows]}


@router.get("/companies/{ticker}/report")
def company_report(ticker: str, db: Session = Depends(get_db)):
    company = db.scalar(select(Company).where(Company.ticker == ticker.upper()))
    if not company:
        raise HTTPException(404, f"{ticker} has not been discovered yet. Run a research cycle or search the universe.")
    candidate = db.scalar(
        select(ResearchCandidate)
        .where(ResearchCandidate.company_id == company.id, ResearchCandidate.stage == "researched")
        .order_by(ResearchCandidate.id.desc())
    )
    if not candidate:
        return {
            "company": _company(company),
            "status": "not_researched",
            "message": "This company is in the universe but has not completed a research cycle.",
        }
    payload = candidate.payload or {}
    signals = db.execute(
        select(Signal).where(Signal.company_id == company.id).order_by(Signal.created_at.desc()).limit(20)
    ).scalars().all()
    statements = db.scalars(
        select(FinancialStatement).where(FinancialStatement.company_id == company.id).order_by(FinancialStatement.fiscal_year)
    ).all()
    evidence = db.scalars(
        select(Evidence).where(Evidence.company_id == company.id).order_by(Evidence.id.desc()).limit(120)
    ).all()
    community = db.scalars(select(CommunitySource).where(CommunitySource.company_id == company.id)).all()
    news = db.scalars(
        select(NewsArticle).where(NewsArticle.company_id == company.id).order_by(NewsArticle.created_at.desc()).limit(20)
    ).all()
    scenarios = db.scalars(
        select(ValuationScenario).where(ValuationScenario.company_id == company.id).order_by(ValuationScenario.id.desc()).limit(9)
    ).all()
    technical = db.scalar(
        select(TechnicalIndicatorRow).where(TechnicalIndicatorRow.company_id == company.id).order_by(TechnicalIndicatorRow.id.desc())
    )
    thesis = db.scalar(select(Thesis).where(Thesis.company_id == company.id).order_by(Thesis.id.desc()))
    run = db.get(ResearchRun, candidate.run_id)

    return {
        "company": _company(company),
        "status": "ok",
        "generated_at": payload.get("generated_at"),
        "run": _run_payload(run),
        "verdict": {
            "decision": candidate.decision,
            "composite_score": candidate.composite_score,
            "confidence": (payload.get("rationale") or {}).get("research_confidence"),
            "summary": (payload.get("rationale") or {}).get("summary"),
            "scores": {
                "quality": candidate.quality_score,
                "valuation": candidate.valuation_score,
                "technical": candidate.technical_score,
                "catalyst": candidate.catalyst_score,
                "industry": candidate.industry_score,
                "community": candidate.community_score,
                "institutional": candidate.institutional_score,
                "risk": candidate.risk_score,
            },
            "blockers": (payload.get("rationale") or {}).get("blockers", []),
            "coverage_gaps": (payload.get("rationale") or {}).get("coverage_gaps", []),
            "confidence_note": (payload.get("rationale") or {}).get("confidence_note"),
        },
        "trade_plan": _signal(signals[0], company) if signals else None,
        "financial_health": {
            "metrics": payload.get("metrics", {}),
            "narrative": (payload.get("forensics") or {}).get("narrative"),
            "red_flags": (payload.get("forensics") or {}).get("red_flags", []),
            "statements": [
                {
                    "fiscal_year": s.fiscal_year,
                    "form": s.form,
                    "revenue": s.revenue,
                    "gross_profit": s.gross_profit,
                    "operating_income": s.operating_income,
                    "net_income": s.net_income,
                    "eps_diluted": s.eps_diluted,
                    "operating_cash_flow": s.operating_cash_flow,
                    "free_cash_flow": s.free_cash_flow,
                    "total_assets": s.total_assets,
                    "total_liabilities": s.total_liabilities,
                    "equity": s.equity,
                    "source_url": s.source_url,
                    "filed_date": s.filed_date,
                }
                for s in statements
            ],
        },
        "technical": {
            "metrics": payload.get("technical", {}),
            "narrative": (payload.get("forensics") or {}).get("technical_read") or "",
            "as_of": technical.as_of if technical else None,
            "chart": payload.get("chart", []),
        },
        "valuation": payload.get("valuation", {}),
        "valuation_scenarios": [
            {
                "scenario": s.scenario,
                "fair_value": s.fair_value,
                "growth_rate": s.growth_rate,
                "discount_rate": s.discount_rate,
                "terminal_growth": s.terminal_growth,
                "assumptions": s.assumptions,
            }
            for s in scenarios
        ],
        "news": payload.get("news", {}),
        "industry": payload.get("industry", {}),
        "community_atlas": [
            {
                "platform": c.platform,
                "name": c.name,
                "url": c.url,
                "relevance": c.relevance,
                "status": c.status,
                "notes": c.notes,
            }
            for c in community
        ],
        "community_narrative": (payload.get("community") or {}).get("narrative"),
        "institutional": payload.get("institutional", {}),
        "bull_case": (payload.get("rationale") or {}).get("bull_case", []),
        "bear_case": (payload.get("adversarial") or {}).get("bear_case", []),
        "risks": (payload.get("adversarial") or {}).get("risks", []),
        "adversarial_narrative": (payload.get("adversarial") or {}).get("narrative"),
        "evidence": [
            {
                "source_name": e.source_name,
                "source_url": e.source_url,
                "publication_date": e.publication_date,
                "retrieval_date": e.retrieval_date,
                "claim": e.extracted_claim,
                "supporting": e.supporting,
                "status": e.verification_status,
            }
            for e in evidence
        ],
        "research_history": [_signal(s, company) for s in signals],
        "previous_signals": [
            {
                "action": s.action,
                "created_at": s.created_at.isoformat() if s.created_at else None,
                "status": s.status,
                "price_at_signal": s.price_at_signal,
            }
            for s in signals
        ],
        "latest_filings": (payload.get("institutional") or {}).get("events", []),
        "thesis": {
            "summary": thesis.summary if thesis else None,
            "bull": thesis.bull if thesis else [],
            "bear": thesis.bear if thesis else [],
            "invalidation": thesis.invalidation if thesis else "",
        },
        "freshness": payload.get("freshness", {}),
        "note": PUBLIC_NOTE,
    }


@router.get("/runs")
def runs(limit: int = 20, db: Session = Depends(get_db)):
    rows = db.scalars(select(ResearchRun).order_by(ResearchRun.id.desc()).limit(limit)).all()
    return {"runs": [_run_payload(r) for r in rows]}


@router.get("/runs/{run_id}")
def run_detail(run_id: int, db: Session = Depends(get_db)):
    run = db.get(ResearchRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    jobs = db.execute(
        select(ResearchJob, Company).join(Company, ResearchJob.company_id == Company.id).where(ResearchJob.run_id == run.id)
    ).all()
    return {
        "run": _run_payload(run),
        "jobs": [
            {
                "ticker": company.ticker,
                "name": company.name,
                "status": job.status,
                "attempts": job.attempts,
                "error": job.error,
                "checkpoint": job.checkpoint,
            }
            for job, company in jobs
        ],
        "engines": [
            {"engine": e.engine, "status": e.status, "progress": e.progress, "message": e.message}
            for e in db.scalars(select(EngineStatusRow).where(EngineStatusRow.run_id == run.id)).all()
        ],
        "note": PUBLIC_NOTE,
    }


@router.post("/research/run")
def trigger_research(
    mode: str = Query("manual"),
    _: None = Depends(require_admin),
    db: Session = Depends(get_db),
):
    active = db.scalar(select(ResearchRun).where(ResearchRun.status.in_(("queued", "running"))))
    if active:
        raise HTTPException(409, f"Research run {active.id} is already {active.status}.")
    run = create_run(db, kind="manual", mode=mode)
    start_run_async(run.id)
    return {"run": _run_payload(run), "started": True}


@router.post("/runs/{run_id}/resume")
def resume_run(run_id: int, _: None = Depends(require_admin), db: Session = Depends(get_db)):
    run = db.get(ResearchRun, run_id)
    if not run:
        raise HTTPException(404, "Run not found")
    if run.status == "running":
        raise HTTPException(409, "Run is already executing")
    jobs = db.scalars(select(ResearchJob).where(ResearchJob.run_id == run.id, ResearchJob.status == "failed")).all()
    for job in jobs:
        job.status = "queued"
        job.error = ""
    db.commit()
    start_run_async(run.id, resume=True)
    return {"resumed": True, "run_id": run.id, "requeued_jobs": len(jobs)}


@router.get("/performance")
def performance(db: Session = Depends(get_db)):
    return performance_summary(db)


@router.post("/performance/update")
def performance_update(_: None = Depends(require_admin), db: Session = Depends(get_db)):
    return update_all_signals(db)


@router.get("/backtest/portfolio")
def backtest_portfolio(
    limit: int = Query(25, ge=3, le=60),
    source: str = Query("signals"),
    range: str = Query("3y"),
    db: Session = Depends(get_db),
):
    """Equal-weight portfolio backtest of the trend rule across the app's universe."""
    return run_portfolio_backtest(db, limit=limit, source=source, range_=range)


@router.get("/backtest/{ticker}")
def backtest(ticker: str, db: Session = Depends(get_db)):
    company = db.scalar(select(Company).where(Company.ticker == ticker.upper()))
    if not company:
        raise HTTPException(404, "Company not found; run discovery first.")
    result = run_backtest(db, company)
    return {"ticker": ticker.upper(), **result}


@router.get("/notifications")
def notifications(limit: int = 20, db: Session = Depends(get_db)):
    rows = db.scalars(select(Notification).order_by(Notification.id.desc()).limit(limit)).all()
    return {
        "notifications": [
            {
                "id": n.id,
                "title": n.title,
                "body": n.body,
                "status": n.status,
                "created_at": n.created_at.isoformat(),
                "sent_at": n.sent_at.isoformat() if n.sent_at else None,
            }
            for n in rows
        ]
    }


@router.post("/devices")
def register_device(payload: dict, db: Session = Depends(get_db)):
    token = (payload or {}).get("fcm_token", "").strip()
    if len(token) < 20:
        raise HTTPException(400, "A valid FCM registration token is required.")
    device = db.scalar(select(Device).where(Device.fcm_token == token))
    if device:
        device.last_seen = datetime.now(timezone.utc)
    else:
        db.add(Device(fcm_token=token, platform=payload.get("platform", "android"), app_version=payload.get("app_version", "")))
    db.commit()
    return {"registered": True, "fcm_configured": bool(settings.fcm_credentials_path)}


# --------------------------------------------------------------------- admin
@admin_router.get("/overview")
def admin_overview(_: None = Depends(require_admin), db: Session = Depends(get_db)):
    run = latest_run(db)
    failed_jobs = db.scalars(select(ResearchJob).where(ResearchJob.status == "failed").order_by(ResearchJob.id.desc()).limit(20)).all()
    notifications = db.execute(select(Notification.status, func.count(Notification.id)).group_by(Notification.status)).all()
    return {
        "run": _run_payload(run),
        "failed_jobs": [
            {"id": j.id, "run_id": j.run_id, "company_id": j.company_id, "error": j.error, "attempts": j.attempts}
            for j in failed_jobs
        ],
        "scheduler": scheduler_status(),
        "providers": provider_status(),
        "notifications": {status: count for status, count in notifications},
        "counts": {
            "companies": db.scalar(select(func.count(Company.id))),
            "signals": db.scalar(select(func.count(Signal.id))),
            "evidence": db.scalar(select(func.count(Evidence.id))),
            "research_runs": db.scalar(select(func.count(ResearchRun.id))),
            "devices": db.scalar(select(func.count(Device.id))),
        },
        "logs": [
            {"level": l.level, "source": l.source, "message": l.message, "created_at": l.created_at.isoformat()}
            for l in db.scalars(select(JobLog).order_by(JobLog.id.desc()).limit(30)).all()
        ],
    }


@admin_router.get("/logs")
def admin_logs(limit: int = 100, _: None = Depends(require_admin), db: Session = Depends(get_db)):
    logs = db.scalars(select(JobLog).order_by(JobLog.id.desc()).limit(limit)).all()
    return {"logs": [{"level": l.level, "source": l.source, "message": l.message, "meta": l.meta, "created_at": l.created_at.isoformat()} for l in logs]}


@admin_router.get("/export")
def admin_export(table: str = Query("signals"), _: None = Depends(require_admin), db: Session = Depends(get_db)):
    if table == "signals":
        rows = db.execute(select(Signal, Company).join(Company, Signal.company_id == Company.id)).all()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["signal_id", "ticker", "name", "action", "confidence", "price", "entry_low", "entry_high", "stop", "target1", "target2", "target3", "risk_reward", "data_timestamp", "created_at", "status"])
        for signal, company in rows:
            writer.writerow([signal.id, company.ticker, company.name, signal.action, signal.confidence, signal.price_at_signal, signal.entry_low, signal.entry_high, signal.stop_loss, signal.target1, signal.target2, signal.target3, signal.risk_reward, signal.data_timestamp, signal.created_at.isoformat() if signal.created_at else "", signal.status])
        return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=stockpilot_signals.csv"})
    if table == "evidence":
        rows = db.execute(select(Evidence, Company).join(Company, Evidence.company_id == Company.id)).all()
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["evidence_id", "ticker", "source", "url", "publication_date", "retrieval_date", "claim", "verification_status"])
        for ev, company in rows:
            writer.writerow([ev.id, company.ticker, ev.source_name, ev.source_url, ev.publication_date, ev.retrieval_date, ev.extracted_claim, ev.verification_status])
        return Response(buf.getvalue(), media_type="text/csv", headers={"Content-Disposition": "attachment; filename=stockpilot_evidence.csv"})
    raise HTTPException(400, "Unsupported table. Use signals or evidence.")


@admin_router.get("/settings")
def get_settings_admin(_: None = Depends(require_admin), db: Session = Depends(get_db)):
    settings_row = db.get(AppSetting, "research")
    return {
        "env": {
            "research_mode": settings.research_mode,
            "research_hour": settings.research_hour,
            "research_minute": settings.research_minute,
            "timezone": settings.timezone,
            "max_candidates_per_run": settings.max_candidates_per_run,
            "paper_mode": settings.paper_mode,
        },
        "saved": settings_row.value if settings_row else {},
        "note": "Saved overrides apply after restart. Environment variables remain the source of truth.",
    }


@admin_router.post("/settings")
def save_settings(payload: dict, _: None = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(AppSetting, "research")
    if not row:
        row = AppSetting(key="research", value={})
        db.add(row)
    row.value = {**(row.value or {}), **payload, "updated_by_admin": True}
    db.commit()
    return {"saved": row.value, "restart_required": True}


@admin_router.get("/providers")
def admin_providers(_: None = Depends(require_admin), db: Session = Depends(get_db)):
    for provider in provider_status():
        existing = db.scalar(select(ProviderConfig).where(ProviderConfig.name == provider["name"]))
        if existing:
            existing.status = provider["status"]
            existing.enabled = provider["configured"]
            existing.notes = provider["notes"]
            existing.quota_note = provider["quota_note"]
            existing.last_checked = datetime.now(timezone.utc)
        else:
            db.add(
                ProviderConfig(
                    name=provider["name"],
                    category=provider["category"],
                    enabled=provider["configured"],
                    status=provider["status"],
                    requires_key=provider["requires_key"],
                    api_key_env=provider["api_key_env"],
                    base_url=provider["base_url"],
                    notes=provider["notes"],
                    quota_note=provider["quota_note"],
                    last_checked=datetime.now(timezone.utc),
                )
            )
    db.commit()
    return {"providers": provider_status()}


ADMIN_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>StockPilot AI Admin</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{background:#07090d;color:#e6edf3;font-family:ui-sans-serif,system-ui;margin:0;padding:24px}
h1{font-weight:600;letter-spacing:.5px} .muted{color:#8b98a5} .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:16px}
.card{background:#0e141c;border:1px solid #1c2836;border-radius:14px;padding:16px}
button{background:#00d4aa;color:#04120e;border:0;border-radius:8px;padding:9px 14px;font-weight:600;cursor:pointer;margin:4px 4px 4px 0}
button.alt{background:#16222f;color:#dbe7f3;border:1px solid #26364a}
pre{white-space:pre-wrap;font-size:12px;color:#9fb3c8} .k{font-size:26px;color:#00e0b8}
input{background:#0b1118;border:1px solid #223044;color:#e6edf3;border-radius:8px;padding:8px;width:260px}
</style></head><body>
<h1>STOCKPILOT <span style="color:#00e0b8">AI</span> — Administration</h1>
<p class="muted">Server-side research, jobs, providers and notifications.</p>
<p><input id="key" placeholder="Admin API key" type="password"> <button onclick="load()">Connect</button></p>
<div class="grid" id="stats"></div>
<div class="card" style="margin-top:16px"><button onclick="act('/api/research/run?mode=manual','POST')">Run deep research now</button>
<button class="alt" onclick="act('/api/performance/update','POST')">Update signal performance</button>
<button class="alt" onclick="load()">Refresh</button></div>
<div class="card" style="margin-top:16px"><h3>Recent activity</h3><pre id="logs">Connect to load.</pre></div>
<script>
const el=id=>document.getElementById(id);
async function req(p,m='GET'){const r=await fetch(p,{method:m,headers:{'X-Admin-Key':el('key').value}});const t=await r.text();try{return JSON.parse(t)}catch(e){return {raw:t}}}
async function act(p,m){const d=await req(p,m);alert(JSON.stringify(d).slice(0,900));setTimeout(load,800)}
async function load(){const d=await req('/api/admin/overview');if(!d.counts){el('logs').textContent=JSON.stringify(d).slice(0,500);return}
el('stats').innerHTML=Object.entries(d.counts).map(([k,v])=>`<div class="card"><div class="muted">${k}</div><div class="k">${v}</div></div>`).join('')
+`<div class="card"><div class="muted">scheduler</div><div class="k" style="color:${d.scheduler.running?'#00e0b8':'#ff6b6b'}">${d.scheduler.running?'RUNNING':'STOPPED'}</div><div class="muted">${d.scheduler.mode||''}</div></div>`;
el('logs').textContent=JSON.stringify(d, null, 2);}
</script></body></html>"""
