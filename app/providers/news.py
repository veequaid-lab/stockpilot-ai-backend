"""News & catalyst provider using publisher RSS feeds (Google News RSS index).

Returns real article titles, publisher names, publication timestamps and links.
No article bodies are scraped and no content is fabricated. Items are marked
as syndicated/aggregated and deduplicated by title similarity, so one story
republished by ten outlets is not counted as ten independent sources.
"""
from __future__ import annotations

import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

HEADERS = {"User-Agent": "Mozilla/5.0 StockPilotAI/1.0 (research aggregator)"}

CATEGORY_RULES = {
    "earnings": ["earnings", "quarterly results", "q1", "q2", "q3", "q4", "revenue", "profit", "guidance", "eps"],
    "regulatory": ["sec ", "regulator", "antitrust", "ftc", "doj", "lawsuit", "investigation", "fine", "probe"],
    "legal": ["lawsuit", "sued", "court", "settlement", "patent", "class action"],
    "contract": ["contract", "order", "deal", "agreement", "partnership", "wins", "award"],
    "product": ["launch", "unveils", "releases", "new product", "chip", "platform", "upgrade"],
    "management": ["ceo", "cfo", "appoints", "resigns", "steps down", "board", "executive"],
    "mna": ["acquisition", "merger", "acquire", "takeover", "buyout", "stake"],
    "supply_chain": ["supply chain", "shortage", "supplier", "factory", "production", "shipment"],
    "macro": ["inflation", "interest rate", "fed", "tariff", "economy", "recession", "jobs report"],
    "analyst": ["upgrade", "downgrade", "price target", "initiates", "analyst"],
}

POSITIVE = {
    "beat", "beats", "record", "growth", "surge", "wins", "upgrade", "strong", "raise", "raised",
    "profit", "expansion", "breakthrough", "approval", "approved", "outperform", "buy", "rally",
    "partnership", "contract", "accelerat", "improve", "upside", "bullish",
}
NEGATIVE = {
    "miss", "misses", "fall", "falls", "decline", "downgrade", "weak", "cut", "cuts", "loss",
    "lawsuit", "investigation", "probe", "recall", "layoff", "warning", "warns", "plunge",
    "slump", "fraud", "bankruptcy", "delay", "delays", "shortage", "selloff", "bearish", "risk",
}


def _clean_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def normalize_title(title: str) -> str:
    lowered = re.sub(r"[^a-z0-9 ]", " ", title.lower())
    tokens = [t for t in lowered.split() if len(t) > 2 and t not in {"the", "and", "for", "with", "from", "that", "this", "its", "has", "are", "will", "after", "over"}]
    return " ".join(sorted(tokens)[:12])


class NewsProvider:
    BASE = "https://news.google.com/rss/search"

    def search(self, query: str, limit: int = 20) -> list[dict]:
        params = {"q": query, "hl": "en-US", "gl": "US", "ceid": "US:en"}
        last: Exception | None = None
        for attempt in range(3):
            try:
                with httpx.Client(timeout=30, headers=HEADERS) as client:
                    resp = client.get(self.BASE, params=params)
                if resp.status_code == 429:
                    time.sleep(3 + attempt * 2)
                    last = RuntimeError("news rate limit")
                    continue
                resp.raise_for_status()
                return self._parse(resp.text, limit)
            except (httpx.HTTPError, ET.ParseError) as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError(f"News feed unavailable: {last}")

    def _parse(self, xml_text: str, limit: int) -> list[dict]:
        root = ET.fromstring(xml_text)
        items = []
        seen: set[str] = set()
        for item in root.iter("item"):
            title = _clean_html(item.findtext("title") or "")
            link = item.findtext("link") or ""
            if not title or not link:
                continue
            pub = item.findtext("pubDate") or ""
            published_iso = ""
            if pub:
                try:
                    published_iso = parsedate_to_datetime(pub).astimezone(timezone.utc).isoformat()
                except (TypeError, ValueError):
                    published_iso = pub
            source_el = item.find("source")
            publisher = _clean_html(source_el.text) if source_el is not None and source_el.text else ""
            description = _clean_html(item.findtext("description") or "")
            # strip trailing " - Publisher" from Google News titles
            clean_title = re.sub(r"\s+-\s+[^-]{2,60}$", "", title).strip()
            key = normalize_title(clean_title)
            if key in seen:
                continue
            seen.add(key)
            items.append(
                {
                    "title": clean_title,
                    "url": link,
                    "publisher": publisher,
                    "published_at": published_iso,
                    "summary": description[:400],
                    "category": self.classify(clean_title + " " + description),
                    "sentiment": self.sentiment(clean_title),
                    "event_date": "",  # not provided by the index; never implied
                    "aggregator": "Google News RSS",
                    "dedupe_key": key,
                }
            )
            if len(items) >= limit:
                break
        return items

    @staticmethod
    def classify(text: str) -> str:
        lowered = text.lower()
        for category, words in CATEGORY_RULES.items():
            if any(w in lowered for w in words):
                return category
        return "general"

    @staticmethod
    def sentiment(text: str) -> str:
        lowered = text.lower()
        pos = sum(1 for w in POSITIVE if w in lowered)
        neg = sum(1 for w in NEGATIVE if w in lowered)
        if pos > neg:
            return "positive"
        if neg > pos:
            return "negative"
        return "neutral"

    def catalysts(self, company_name: str, ticker: str, limit: int = 18) -> list[dict]:
        """Company-scoped headlines. Generic ticker words match unrelated firms
        (e.g. LNG -> Golar LNG), so results are filtered by a distinctive name
        token and, for the ticker fallback, a whole-word ticker match."""
        stop = {"inc", "corp", "corporation", "company", "the", "group", "holdings", "plc", "ltd", "limited", "energy", "technologies", "systems", "international"}
        tokens = [t.strip(".,") for t in re.split(r"\s+", company_name) if len(t) > 3 and t.strip(".,").lower() not in stop]
        key = max(tokens, key=len) if tokens else company_name
        articles = self.search(f'"{company_name}" when:45d', limit=limit * 2)
        filtered = [a for a in articles if key.lower() in (a["title"] + " " + a["summary"]).lower()]
        if len(filtered) < 4:
            fallback = self.search(f'{ticker} stock when:30d', limit=limit * 2)
            pattern = re.compile(rf"\b{re.escape(ticker)}\b", re.IGNORECASE)
            for a in fallback:
                if pattern.search(a["title"] + " " + a["summary"]) and a["url"] not in {f["url"] for f in filtered}:
                    filtered.append(a)
        return filtered[:limit]
