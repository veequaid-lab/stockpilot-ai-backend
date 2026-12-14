"""Market data via Yahoo Finance public chart endpoint (no key required).

The endpoint is not an SLA-backed commercial feed. It is used for research
prices, and the provider is replaceable through the adapter registry
(FMP / Twelve Data / Alpha Vantage adapters are present as well).
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

from ..config import CACHE_DIR

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) StockPilotAI/1.0"}


class MarketDataError(RuntimeError):
    pass


class YahooProvider:
    BASE = "https://query1.finance.yahoo.com/v8/finance/chart"

    def __init__(self, ttl_minutes: int = 120) -> None:
        self.ttl = ttl_minutes * 60

    def chart(self, symbol: str, range_: str = "3y", interval: str = "1d") -> dict:
        cache = CACHE_DIR / f"yahoo_{symbol}_{range_}_{interval}.json"
        if cache.exists() and time.time() - cache.stat().st_mtime < self.ttl:
            return json.loads(cache.read_text())
        last: Exception | None = None
        for attempt in range(3):
            try:
                with httpx.Client(timeout=30, headers=HEADERS) as client:
                    resp = client.get(
                        f"{self.BASE}/{symbol}",
                        params={"range": range_, "interval": interval, "events": "div,splits"},
                    )
                if resp.status_code == 429:
                    time.sleep(2 + attempt * 2)
                    last = MarketDataError("Yahoo rate limit (HTTP 429)")
                    continue
                if resp.status_code != 200:
                    raise MarketDataError(f"Yahoo HTTP {resp.status_code} for {symbol}")
                data = resp.json()
                result = (data.get("chart") or {}).get("result")
                if not result:
                    raise MarketDataError(f"No chart data for {symbol}")
                cache.write_text(json.dumps(data))
                return data
            except (httpx.HTTPError, ValueError) as exc:
                last = exc
                time.sleep(1.5 * (attempt + 1))
        raise MarketDataError(f"Market data unavailable for {symbol}: {last}")

    def bars(self, symbol: str, range_: str = "3y") -> dict:
        # Yahoo uses dashes where SEC uses class-share dots (BRK.B -> BRK-B)
        yahoo_symbol = symbol.replace(".", "-")
        data = self.chart(yahoo_symbol, range_)
        result = data["chart"]["result"][0]
        meta = result.get("meta", {})
        ts = result.get("timestamp") or []
        quote = (result.get("indicators", {}).get("quote") or [{}])[0]
        adj = (result.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose")
        out = []
        for i, stamp in enumerate(ts):
            close = (quote.get("close") or [None] * len(ts))[i]
            if close is None:
                continue
            out.append(
                {
                    "date": datetime.fromtimestamp(stamp, tz=timezone.utc).date().isoformat(),
                    "open": (quote.get("open") or [None] * len(ts))[i] or close,
                    "high": (quote.get("high") or [None] * len(ts))[i] or close,
                    "low": (quote.get("low") or [None] * len(ts))[i] or close,
                    "close": close,
                    "volume": (quote.get("volume") or [0] * len(ts))[i] or 0,
                    "adj_close": (adj[i] if adj else close) or close,
                }
            )
        return {
            "symbol": symbol,
            "currency": meta.get("currency", "USD"),
            "exchange": meta.get("fullExchangeName") or meta.get("exchangeName", ""),
            "price": meta.get("regularMarketPrice"),
            "previous_close": meta.get("chartPreviousClose") or meta.get("previousClose"),
            "market_time": meta.get("regularMarketTime"),
            "bars": out,
            "source_url": f"https://finance.yahoo.com/quote/{yahoo_symbol}",
        }

    def quote(self, symbol: str) -> dict:
        chart = self.bars(symbol, "1mo")
        bars = chart["bars"]
        if not bars:
            raise MarketDataError(f"No recent price for {symbol}")
        closes = [b["close"] for b in bars]
        return {
            "symbol": symbol,
            "price": closes[-1],
            "previous_close": closes[-2] if len(closes) > 1 else closes[-1],
            "currency": chart["currency"],
            "date": bars[-1]["date"],
            "source_url": chart["source_url"],
        }
