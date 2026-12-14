"""ENGINE 6 — Institutional and insider intelligence.

Reads publicly disclosed SEC filing metadata. Filing dates and disclosure
delays are always shown; an old filing is never described as live activity.
Directional conclusions are withheld without parsing the actual transaction
documents, so this engine contributes context rather than a trading edge.
"""
from __future__ import annotations

from datetime import date

RELEVANT = {
    "4": "insider transaction (Form 4)",
    "4/A": "amended insider transaction (Form 4/A)",
    "SC 13D": "activist / >5% ownership (Schedule 13D)",
    "SC 13G": "institutional >5% ownership (Schedule 13G)",
    "SC 13D/A": "amended 13D ownership",
    "SC 13G/A": "amended 13G ownership",
    "13F-HR": "institutional holdings (13F-HR)",
    "13F-HR/A": "amended institutional holdings",
    "DEF 14A": "proxy statement / executive compensation",
    "8-K": "material event",
}


def analyse(company: dict, filings: list[dict]) -> dict:
    relevant = [f for f in filings if f.get("form") in RELEVANT]
    today = date.today()
    events = []
    for filing in relevant:
        delay = None
        try:
            delay = (today - date.fromisoformat(filing["filing_date"])).days
        except (ValueError, KeyError):
            pass
        events.append(
            {
                "form": filing["form"],
                "description": RELEVANT[filing["form"]],
                "filing_date": filing.get("filing_date", ""),
                "report_date": filing.get("report_date", ""),
                "days_since_filing": delay,
                "url": filing.get("url", ""),
                "disclosure_note": (
                    f"Filed {delay} days ago. Insider Form 4s must be filed within two business days; "
                    "13F holdings are reported up to 45 days after quarter end and 13D/G within 10 days of crossing 5%."
                ),
            }
        )

    forms = {e["form"] for e in events}
    evidence = [
        {
            "source_name": "SEC EDGAR filing index",
            "source_url": e["url"],
            "publication_date": e["filing_date"],
            "extracted_claim": f"{e['description']} filed {e['filing_date']}",
            "supporting": "Official SEC filing metadata.",
            "verification_status": "VERIFIED",
            "category": "institutional",
        }
        for e in events[:8]
    ]

    insider_forms = [e for e in events if e["form"].startswith("4")]
    ownership_forms = [e for e in events if e["form"].startswith("SC 13")]
    forms_count = len(forms)

    score = 50.0
    if ownership_forms:
        score += 3
    if insider_forms:
        score += 2

    narrative = (
        f"{len(relevant)} ownership or insider filings appear in the recent SEC index: "
        f"{len(insider_forms)} Form 4 insider filings, {len(ownership_forms)} Schedule 13D/G ownership filings and "
        f"{len([e for e in events if e['form'] == '13F-HR'])} 13F institutional holdings filings. "
        "The direction and size of transactions are not asserted here because the underlying transaction "
        "documents were not parsed in this cycle; treat these as dated disclosures, not live activity."
    )

    return {
        "engine": "institutional_insider",
        "status": "ok" if relevant else "no_disclosures",
        "score": score,
        "events": events[:15],
        "summary": {
            "insider_filings": len(insider_forms),
            "ownership_filings": len(ownership_forms),
            "material_events": len([e for e in events if e["form"] == "8-K"]),
            "distinct_form_types": forms_count,
            "latest_filing": events[0]["filing_date"] if events else "",
        },
        "evidence": evidence,
        "narrative": narrative,
        "warnings": ["Transaction direction requires parsing Form 4 XML and is not inferred."],
    }
