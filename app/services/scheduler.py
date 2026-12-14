"""Persistent server-side research scheduler.

Runs independently of the Android app. APScheduler jobs are stored in the
database, so the schedule survives server restarts. Each cycle has a unique
cycle_key, which prevents duplicate jobs.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlalchemy import select

from ..config import get_settings
from ..db import SessionLocal, engine
from ..models import ResearchRun
from .research import create_run, run_research, startup_recovery

log = logging.getLogger("stockpilot.scheduler")
settings = get_settings()

_scheduler: BackgroundScheduler | None = None


def _execute_cycle(mode: str, slot: str) -> None:
    db = SessionLocal()
    try:
        cycle_key = f"{mode}-{slot}-{datetime.now(timezone.utc).strftime('%Y-%m-%d')}"
        existing = db.scalar(select(ResearchRun).where(ResearchRun.cycle_key == cycle_key))
        if existing and existing.status in ("running", "completed", "queued"):
            log.info("Cycle %s already exists (%s); skipping duplicate.", cycle_key, existing.status)
            return
        run = create_run(db, kind="scheduled", mode=mode, cycle_key=cycle_key)
        log.info("Starting scheduled cycle %s", cycle_key)
        run_research(run.id)
    except Exception:
        log.exception("Scheduled cycle failed")
    finally:
        db.close()


def _monday_cycle() -> None:
    _execute_cycle("three_cycle", "mon")


def _wednesday_cycle() -> None:
    _execute_cycle("three_cycle", "wed")


def _friday_cycle() -> None:
    _execute_cycle("three_cycle", "fri")


def _weekly() -> None:
    _execute_cycle("weekly", "weekly")


def _daily_performance() -> None:
    from .performance import update_all_signals

    db = SessionLocal()
    try:
        update_all_signals(db)
    finally:
        db.close()


def start_scheduler() -> BackgroundScheduler | None:
    global _scheduler
    if _scheduler and _scheduler.running:
        return _scheduler
    if not settings.scheduler_enabled:
        log.info("Scheduler disabled via STOCKPILOT_SCHEDULER_ENABLED=false")
        return None

    jobstores = {"default": SQLAlchemyJobStore(engine=engine)}
    scheduler = BackgroundScheduler(jobstores=jobstores, timezone=settings.timezone)
    common = {"coalesce": True, "max_instances": 1, "misfire_grace_time": 7200, "replace_existing": True}

    if settings.research_mode == "three_cycle":
        for day, func, label in (
            ("mon", _monday_cycle, "Monday broad discovery"),
            ("wed", _wednesday_cycle, "Wednesday deep update"),
            ("fri", _friday_cycle, "Friday reassessment and shortlist"),
        ):
            scheduler.add_job(
                func,
                CronTrigger(day_of_week=day, hour=settings.research_hour, minute=settings.research_minute, timezone=settings.timezone),
                id=f"stockpilot_cycle_{day}",
                name=f"StockPilot {label}",
                **common,
            )
    else:
        scheduler.add_job(
            _weekly,
            CronTrigger(day_of_week=settings.weekly_day, hour=settings.research_hour, minute=settings.research_minute, timezone=settings.timezone),
            id="stockpilot_weekly",
            name="StockPilot weekly research",
            **common,
        )

    scheduler.add_job(
        _daily_performance,
        CronTrigger(hour=22, minute=15, timezone=settings.timezone),
        id="stockpilot_performance",
        name="Signal performance tracking",
        **common,
    )
    scheduler.start()
    _scheduler = scheduler
    log.info("Scheduler started in %s mode at %02d:%02d %s", settings.research_mode, settings.research_hour, settings.research_minute, settings.timezone)

    db = SessionLocal()
    try:
        recovered = startup_recovery(db)
        if recovered:
            log.warning("Marked %s interrupted run(s) for resume.", recovered)
    finally:
        db.close()
    return scheduler


def stop_scheduler() -> None:
    global _scheduler
    if _scheduler and _scheduler.running:
        _scheduler.shutdown(wait=False)
        _scheduler = None


def scheduler_status() -> dict:
    if not _scheduler or not _scheduler.running:
        return {"running": False, "mode": settings.research_mode, "jobs": []}
    jobs = [
        {
            "id": job.id,
            "name": job.name,
            "next_run": job.next_run_time.isoformat() if job.next_run_time else None,
            "trigger": str(job.trigger),
        }
        for job in _scheduler.get_jobs()
    ]
    return {
        "running": True,
        "mode": settings.research_mode,
        "timezone": settings.timezone,
        "time": f"{settings.research_hour:02d}:{settings.research_minute:02d}",
        "jobs": jobs,
    }
