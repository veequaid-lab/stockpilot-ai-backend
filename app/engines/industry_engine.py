"""ENGINE 5 — Industry intelligence.

Uses SEC SIC classification and real reported revenue of industry peers to
place the company in its competitive context.
"""
from __future__ import annotations


def analyse(company: dict, peer_rows: list[dict], forensics: dict) -> dict:
    revenue = forensics.get("metrics", {}).get("revenue")
    growth = forensics.get("metrics", {}).get("revenue_growth_yoy")
    sic_desc = company.get("sic_description") or "Unclassified"
    peers = [p for p in peer_rows if p.get("ticker") != company.get("ticker")]

    if not peers:
        return {
            "engine": "industry_intelligence",
            "status": "limited",
            "score": 50.0,
            "sic_description": sic_desc,
            "competitors": [],
            "narrative": f"The company files under SIC {company.get('sic', 'n/a')} ({sic_desc}). No comparable SEC filers with usable financial data were available for a peer comparison in this cycle.",
            "evidence": [],
            "warnings": ["Peer comparison unavailable; industry score is neutral."],
        }

    peer_revenues = sorted([p["revenue"] for p in peers if p.get("revenue")], reverse=True)
    peer_growth = [p["revenue_growth"] for p in peers if p.get("revenue_growth") is not None]
    median_growth = sorted(peer_growth)[len(peer_growth) // 2] if peer_growth else None
    rank = None
    if revenue and peer_revenues:
        rank = 1 + sum(1 for r in peer_revenues if r > revenue)

    peers_sorted = sorted(peers, key=lambda p: p.get("revenue") or 0, reverse=True)[:6]
    competitors = [
        {
            "ticker": p["ticker"],
            "name": p.get("name", p["ticker"]),
            "revenue": p.get("revenue"),
            "revenue_growth": p.get("revenue_growth"),
            "source_url": p.get("source_url", ""),
        }
        for p in peers_sorted
    ]

    score = 50.0
    notes = []
    if median_growth is not None:
        if median_growth > 0.08:
            score += 10
            notes.append(f"median peer revenue growth is a healthy {median_growth:.1%}")
        elif median_growth < 0:
            score -= 12
            notes.append(f"median peer revenue growth is negative ({median_growth:.1%})")
    if growth is not None and median_growth is not None:
        if growth > median_growth + 0.05:
            score += 12
            notes.append("the company is outgrowing its SEC industry peer group")
        elif growth < median_growth - 0.05:
            score -= 10
            notes.append("the company is losing ground to its peer group on revenue growth")
    if rank == 1:
        score += 5
        notes.append("it is the largest filer by revenue in this peer set")

    evidence = [
        {
            "source_name": "SEC EDGAR company submissions (SIC classification)",
            "source_url": f"https://data.sec.gov/submissions/CIK{company['cik']}.json",
            "publication_date": "",
            "extracted_claim": f"SIC {company.get('sic', '')}: {sic_desc}; revenue rank {rank or 'n/a'} among {len(peers) + 1} filers",
            "supporting": "Industry classification and peer set are taken from official SEC filings.",
            "verification_status": "VERIFIED",
            "category": "industry",
        }
    ]
    for p in competitors[:4]:
        if p.get("revenue"):
            evidence.append(
                {
                    "source_name": "SEC EDGAR XBRL",
                    "source_url": p.get("source_url", ""),
                    "publication_date": "",
                    "extracted_claim": f"{p['name']} ({p['ticker']}) reported revenue ${p['revenue']:,.0f}",
                    "supporting": "Peer revenue used for relative positioning.",
                    "verification_status": "VERIFIED",
                    "category": "industry",
                }
            )

    narrative = (
        f"{company['name']} operates in {sic_desc} (SIC {company.get('sic', 'n/a')}). "
        + (f"Among {len(peers) + 1} SEC filers in this classification it ranks #{rank} by revenue. " if rank else "")
        + ("; ".join(notes).capitalize() if notes else "Peer fundamentals are broadly neutral.")
        + "."
    )

    return {
        "engine": "industry_intelligence",
        "status": "ok",
        "score": max(0.0, min(100.0, score)),
        "sic_description": sic_desc,
        "peer_median_growth": median_growth,
        "revenue_rank": rank,
        "peer_count": len(peers),
        "competitors": competitors,
        "evidence": evidence,
        "narrative": narrative,
        "warnings": [],
    }
