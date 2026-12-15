"""
Finding companies and reading prices for things nobody has added yet.

Talks to Yahoo Finance (demo data, not licensed for public display; see
plans/realtime-market-intelligence.md, section 10.4) and stores nothing:
backend/pricer is the only writer of market prices. Everything shown from
here is a completed day's close, never a live price.
"""

import logging
import re
import threading
import time
from bisect import bisect_right
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

import httpx

from src.catalogue import EVERYDAY_NAMES, EXCHANGES, company_result, exchange_for_ticker

logger = logging.getLogger(__name__)

SEARCH_URL = "https://query2.finance.yahoo.com/v1/finance/search"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
HEADERS = {"User-Agent": "Mozilla/5.0"}  # Yahoo refuses requests without a browser-like agent
TIMEOUT = httpx.Timeout(6.0, connect=3.0)
SETTLE = timedelta(minutes=30)
SOURCE = "Yahoo Finance (demo data)"


class LookupUnavailable(Exception):
    """The market data source didn't answer. Say so; never show less without a word."""


class _Cache:
    """A small in-process cache, so typing a word doesn't repeat the same request."""

    def __init__(self, seconds: float, size: int = 500):
        self.seconds, self.size = seconds, size
        self._items: Dict[Any, Any] = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            found = self._items.get(key)
            return found[1] if found and found[0] > time.monotonic() else None

    def put(self, key, value):
        with self._lock:
            if len(self._items) >= self.size:
                self._items.clear()
            self._items[key] = (time.monotonic() + self.seconds, value)
        return value


_searches = _Cache(600)
_charts = _Cache(300)
_client = httpx.Client(headers=HEADERS, timeout=TIMEOUT)


def _get(url: str, params: Dict) -> Dict:
    try:
        response = _client.get(url, params=params)
    except httpx.HTTPError as e:
        raise LookupUnavailable(str(e)) from e
    if response.status_code == 404:
        return {}
    if response.status_code != 200:
        raise LookupUnavailable(f"{response.status_code} from {httpx.URL(url).host}")
    try:
        return response.json()
    except ValueError as e:
        raise LookupUnavailable("unreadable answer") from e


def _quotes(query: str) -> List[Dict]:
    key = query.strip().lower()
    cached = _searches.get(key)
    if cached is not None:
        return cached
    body = _get(SEARCH_URL, {"q": query.strip(), "quotesCount": 20, "newsCount": 0, "region": "IN", "lang": "en-IN"})
    return _searches.put(key, body.get("quotes") or [])


def search(query: str) -> List[Dict]:
    """Companies and exchange-traded funds matching a name, symbol or ISIN, as search results."""
    found = [r for r in map(company_result, _quotes(query)) if r]
    ticker = EVERYDAY_NAMES.get(query.strip().lower())
    if ticker and not any(r["ref"] == f"yahoo:{ticker}" for r in found):
        listing = find(ticker)
        found += [listing["result"]] if listing and listing["result"] else []
    shorter = re.sub(r"\s+(ltd|limited|pvt|private|inc|corp)\.?$", "", query.strip(), flags=re.IGNORECASE)
    # Yahoo matches "BSE" and "BSE Limited" but not "BSE Ltd"
    return found or (search(shorter) if shorter != query.strip() else [])


def find(ticker: str) -> Optional[Dict]:
    """One listing by its exact Yahoo ticker, as {quote, result}; None when there isn't one we support."""
    for quote in _quotes(ticker):
        if str(quote.get("symbol", "")).upper() == ticker:
            result = company_result(quote)
            return {"quote": quote, "result": result} if result else None
    # Search misses some valid tickers; the price request still names the listing
    meta = (_chart(ticker, {"range": "5d"}) or {}).get("meta") or {}
    quote = {"symbol": ticker, "longname": meta.get("longName") or meta.get("shortName"),
             "quoteType": meta.get("instrumentType"), "exchange": meta.get("exchangeName")}
    result = company_result(quote) if quote["longname"] else None
    return {"quote": quote, "result": result} if result else None


def _chart(ticker: str, params: Dict) -> Optional[Dict]:
    key = (ticker, tuple(sorted(params.items())))
    cached = _charts.get(key)
    if cached is not None:
        return cached
    body = _get(CHART_URL.format(ticker=ticker), {"interval": "1d", **params})
    result = ((body.get("chart") or {}).get("result") or [None])[0]
    return _charts.put(key, result) if result else None


def _rows(chart: Dict, divisor: float = 1) -> List[Dict]:
    """Daily bars from a chart response, oldest first, leaving out days without a close."""
    zone = ZoneInfo((chart.get("meta") or {}).get("exchangeTimezoneName") or "UTC")
    quote = ((chart.get("indicators") or {}).get("quote") or [{}])[0]
    rows = []
    for i, stamp in enumerate(chart.get("timestamp") or []):
        values = {k: (quote.get(name) or [None] * (i + 1))[i] for k, name in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"))}
        if values["c"] is None:
            continue
        rows.append({"d": datetime.fromtimestamp(stamp, zone).date().isoformat(),
                     **{k: round(v / divisor, 4) if v is not None else None for k, v in values.items()}})
    return rows


def preview(ticker: str, now: Optional[datetime] = None) -> Optional[Dict]:
    """A year of completed daily closes for a listing, in its own currency."""
    now = now or datetime.now(timezone.utc)
    exchange = exchange_for_ticker(ticker)
    chart = _chart(ticker, {"range": "1y"})
    if not chart:
        return None
    zone = ZoneInfo(exchange.timezone)

    def finished(row: Dict) -> bool:
        return now >= datetime.combine(date.fromisoformat(row["d"]), exchange.close, zone) + SETTLE

    rows = [r for r in _rows(chart, exchange.divisor) if finished(r)]
    latest = (_chart(ticker, {"range": "1d"}) or {}) if rows else {}
    # Overnight, the last session can be blank in the long request but present in a one-day one
    rows += [r for r in _rows(latest, exchange.divisor) if finished(r) and r["d"] > rows[-1]["d"]]
    if not rows:
        return None
    last = rows[-1]
    return {
        "price": last["c"], "prev_close": rows[-2]["c"] if len(rows) > 1 else None, "currency": exchange.currency,
        "as_of": datetime.combine(date.fromisoformat(last["d"]), exchange.close, zone).isoformat(),
        "source": SOURCE, "rows": rows,
    }


def fx_rates(currency: str, days: Iterable[date]) -> Dict[date, Optional[Dict]]:
    """Rupees per unit of a currency on each day: that day's close, or the last one before it.

    One request covers the whole span, so a file with hundreds of trades costs one call.
    """
    days = sorted(set(days))
    if currency not in {e.currency for e in EXCHANGES.values()}:
        raise ValueError(f"{currency} isn't a supported currency.")
    if currency == "INR":
        return {d: {"currency": "INR", "rate": 1.0, "as_of": d.isoformat(), "source": None} for d in days}
    if not days:
        return {}
    start = int(datetime.combine(days[0] - timedelta(days=10), datetime.min.time(), timezone.utc).timestamp())
    end = int(datetime.combine(days[-1] + timedelta(days=1), datetime.min.time(), timezone.utc).timestamp())
    chart = _chart(f"{currency}INR=X", {"period1": start, "period2": end})
    rows = _rows(chart) if chart else []
    dates = [r["d"] for r in rows]
    rates: Dict[date, Optional[Dict]] = {}
    for day in days:
        i = bisect_right(dates, day.isoformat())
        # A gap longer than a holiday week means there's no rate to trust for that day
        fresh = i and (day - date.fromisoformat(dates[i - 1])).days <= 10
        rates[day] = {"currency": currency, "rate": rows[i - 1]["c"], "as_of": dates[i - 1], "source": SOURCE} if fresh else None
    return rates


def fx_rate(currency: str, day: date) -> Optional[Dict]:
    """Rupees per unit of a currency on one day, or None when there's no rate for it."""
    return fx_rates(currency, [day])[day]


def looks_like_isin(text: str) -> bool:
    return bool(re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}\d", text.strip().upper()))
