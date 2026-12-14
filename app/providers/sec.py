"""SEC EDGAR provider: official US filings and XBRL company facts.

Docs: https://www.sec.gov/edgar/sec-api-documentation
SEC requires a descriptive User-Agent (set STOCKPILOT_SEC_USER_AGENT).
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ..config import CACHE_DIR, get_settings

settings = get_settings()

ANNUAL_FORMS = {"10-K", "10-K/A", "20-F", "40-F", "10-KT"}

CONCEPTS: dict[str, list[str]] = {
    "revenue": [
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "Revenues",
        "SalesRevenueNet",
        "RevenueFromContractWithCustomerIncludingAssessedTax",
    ],
    "gross_profit": ["GrossProfit"],
    "operating_income": ["OperatingIncomeLoss"],
    "net_income": ["NetIncomeLoss", "ProfitLoss"],
    "eps_diluted": ["EarningsPerShareDiluted", "EarningsPerShareBasicAndDiluted"],
    "ocf": ["NetCashProvidedByUsedInOperatingActivities", "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations"],
    "capex": ["PaymentsToAcquirePropertyPlantAndEquipment", "PaymentsToAcquireProductiveAssets"],
    "assets": ["Assets"],
    "liabilities": ["Liabilities"],
    "equity": ["StockholdersEquity", "StockholdersEquityIncludingPortionAttributableToNoncontrollingInterest"],
    "cash": ["CashAndCashEquivalentsAtCarryingValue", "CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents"],
    "debt": ["LongTermDebtNoncurrent", "LongTermDebt", "DebtLongtermAndShorttermCombinedAmount"],
    "shares": ["WeightedAverageNumberOfDilutedSharesOutstanding", "WeightedAverageNumberOfSharesOutstandingBasic"],
    "dividends": ["PaymentsOfDividends", "PaymentsOfDividendsCommonStock"],
}

# Bulk screening tags (SEC XBRL frames API). Annual duration frames are "CY2024".
FRAME_TAGS = {
    "revenue": "RevenueFromContractWithCustomerExcludingAssessedTax",
    "revenue_alt": "Revenues",
    "net_income": "NetIncomeLoss",
    "ocf": "NetCashProvidedByUsedInOperatingActivities",
    "assets": "Assets",
    "liabilities": "Liabilities",
    "equity": "StockholdersEquity",
    "shares": "WeightedAverageNumberOfDilutedSharesOutstanding",
}


class ProviderError(RuntimeError):
    pass


def _cache_path(name: str) -> Path:
    safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in name)
    return CACHE_DIR / safe


class SECProvider:
    BASE = "https://data.sec.gov"
    WWW = "https://www.sec.gov"

    def __init__(self) -> None:
        self.headers = {
            "User-Agent": settings.sec_user_agent,
            "Accept-Encoding": "gzip, deflate",
            "Accept": "application/json",
        }
        self._last_call = 0.0

    def _throttle(self) -> None:
        delta = time.time() - self._last_call
        if delta < 0.15:
            time.sleep(0.15 - delta)
        self._last_call = time.time()

    def _get(self, url: str, cache_key: str, ttl_hours: float = 24) -> Any:
        path = _cache_path(cache_key)
        if path.exists():
            age = time.time() - path.stat().st_mtime
            if age < ttl_hours * 3600:
                try:
                    return json.loads(path.read_text())
                except json.JSONDecodeError:
                    pass
        last_err: Exception | None = None
        for attempt in range(3):
            try:
                self._throttle()
                with httpx.Client(timeout=45, headers=self.headers, follow_redirects=True) as client:
                    resp = client.get(url)
                if resp.status_code == 200:
                    data = resp.json()
                    path.write_text(json.dumps(data))
                    return data
                if resp.status_code == 404:
                    raise ProviderError(f"SEC resource not found: {url}")
                last_err = ProviderError(f"SEC HTTP {resp.status_code}")
            except (httpx.HTTPError, ValueError) as exc:  # network / decode
                last_err = exc
            time.sleep(1.5 * (attempt + 1))
        raise ProviderError(f"SEC request failed: {url} ({last_err})")

    # ---------------------------------------------------------------- universe
    def universe(self) -> list[dict]:
        data = self._get(
            f"{self.WWW}/files/company_tickers_exchange.json", "sec_universe.json", ttl_hours=24
        )
        fields = data.get("fields", ["cik", "name", "ticker", "exchange"])
        rows = []
        for entry in data.get("data", []):
            record = dict(zip(fields, entry))
            rows.append(
                {
                    "cik": str(record.get("cik")).zfill(10),
                    "name": record.get("name", ""),
                    "ticker": (record.get("ticker") or "").upper(),
                    "exchange": record.get("exchange") or "",
                }
            )
        return rows

    # ------------------------------------------------------------------ frames
    def frames(self, tag: str, period: str, unit: str = "USD") -> dict[int, dict]:
        """Return {cik_int: frame_record} for a bulk XBRL frame, cached to disk."""
        data = self._get(
            f"{self.BASE}/api/xbrl/frames/us-gaap/{tag}/{unit}/{period}.json",
            f"sec_frame_{tag}_{unit}_{period}.json",
            ttl_hours=48,
        )
        out: dict[int, dict] = {}
        for row in data.get("data", []):
            cik = row.get("cik")
            if cik is None:
                continue
            out[int(cik)] = row
        return out

    def frames_with_fallback(self, tag_key: str, period: str) -> dict[int, dict]:
        tags = [FRAME_TAGS[tag_key]]
        if tag_key == "revenue":
            tags.append(FRAME_TAGS["revenue_alt"])
        merged: dict[int, dict] = {}
        for tag in tags:
            try:
                for cik, row in self.frames(tag, period).items():
                    merged.setdefault(cik, row)
            except ProviderError:
                continue
        return merged

    # -------------------------------------------------------------- companies
    def company_facts(self, cik: str) -> dict:
        cik = str(cik).zfill(10)
        return self._get(f"{self.BASE}/api/xbrl/companyfacts/CIK{cik}.json", f"facts_{cik}.json", ttl_hours=24)

    def submissions(self, cik: str) -> dict:
        cik = str(cik).zfill(10)
        return self._get(f"{self.BASE}/submissions/CIK{cik}.json", f"submissions_{cik}.json", ttl_hours=12)

    def filing_url(self, cik: str, accession: str, primary_doc: str = "") -> str:
        acc = accession.replace("-", "")
        base = f"{self.WWW}/Archives/edgar/data/{int(cik)}/{acc}"
        return f"{base}/{primary_doc}" if primary_doc else f"{base}/"

    # --------------------------------------------------------- annual figures
    def annual_series(self, cik: str, years: int = 5) -> dict[str, dict[int, dict]]:
        """Extract annual values for mapped concepts from company facts.

        Returns {concept: {fiscal_year: {value, end, filed, form, accn, tag}}}.
        Only annual primary statements (10-K / 20-F) are used.
        """
        facts = self.company_facts(cik)
        gaap = facts.get("facts", {}).get("us-gaap", {})
        result: dict[str, dict[int, dict]] = {}
        for concept, tags in CONCEPTS.items():
            merged: dict[int, dict] = {}
            for tag in tags:
                payload = gaap.get(tag)
                if not payload:
                    continue
                for unit, entries in (payload.get("units") or {}).items():
                    if unit not in ("USD", "USD/shares", "shares"):
                        continue
                    for entry in entries:
                        if entry.get("form") not in ANNUAL_FORMS:
                            continue
                        fy = entry.get("fy")
                        fp = entry.get("fp")
                        end = entry.get("end") or ""
                        start = entry.get("start")
                        if not fy or fp != "FY" or not end:
                            continue
                        if start:
                            try:
                                dur = (date.fromisoformat(end) - date.fromisoformat(start)).days
                            except ValueError:
                                continue
                            if dur < 300:  # annual duration only
                                continue
                        try:
                            fy_int = int(fy)
                        except (TypeError, ValueError):
                            continue
                        record = {
                            "value": float(entry.get("val") or 0),
                            "end": end,
                            "start": start or "",
                            "filed": entry.get("filed", ""),
                            "form": entry.get("form", ""),
                            "accn": entry.get("accn", ""),
                            "tag": tag,
                            "unit": unit,
                        }
                        prev = merged.get(fy_int)
                        # keep the latest filing for the fiscal year
                        if prev is None or record["filed"] > prev["filed"]:
                            merged[fy_int] = record
            if merged:
                keep = sorted(merged)[-years:]
                result[concept] = {y: merged[y] for y in keep}
        return result

    def recent_filings(self, cik: str, limit: int = 40) -> list[dict]:
        data = self.submissions(cik)
        recent = data.get("filings", {}).get("recent", {})
        forms = recent.get("form", [])
        out = []
        for i, form in enumerate(forms[:limit]):
            out.append(
                {
                    "form": form,
                    "filing_date": recent.get("filingDate", [""] * len(forms))[i],
                    "report_date": recent.get("reportDate", [""] * len(forms))[i],
                    "accession": recent.get("accessionNumber", [""] * len(forms))[i],
                    "primary_doc": recent.get("primaryDocument", [""] * len(forms))[i],
                    "description": recent.get("primaryDocDescription", [""] * len(forms))[i] if recent.get("primaryDocDescription") else "",
                    "url": self.filing_url(
                        cik,
                        recent.get("accessionNumber", [""] * len(forms))[i],
                        recent.get("primaryDocument", [""] * len(forms))[i],
                    ),
                }
            )
        return out

    def meta(self, cik: str) -> dict:
        sub = self.submissions(cik)
        return {
            "sic": sub.get("sic", ""),
            "sic_description": sub.get("sicDescription", ""),
            "name": sub.get("name", ""),
            "tickers": sub.get("tickers", []),
            "exchanges": sub.get("exchanges", []),
            "fiscal_year_end": sub.get("fiscalYearEnd", ""),
            "former_names": [f.get("name") for f in sub.get("formerNames", [])][:3],
        }

    def cache_age_hours(self) -> float | None:
        path = _cache_path("sec_universe.json")
        if not path.exists():
            return None
        return (time.time() - path.stat().st_mtime) / 3600
