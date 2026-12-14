"""Community intelligence adapters.

Only official APIs / authorised integrations are used. When credentials or
platform approvals are absent, the provider returns official search links and
marks the integration status honestly. It never fabricates posts or counts a
repeated rumour as independent evidence.
"""
from __future__ import annotations

import time
from urllib.parse import quote_plus

import httpx

from ..config import get_settings

settings = get_settings()

HEADERS = {"User-Agent": "StockPilotAI/1.0 (research)"}

# SIC major-group -> relevant investing / industry communities. These are
# discovery hints, not claims of live data access.
INDUSTRY_COMMUNITIES: list[tuple[str, list[str], list[str]]] = [
    ("semiconductor", ["r/semiconductors", "r/hardware", "r/StocksAndTrading"], ["Semiconductor Engineering forums"]),
    ("software", ["r/software", "r/SaaS", "r/cscareerquestions"], ["Hacker News"]),
    ("bank", ["r/Banking", "r/finance", "r/investing"], []),
    ("pharma", ["r/pharmacy", "r/biotech", "r/medicine"], []),
    ("retail", ["r/retail", "r/ecommerce", "r/Flipping"], []),
    ("energy", ["r/energy", "r/oil", "r/solar"], []),
    ("healthcare", ["r/healthIT", "r/medicine", "r/healthcare"], []),
    ("auto", ["r/cars", "r/electricvehicles", "r/autos"], []),
    ("aerospace", ["r/aerospace", "r/aviation"], []),
    ("media", ["r/media", "r/entertainment", "r/television"], []),
]


def _industry_key(sic_description: str, name: str) -> tuple[str, list[str], list[str]]:
    text = f"{sic_description} {name}".lower()
    for key, reddit, other in INDUSTRY_COMMUNITIES:
        if key in text:
            return key, reddit, other
    return "general", ["r/investing", "r/stocks", "r/SecurityAnalysis"], []


class CommunityProvider:
    """Reddit OAuth and X API v2 are implemented; Discord/Slack need approvals."""

    def __init__(self) -> None:
        self.reddit_client_id = settings.reddit_client_id
        self.reddit_secret = settings.reddit_client_secret
        self.x_token = settings.x_bearer_token
        self._reddit_token: str | None = None
        self._reddit_token_at = 0.0

    # -------------------------------------------------------------- statuses
    def status(self) -> dict:
        return {
            "reddit": "connected" if (self.reddit_client_id and self.reddit_secret) else "integration_required",
            "x": "connected" if self.x_token else "integration_required",
            "discord": "platform_approval_required",
            "slack": "workspace_authorization_required",
        }

    # -------------------------------------------------------------- discovery
    def discover(self, ticker: str, company_name: str, sic_description: str) -> dict:
        key, reddits, other = _industry_key(sic_description, company_name)
        q = quote_plus(f"{ticker} {company_name}")
        sources = [
            {
                "platform": "x",
                "name": f"X cashtag ${ticker}",
                "url": f"https://x.com/search?q=%24{ticker}%20OR%20%22{quote_plus(company_name)}%22&f=live",
                "relevance": "company",
                "status": "connected" if self.x_token else "integration_required",
                "notes": "Official X API v2 requires a bearer token with search access.",
            },
            {
                "platform": "reddit",
                "name": f"Reddit search: {ticker}",
                "url": f"https://www.reddit.com/search/?q={q}&sort=relevance&t=month",
                "relevance": "company",
                "status": "connected" if (self.reddit_client_id and self.reddit_secret) else "integration_required",
                "notes": "Official Reddit OAuth API. Public JSON scraping is not used.",
            },
        ]
        for sub in reddits[:3]:
            sources.append(
                {
                    "platform": "reddit",
                    "name": sub,
                    "url": f"https://www.reddit.com/{sub.replace('r/', 'r/')}/",
                    "relevance": f"industry:{key}",
                    "status": "connected" if (self.reddit_client_id and self.reddit_secret) else "integration_required",
                    "notes": "Industry-specific investing/engineering community.",
                }
            )
        sources.append(
            {
                "platform": "discord",
                "name": f"Discord server search: {key} / {ticker}",
                "url": "https://discord.com/servers?query=" + quote_plus(key),
                "relevance": f"industry:{key}",
                "status": "platform_approval_required",
                "notes": "Discord bots need per-server authorisation; no private community access is attempted.",
            }
        )
        sources.append(
            {
                "platform": "slack",
                "name": "Slack community workspaces",
                "url": "https://slack.com/help/articles/115002688687-Find-a-workspace",
                "relevance": "industry",
                "status": "workspace_authorization_required",
                "notes": "Slack requires workspace-level OAuth authorisation by the community owner.",
            }
        )
        for name in other:
            sources.append(
                {
                    "platform": "web",
                    "name": name,
                    "url": f"https://hn.algolia.com/?q={quote_plus(company_name)}" if name == "Hacker News" else "https://www.google.com/search?q=" + quote_plus(f"{company_name} community discussion"),
                    "relevance": f"industry:{key}",
                    "status": "official_search_link",
                    "notes": "Public discussion search link.",
                }
            )

        discussions: list[dict] = []
        if self.reddit_client_id and self.reddit_secret:
            discussions.extend(self._reddit_search(ticker))
        if self.x_token:
            discussions.extend(self._x_search(ticker, company_name))
        return {"sources": sources, "discussions": discussions, "status": self.status(), "industry_key": key}

    # ------------------------------------------------------------- Reddit API
    def _token(self) -> str | None:
        if self._reddit_token and time.time() - self._reddit_token_at < 3000:
            return self._reddit_token
        try:
            with httpx.Client(timeout=25) as client:
                resp = client.post(
                    "https://www.reddit.com/api/v1/access_token",
                    auth=(self.reddit_client_id, self.reddit_secret),
                    data={"grant_type": "client_credentials"},
                    headers=HEADERS,
                )
            token = resp.json().get("access_token")
            if token:
                self._reddit_token = token
                self._reddit_token_at = time.time()
            return token
        except (httpx.HTTPError, ValueError):
            return None

    def _reddit_search(self, ticker: str) -> list[dict]:
        token = self._token()
        if not token:
            return []
        try:
            with httpx.Client(timeout=25) as client:
                resp = client.get(
                    "https://oauth.reddit.com/search",
                    params={"q": ticker, "sort": "relevance", "t": "month", "limit": 10},
                    headers={**HEADERS, "Authorization": f"bearer {token}"},
                )
            children = resp.json().get("data", {}).get("children", [])
            out = []
            for child in children:
                d = child.get("data", {})
                out.append(
                    {
                        "platform": "reddit",
                        "title": d.get("title", ""),
                        "url": "https://www.reddit.com" + d.get("permalink", ""),
                        "author": d.get("author", ""),
                        "posted_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(d.get("created_utc", 0))),
                        "summary": (d.get("selftext") or "")[:500],
                        "sentiment": "neutral",
                    }
                )
            return out
        except (httpx.HTTPError, ValueError):
            return []

    # ---------------------------------------------------------------- X API v2
    def _x_search(self, ticker: str, company_name: str) -> list[dict]:
        query = f"(${ticker} OR \"{company_name}\") -is:retweet lang:en"
        try:
            with httpx.Client(timeout=25) as client:
                resp = client.get(
                    "https://api.x.com/2/tweets/search/recent",
                    params={"query": query, "max_results": 10, "tweet.fields": "created_at,author_id,public_metrics"},
                    headers={**HEADERS, "Authorization": f"Bearer {self.x_token}"},
                )
            if resp.status_code != 200:
                return []
            out = []
            for tweet in resp.json().get("data", []) or []:
                out.append(
                    {
                        "platform": "x",
                        "title": (tweet.get("text") or "")[:180],
                        "url": f"https://x.com/i/web/status/{tweet.get('id')}",
                        "author": tweet.get("author_id", ""),
                        "posted_at": tweet.get("created_at", ""),
                        "summary": tweet.get("text", "")[:500],
                        "sentiment": "neutral",
                    }
                )
            return out
        except (httpx.HTTPError, ValueError):
            return []
