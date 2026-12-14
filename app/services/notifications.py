"""Push notifications via Firebase Cloud Messaging HTTP v1.

Delivery is attempted only when a service-account JSON is configured. Without
credentials, notifications are still recorded with an explicit status so no
fake delivery is implied.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Company, Device, Notification, ResearchRun, Signal

log = logging.getLogger("stockpilot.notifications")
settings = get_settings()

_fcm_token_cache: dict[str, tuple[str, float]] = {}


def _access_token() -> str | None:
    if not settings.fcm_credentials_path:
        return None
    try:
        from google.auth.transport.requests import Request
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_file(
            settings.fcm_credentials_path,
            scopes=["https://www.googleapis.com/auth/firebase.messaging"],
        )
        creds.refresh(Request())
        return creds.token
    except Exception as exc:  # missing library or bad key
        log.warning("FCM credentials unusable: %s", exc)
        return None


def _send_fcm(tokens: list[str], title: str, body: str, data: dict) -> tuple[str, list[str]]:
    project = settings.fcm_project_id
    token = _access_token()
    if not token or not project:
        return "queued_no_fcm", []
    sent_ids: list[str] = []
    failures = 0
    url = f"https://fcm.googleapis.com/v1/projects/{project}/messages:send"
    for device_token in tokens:
        payload = {
            "message": {
                "token": device_token,
                "notification": {"title": title, "body": body},
                "data": {k: str(v) for k, v in data.items()},
                "android": {"priority": "high", "notification": {"channel_id": "stockpilot_signals"}},
            }
        }
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.post(url, json=payload, headers={"Authorization": f"Bearer {token}"})
            if resp.status_code == 200:
                sent_ids.append(resp.json().get("name", "ok"))
            else:
                failures += 1
                log.warning("FCM rejected a message: %s", resp.text[:300])
        except httpx.HTTPError as exc:
            failures += 1
            log.warning("FCM request failed: %s", exc)
    if sent_ids and not failures:
        return "sent", sent_ids
    if sent_ids:
        return "partially_sent", sent_ids
    return "failed", []


def notify_signal(db: Session, signal: Signal, company: Company, run: ResearchRun) -> Notification | None:
    if signal.action not in ("BUY", "SELL"):
        return None
    if signal.action == "BUY":
        title = "STOCKPILOT AI — BUY CANDIDATE"
        body = (
            f"{company.name} ({company.ticker}, {company.exchange})\n"
            f"Entry: ${signal.entry_low or 0:.2f}–${signal.entry_high or 0:.2f}\n"
            f"Stop: ${signal.stop_loss or 0:.2f} | Targets: ${signal.target1 or 0:.2f} / ${signal.target2 or 0:.2f}"
            + (f" / ${signal.target3:.2f}" if signal.target3 else "")
            + f"\nRisk/reward: {signal.risk_reward or 0:.1f}:1\n"
            f"Reason: {signal.rationale.get('summary', '')[:160]}\n"
            f"Research date: {signal.data_timestamp}"
        )
    else:
        title = "STOCKPILOT AI — SELL / EXIT"
        body = (
            f"{company.name} ({company.ticker})\n"
            f"Exit the existing long position; this is not a short recommendation.\n"
            f"Reason: {signal.rationale.get('exit_reason', signal.rationale.get('summary', ''))[:200]}\n"
            f"Data timestamp: {signal.data_timestamp}"
        )

    # Duplicate-alert suppression: one actionable alert per company/action per 20h.
    recent = db.scalar(
        select(Notification).where(
            Notification.created_at >= datetime.now(timezone.utc) - timedelta(hours=20),
            Notification.data["ticker"].as_string() == company.ticker,
            Notification.data["action"].as_string() == signal.action,
        )
    )
    if recent:
        return None

    tokens = [d.fcm_token for d in db.scalars(select(Device)).all()]
    status, message_ids = _send_fcm(tokens, title, body, {"type": "signal", "signal_id": signal.id, "ticker": company.ticker})
    notification = Notification(
        signal_id=signal.id,
        title=title,
        body=body,
        data={"signal_id": signal.id, "ticker": company.ticker, "action": signal.action, "run_id": run.id},
        status=status,
        fcm_message_id=",".join(message_ids)[:255],
        sent_at=datetime.now(timezone.utc) if status in ("sent", "partially_sent") else None,
    )
    db.add(notification)
    db.commit()
    return notification


def notify_cycle_complete(db: Session, run: ResearchRun) -> Notification | None:
    title = "STOCKPILOT AI — RESEARCH CYCLE COMPLETE"
    body = (
        f"Cycle {run.cycle_key} finished. {run.scanned} securities scanned, {run.investigated} investigated, "
        f"{run.shortlisted} shortlisted, {run.signals_generated} signals generated."
    )
    tokens = [d.fcm_token for d in db.scalars(select(Device)).all()]
    status, message_ids = _send_fcm(tokens, title, body, {"type": "cycle", "run_id": run.id})
    notification = Notification(
        title=title,
        body=body,
        data={"run_id": run.id, "type": "cycle"},
        status=status,
        fcm_message_id=",".join(message_ids)[:255],
        sent_at=datetime.now(timezone.utc) if status in ("sent", "partially_sent") else None,
    )
    db.add(notification)
    db.commit()
    return notification
