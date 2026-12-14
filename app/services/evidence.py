"""Permanent evidence store with duplicate suppression."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import Claim, Contradiction, Evidence


def _hash(*parts: str) -> str:
    raw = "|".join((p or "").strip().lower()[:500] for p in parts)
    return hashlib.sha256(raw.encode()).hexdigest()[:48]


def save_evidence(db: Session, company_id: int, run_id: int | None, item: dict) -> Evidence | None:
    """Persist one evidence item; silently skip exact duplicates."""
    dedupe = _hash(str(company_id), item.get("extracted_claim", ""), item.get("source_url", ""))
    existing = db.scalar(select(Evidence).where(Evidence.dedupe_hash == dedupe))
    if existing:
        return existing
    claim = Claim(
        company_id=company_id,
        run_id=run_id,
        text=item.get("extracted_claim", "")[:2000],
        category=item.get("category", "general"),
        verification_status=item.get("verification_status", "UNVERIFIED"),
        confidence=0.9 if item.get("verification_status") == "VERIFIED" else 0.5,
    )
    db.add(claim)
    db.flush()
    evidence = Evidence(
        company_id=company_id,
        run_id=run_id,
        claim_id=claim.id,
        source_name=item.get("source_name", "")[:255],
        source_url=item.get("source_url", ""),
        publication_date=item.get("publication_date", "") or "",
        retrieval_date=datetime.now(timezone.utc).isoformat(),
        extracted_claim=item.get("extracted_claim", "")[:2000],
        supporting=item.get("supporting", "")[:2000],
        contradictory=item.get("contradictory", "")[:2000],
        verification_status=item.get("verification_status", "UNVERIFIED"),
        dedupe_hash=dedupe,
    )
    db.add(evidence)
    db.flush()
    return evidence


def save_contradiction(db: Session, company_id: int, description: str, severity: str = "medium", claim_id: int | None = None) -> None:
    db.add(Contradiction(company_id=company_id, claim_id=claim_id, description=description[:2000], severity=severity))
