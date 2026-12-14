"""API contract tests. Uses an isolated SQLite file and disables the scheduler."""
from __future__ import annotations

import os

os.environ["STOCKPILOT_DATABASE_URL"] = "sqlite:///./test_api.db"
os.environ["STOCKPILOT_SCHEDULER_ENABLED"] = "false"
os.environ["STOCKPILOT_ADMIN_API_KEY"] = "test-admin-key"

import pytest
from fastapi.testclient import TestClient

from app.main import app


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["paper_mode"] is True
    assert body["scheduler"]["running"] is False


def test_config_lists_real_providers(client):
    body = client.get("/api/config").json()
    names = [p["name"] for p in body["providers"]]
    assert "SEC EDGAR" in names
    assert "Yahoo Finance chart" in names
    assert body["tagline"] == "Discover. Investigate. Decide."


def test_dashboard_contract(client):
    response = client.get("/api/dashboard")
    assert response.status_code == 200
    body = response.json()
    for key in ("research", "signals", "candidates", "intelligence", "market_overview", "counts", "engine_status"):
        assert key in body
    assert "BUY" in body["signals"]


def test_admin_endpoints_require_key(client):
    assert client.get("/api/admin/overview").status_code == 401
    assert client.get("/api/admin/overview", headers={"X-Admin-Key": "wrong"}).status_code == 401
    response = client.get("/api/admin/overview", headers={"X-Admin-Key": "test-admin-key"})
    assert response.status_code == 200
    assert "counts" in response.json()


def test_unknown_company_is_404_not_fake_data(client):
    response = client.get("/api/companies/ZZZZ/report")
    assert response.status_code == 404
    assert "discovered" in response.json()["detail"].lower()


def test_signal_list_and_performance(client):
    assert client.get("/api/signals").status_code == 200
    body = client.get("/api/performance").json()
    assert "validation_status" in body
    assert "calibration_note" in body


def test_company_search(client):
    response = client.get("/api/companies/search?q=AA")
    assert response.status_code == 200
    assert isinstance(response.json()["companies"], list)


def test_provider_status_is_honest(client):
    providers = client.get("/api/providers").json()["providers"]
    fcm = next(p for p in providers if "Firebase" in p["name"])
    assert fcm["configured"] is False
    assert fcm["status"] == "not_configured"
