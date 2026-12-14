"""Provider registry and replaceable market-data adapters.

SEC EDGAR, Yahoo chart and publisher RSS are active without keys. The
commercial adapters are implemented behind the same interface and report
`not_configured` until their keys are supplied server-side.
"""
from __future__ import annotations

import httpx

from ..config import get_settings
from .community import CommunityProvider
from .news import NewsProvider
from .sec import SECProvider
from .yahoo import YahooProvider

settings = get_settings()

sec = SECProvider()
yahoo = YahooProvider()
news = NewsProvider()
community = CommunityProvider()


class CommercialAdapter:
    """Minimal quote adapter shape shared by the commercial market-data providers."""

    name = "base"
    env_key = ""
    base_url = ""
    quota_note = ""

    @property
    def configured(self) -> bool:
        return bool(getattr(settings, self.env_key.lower(), ""))

    def quote(self, symbol: str) -> dict | None:  # pragma: no cover - optional path
        return None

    def status(self) -> dict:
        return {
            "name": self.name,
            "category": "market_data",
            "configured": self.configured,
            "status": "configured" if self.configured else "not_configured",
            "requires_key": True,
            "api_key_env": self.env_key,
            "base_url": self.base_url,
            "quota_note": self.quota_note,
            "notes": "Adapter implemented; supply the server-side environment variable to activate.",
        }


class FMPAdapter(CommercialAdapter):
    name = "financial_modeling_prep"
    env_key = "FMP_API_KEY"
    base_url = "https://financialmodelingprep.com/api/v3"
    quota_note = "Free tier is limited and generally not licensed for public redistribution; verify terms."

    def quote(self, symbol: str) -> dict | None:
        if not self.configured:
            return None
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.get(
                    f"{self.base_url}/quote-short/{symbol}", params={"apikey": settings.fmp_api_key}
                )
            data = resp.json()
            if not data:
                return None
            row = data[0]
            return {"symbol": symbol, "price": row.get("price"), "volume": row.get("volume"), "source": self.name}
        except (httpx.HTTPError, ValueError, IndexError):
            return None


class TwelveDataAdapter(CommercialAdapter):
    name = "twelve_data"
    env_key = "TWELVE_DATA_API_KEY"
    base_url = "https://api.twelvedata.com"
    quota_note = "Free tier has per-minute and daily caps; confirm display rights."

    def quote(self, symbol: str) -> dict | None:
        if not self.configured:
            return None
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.get(
                    f"{self.base_url}/quote",
                    params={"symbol": symbol, "apikey": settings.twelve_data_api_key},
                )
            row = resp.json()
            if not row.get("close"):
                return None
            return {"symbol": symbol, "price": float(row["close"]), "volume": row.get("volume"), "source": self.name}
        except (httpx.HTTPError, ValueError, KeyError):
            return None


class AlphaVantageAdapter(CommercialAdapter):
    name = "alpha_vantage"
    env_key = "ALPHA_VANTAGE_API_KEY"
    base_url = "https://www.alphavantage.co"
    quota_note = "Free tier is 25 requests/day; not suitable for public redistribution."

    def quote(self, symbol: str) -> dict | None:
        if not self.configured:
            return None
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.get(
                    f"{self.base_url}/query",
                    params={"function": "GLOBAL_QUOTE", "symbol": symbol, "apikey": settings.alpha_vantage_api_key},
                )
            row = resp.json().get("Global Quote", {})
            if not row.get("05. price"):
                return None
            return {"symbol": symbol, "price": float(row["05. price"]), "volume": row.get("06. volume"), "source": self.name}
        except (httpx.HTTPError, ValueError, KeyError):
            return None


class MassiveAdapter(CommercialAdapter):
    name = "massive"
    env_key = "MASSIVE_API_KEY"
    base_url = "https://api.massive.app"
    quota_note = "Requires a paid plan for redistribution; verify licensing."

    def quote(self, symbol: str) -> dict | None:
        if not self.configured:
            return None
        try:
            with httpx.Client(timeout=20) as client:
                resp = client.get(
                    f"{self.base_url}/v1/quote/{symbol}",
                    headers={"Authorization": f"Bearer {settings.massive_api_key}"},
                )
            row = resp.json()
            if not row.get("price"):
                return None
            return {"symbol": symbol, "price": row["price"], "source": self.name}
        except (httpx.HTTPError, ValueError, KeyError):
            return None


ADAPTERS: list[CommercialAdapter] = [FMPAdapter(), TwelveDataAdapter(), AlphaVantageAdapter(), MassiveAdapter()]


def provider_status() -> list[dict]:
    status = [
        {
            "name": "SEC EDGAR",
            "category": "filings",
            "configured": True,
            "status": "active",
            "requires_key": False,
            "api_key_env": "STOCKPILOT_SEC_USER_AGENT",
            "base_url": "https://data.sec.gov",
            "quota_note": "Fair-access limit 10 requests/second; declared User-Agent required.",
            "notes": "Primary source for financial statements, XBRL facts and filings.",
        },
        {
            "name": "Yahoo Finance chart",
            "category": "market_data",
            "configured": True,
            "status": "active",
            "requires_key": False,
            "api_key_env": "",
            "base_url": "https://query1.finance.yahoo.com",
            "quota_note": "Unofficial public endpoint, rate-limited. Replace with a licensed feed for production distribution.",
            "notes": "Daily OHLCV used for technical analysis and signal performance tracking.",
        },
        {
            "name": "Publisher RSS / Google News index",
            "category": "news",
            "configured": True,
            "status": "active",
            "requires_key": False,
            "api_key_env": "",
            "base_url": "https://news.google.com/rss",
            "quota_note": "Headlines and links only; article bodies are not scraped.",
            "notes": "Real publisher headlines, publication timestamps and outbound links.",
        },
    ]
    status.extend(a.status() for a in ADAPTERS)
    status.append(
        {
            "name": "Firebase Cloud Messaging",
            "category": "notifications",
            "configured": bool(settings.fcm_credentials_path),
            "status": "configured" if settings.fcm_credentials_path else "not_configured",
            "requires_key": True,
            "api_key_env": "STOCKPILOT_FCM_CREDENTIALS_PATH",
            "base_url": "https://fcm.googleapis.com",
            "quota_note": "Requires a Firebase project service account with FCM enabled.",
            "notes": "Push delivery is attempted only when a service account is configured.",
        }
    )
    for platform, state in community.status().items():
        status.append(
            {
                "name": platform.capitalize(),
                "category": "community",
                "configured": state == "connected",
                "status": state,
                "requires_key": platform in ("reddit", "x"),
                "api_key_env": {
                    "reddit": "STOCKPILOT_REDDIT_CLIENT_ID / SECRET",
                    "x": "STOCKPILOT_X_BEARER_TOKEN",
                    "discord": "Platform approval",
                    "slack": "Workspace OAuth",
                }[platform],
                "base_url": "",
                "quota_note": "Official API terms apply.",
                "notes": "Official search link is shown when authorisation is unavailable.",
            }
        )
    return status
