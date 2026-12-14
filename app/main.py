"""StockPilot AI backend application."""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy import select

from .api import ADMIN_HTML, admin_router, router
from .config import get_settings
from .db import SessionLocal, init_db
from .models import AppSetting, ProviderConfig
from .providers.registry import provider_status
from .services.scheduler import start_scheduler, stop_scheduler

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("stockpilot")
settings = get_settings()


def _seed(db) -> None:
    row = db.get(AppSetting, "research")
    if not row:
        # Empty by default: environment variables are the source of truth until
        # an administrator explicitly saves an override.
        db.add(AppSetting(key="research", value={}))
    if not db.scalar(select(ProviderConfig).limit(1)):
        for provider in provider_status():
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
                )
            )
    db.commit()


def _apply_saved_overrides() -> None:
    db = SessionLocal()
    try:
        row = db.get(AppSetting, "research")
        if not row or not row.value or not row.value.get("updated_by_admin"):
            return
        for key, attr in (("mode", "research_mode"), ("hour", "research_hour"), ("minute", "research_minute"), ("timezone", "timezone"), ("max_candidates_per_run", "max_candidates_per_run")):
            if key in row.value:
                try:
                    setattr(settings, attr, type(getattr(settings, attr))(row.value[key]))
                except (TypeError, ValueError):
                    log.warning("Ignoring invalid saved setting %s=%r", key, row.value[key])
    finally:
        db.close()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        _seed(db)
    finally:
        db.close()
    _apply_saved_overrides()
    start_scheduler()
    log.info("StockPilot AI backend ready (paper_mode=%s)", settings.paper_mode)
    yield
    stop_scheduler()


app = FastAPI(
    title="StockPilot AI",
    description="Automated investment intelligence. Discover. Investigate. Decide.",
    version="1.0.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",")] if settings.cors_origins != "*" else ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
app.include_router(admin_router)


@app.exception_handler(Exception)
async def unhandled_exception(request: Request, exc: Exception):
    log.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error", "path": request.url.path})


@app.get("/", include_in_schema=False)
def root():
    return {
        "app": "StockPilot AI",
        "tagline": "Discover. Investigate. Decide.",
        "docs": "/docs",
        "admin": "/admin",
        "paper_mode": settings.paper_mode,
    }


@app.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_page():
    return ADMIN_HTML
