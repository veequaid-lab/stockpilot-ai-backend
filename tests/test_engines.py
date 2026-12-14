"""Deterministic unit tests for the research engines (no network required)."""
from __future__ import annotations

from app.engines import adversarial, forensics, signal_engine, valuation


def _series(values: dict[int, float]) -> dict[str, dict[int, dict]]:
    return {
        "revenue": {y: {"value": v, "end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "form": "10-K"} for y, v in values.items()},
        "net_income": {y: {"value": v * 0.12, "end": f"{y}-12-31", "filed": f"{y + 1}-02-01", "form": "10-K"} for y, v in values.items()},
    }


def test_financial_forensics_scores_improving_business():
    series = _series({2022: 1000.0, 2023: 1200.0, 2024: 1500.0})
    series["ocf"] = {2024: {"value": 220.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    series["capex"] = {2024: {"value": 40.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    series["equity"] = {2024: {"value": 900.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    series["assets"] = {2024: {"value": 1400.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    series["liabilities"] = {2024: {"value": 500.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    series["shares"] = {2024: {"value": 100.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    years = forensics.build_financial_years(series)
    result = forensics.analyse({"name": "Test Co", "ticker": "TST", "cik": "0000000001"}, years, "https://data.sec.gov/x")
    assert result["status"] == "ok"
    assert result["metrics"]["revenue_growth_yoy"] > 0.2
    assert result["metrics"]["free_cash_flow"] == 180.0
    assert result["score"] > 50
    assert any(e["source_name"].startswith("SEC") for e in result["evidence"])


def test_financial_forensics_flags_negative_equity():
    series = _series({2023: 500.0, 2024: 400.0})
    series["equity"] = {2024: {"value": -50.0, "end": "2024-12-31", "filed": "2025-02-01", "form": "10-K"}}
    years = forensics.build_financial_years(series)
    result = forensics.analyse({"name": "Bad Co", "ticker": "BAD", "cik": "0000000002"}, years, "https://data.sec.gov/x")
    assert any(flag["flag"] == "negative_equity" for flag in result["red_flags"])
    assert result["score"] < 50


def test_forensics_returns_insufficient_without_two_years():
    result = forensics.analyse({"name": "New Co", "ticker": "NEW", "cik": "1"}, [], "https://data.sec.gov/x")
    assert result["status"] == "insufficient_data"
    assert result["score"] is None
    assert result["evidence"] == []


def test_valuation_dcf_is_reproducible_and_monotonic():
    fcf = 100.0
    ev_a, _ = valuation.dcf(fcf, 0.10, 0.10, 0.025, 10)
    ev_b, _ = valuation.dcf(fcf, 0.10, 0.10, 0.025, 10)
    ev_bull, _ = valuation.dcf(fcf, 0.15, 0.10, 0.025, 10)
    assert ev_a == ev_b
    assert ev_bull > ev_a


def test_signal_engine_veto_forces_no_trade():
    engines = {
        "forensics": {"status": "ok", "score": 95, "metrics": {}},
        "valuation": {"status": "ok", "score": 95, "fair_value": 200},
        "technical": {"status": "ok", "score": 95, "metrics": {"atr": 2, "support": 90, "resistance": 110}},
        "community": {"status": "ok", "score": 90},
        "news": {"status": "ok", "score": 90},
        "industry": {"status": "ok", "score": 90},
        "institutional": {"status": "ok", "score": 90},
        "adversarial": {"status": "ok", "score": 5, "veto": True, "veto_reasons": ["restatement"], "risks": [], "bear_case": []},
    }
    decision = signal_engine.decide(
        {"ticker": "TST", "name": "Test"},
        100.0,
        engines,
        {"price_stale": False, "price_age_days": 0},
    )
    assert decision["action"] == "NO TRADE"
    assert any("veto" in b for b in decision["rationale"]["blockers"])


def test_signal_engine_buy_has_risk_reward_and_plan():
    engines = {
        "forensics": {"status": "ok", "score": 95, "metrics": {"revenue_growth_yoy": 0.2, "net_income": 10, "net_margin": 0.2, "free_cash_flow": 50}},
        "valuation": {"status": "ok", "score": 95, "fair_value": 150, "comps": {"peer_count": 4}},
        "technical": {"status": "ok", "score": 95, "metrics": {"atr": 2.0, "support": 92, "resistance": 108}},
        "community": {"status": "ok", "score": 80},
        "news": {"status": "ok", "score": 80},
        "industry": {"status": "ok", "score": 80},
        "institutional": {"status": "ok", "score": 80},
        "adversarial": {"status": "ok", "score": 80, "veto": False, "risks": [], "bear_case": []},
    }
    decision = signal_engine.decide(
        {"ticker": "TST", "name": "Test"},
        100.0,
        engines,
        {"price_stale": False, "price_age_days": 0},
    )
    assert decision["action"] == "BUY"
    plan = decision["plan"]
    assert plan["stop_loss"] < 100 < plan["target1"]
    assert plan["risk_reward"] >= 1.5
    assert plan["invalidation"]
    assert decision["confidence"] <= decision["composite_score"]


def test_data_freshness_blocks_stale_price():
    engines = {
        "forensics": {"status": "ok", "score": 95, "metrics": {}},
        "valuation": {"status": "ok", "score": 95},
        "technical": {"status": "ok", "score": 95, "metrics": {"atr": 2, "support": 9, "resistance": 11}},
        "community": {"status": "ok", "score": 90},
        "news": {"status": "ok", "score": 90},
        "industry": {"status": "ok", "score": 90},
        "institutional": {"status": "ok", "score": 90},
        "adversarial": {"status": "ok", "score": 90, "veto": False, "risks": [], "bear_case": []},
    }
    decision = signal_engine.decide({"ticker": "TST", "name": "Test"}, 10.0, engines, {"price_stale": True, "price_age_days": 40})
    assert decision["action"] == "NO TRADE"


def test_adversarial_can_veto_on_legal_news():
    news = {"articles": [{"title": "Company faces SEC investigation into accounting", "sentiment": "negative", "category": "regulatory", "url": "https://example.com", "publisher": "Test"}]}
    result = adversarial.analyse({}, {"red_flags": [], "metrics": {}}, {"status": "ok", "margin_of_safety": 0.2}, {"status": "ok", "metrics": {}}, news, {"status": "ok", "events": []}, 100.0)
    assert result["veto"] is True
    assert result["risk_score"] >= 85
