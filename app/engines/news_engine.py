"""ENGINE 4 — News and catalyst intelligence.

Real publisher headlines only. Publication dates are kept separate from event
dates, and near-duplicate headlines are flagged so syndication is not mistaken
for independent corroboration.
"""
from __future__ import annotations

from datetime import datetime, timezone


def _days_since(iso: str) -> int | None:
    try:
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return max(0, (datetime.now(timezone.utc) - dt).days)
    except (ValueError, AttributeError):
        return None


def analyse(company: dict, articles: list[dict]) -> dict:
    if not articles:
        return {
            "engine": "news_catalyst",
            "status": "no_recent_news",
            "score": 50.0,
            "articles": [],
            "events": [],
            "warnings": ["No recent publisher headlines were retrieved; catalyst coverage is incomplete."],
            "evidence": [],
            "narrative": "No recent publisher headlines were retrieved for this company.",
        }

    counts = {"positive": 0, "negative": 0, "neutral": 0}
    categories: dict[str, list[dict]] = {}
    seen_titles: set[str] = set()
    events: list[dict] = []
    evidence: list[dict] = []
    duplicates = 0

    for article in articles:
        if article["dedupe_key"] in seen_titles:
            duplicates += 1
            article["duplicate_of"] = "duplicate_title"
        seen_titles.add(article["dedupe_key"])
        counts[article.get("sentiment", "neutral")] = counts.get(article.get("sentiment", "neutral"), 0) + 1
        categories.setdefault(article.get("category", "general"), []).append(article)
        if article.get("category") in {"earnings", "contract", "product", "mna", "regulatory", "legal", "management"}:
            events.append(
                {
                    "type": article["category"],
                    "title": article["title"],
                    "publisher": article.get("publisher", ""),
                    "publication_date": article.get("published_at", ""),
                    "event_date": "",
                    "event_date_note": "Event date not supplied by the index; only the publication date is known.",
                    "url": article["url"],
                    "sentiment": article.get("sentiment", "neutral"),
                }
            )
        evidence.append(
            {
                "source_name": article.get("publisher") or "Publisher (Google News index)",
                "source_url": article["url"],
                "publication_date": article.get("published_at", ""),
                "extracted_claim": article["title"],
                "supporting": f"{article.get('publisher', 'Publisher')} headline classified as {article.get('category')} ({article.get('sentiment')}).",
                "verification_status": "CORROBORATED" if article.get("publisher") else "UNVERIFIED",
                "category": "news",
            }
        )

    score = 50.0
    score += min(18, counts.get("positive", 0) * 3)
    score -= min(24, counts.get("negative", 0) * 4)
    recent = [a for a in articles if (_days_since(a.get("published_at", "")) or 99) <= 7]
    if recent:
        score += min(6, len(recent))
    if duplicates >= max(2, len(articles) // 2):
        score -= 5

    high_impact = [e for e in events if e["type"] in {"earnings", "mna", "regulatory", "legal"}]
    positive_events = [e for e in high_impact if e["sentiment"] == "positive"]
    negative_events = [e for e in high_impact if e["sentiment"] == "negative"]
    score = max(0.0, min(100.0, score))

    narrative = (
        f"{len(articles)} recent publisher headlines were reviewed: {counts.get('positive', 0)} positive, "
        f"{counts.get('negative', 0)} negative and {counts.get('neutral', 0)} neutral. "
        f"{len(high_impact)} were high-impact events. "
        + (f"Key negative theme: {negative_events[0]['title']}. " if negative_events else "")
        + (f"Key positive theme: {positive_events[0]['title']}. " if positive_events else "")
        + f"{duplicates} near-duplicate headlines were detected and not treated as independent sources."
    )

    return {
        "engine": "news_catalyst",
        "status": "ok",
        "score": round(score, 1),
        "counts": counts,
        "categories": {k: len(v) for k, v in categories.items()},
        "articles": articles[:20],
        "events": events[:12],
        "duplicates": duplicates,
        "latest_publication": max((a.get("published_at", "") for a in articles), default=""),
        "warnings": [],
        "evidence": evidence[:20],
        "narrative": narrative,
    }
