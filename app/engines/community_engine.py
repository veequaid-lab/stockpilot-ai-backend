"""ENGINE 3 — Community intelligence.

Builds a Community Atlas from real platform discovery. Live discussions are
included only when an authorised API integration is configured; otherwise the
engine states that direct integration is unavailable and supplies official
search links. Sentiment from social posts never counts as verified fact.
"""
from __future__ import annotations


def analyse(company: dict, discovery: dict) -> dict:
    sources = discovery.get("sources", [])
    discussions = discovery.get("discussions", [])
    statuses = discovery.get("status", {})

    connected = [p for p, s in statuses.items() if s == "connected"]
    unavailable = [p for p, s in statuses.items() if s != "connected"]

    evidence = []
    positives = negatives = 0
    for post in discussions:
        text = f"{post.get('title', '')} {post.get('summary', '')}".lower()
        sentiment = "negative" if any(w in text for w in ("sell", "overvalued", "lawsuit", "miss", "decline")) else "positive" if any(w in text for w in ("buy", "growth", "beat", "strong")) else "neutral"
        post["sentiment"] = sentiment
        if sentiment == "positive":
            positives += 1
        elif sentiment == "negative":
            negatives += 1
        evidence.append(
            {
                "source_name": post.get("platform", "community"),
                "source_url": post.get("url", ""),
                "publication_date": post.get("posted_at", ""),
                "extracted_claim": post.get("title", ""),
                "supporting": post.get("summary", "")[:400],
                "verification_status": "OPINION",
                "category": "community",
            }
        )

    if discussions:
        score = max(0.0, min(100.0, 50 + positives * 4 - negatives * 6))
        status = "ok"
        narrative = (
            f"{len(discussions)} public discussions were retrieved through official APIs from "
            f"{', '.join(connected)}. {positives} read positive and {negatives} negative. "
            "These are opinions, not verified facts, and are weighted lightly."
        )
    else:
        score = None
        status = "integration_required"
        narrative = (
            "Direct community API access is not configured, so no live discussions were retrieved and no social "
            "sentiment score was produced. Community Atlas lists the relevant communities with official search links "
            f"for {', '.join(unavailable)}. This gap lowers research completeness and is reflected in signal confidence."
        )

    return {
        "engine": "community_intelligence",
        "status": status,
        "score": score,
        "sources": sources,
        "discussions": discussions,
        "counts": {"positive": positives, "negative": negatives, "neutral": len(discussions) - positives - negatives},
        "integration_status": statuses,
        "coverage_note": "Community evidence is OPINION at best and cannot verify financial claims.",
        "evidence": evidence,
        "narrative": narrative,
    }
