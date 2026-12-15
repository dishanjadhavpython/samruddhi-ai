"""
Pricer: prices, daily bars, mutual-fund NAVs, fund search data and portfolio snapshots.

backend/pricer is the only writer of market prices
(backend/test_price_writers.py enforces this). Every price is stored with
prev_close, price_as_of, price_source and price_status:

  ok       fresh
  held     the new price moved more than 20% from the previous close; the old
           price stays until a later run sees the same value again (within 2%)
  stale    price_as_of is older than STALE_AFTER
  missing  no price yet

What gets priced: every listing or fund that somebody holds or watches.
Adding one prices it straight away (price_symbols). People's own assets
(owner_clerk_user_id set) are never touched: only their owner values them.

current_price and daily bars are always in rupees. A foreign listing also keeps
its price in its own currency and the exchange rate used (native_price, fx_rate).

During the session, Indian exchange prices are 15 minutes delayed on purpose:
the price is the close of the newest 5-minute bar that ended at least DELAY ago,
whatever the source's own delay. The same delayed prices go to DynamoDB
(src/market_live.py) for GET /api/market/snapshot. Foreign listings are priced
once a day from completed sessions only.
"""

import logging
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

from src import market_live
from src.catalogue import Exchange, exchange_for_ticker, is_foreign
from src.market_session import IST, holidays_between

from sources import (
    AMFI_FUND_HOUSES, AMFI_HISTORY_DAYS, Bar, IntradayBar, Nav, fetch_amfi_file, fetch_amfi_nav_history,
    fetch_yahoo_daily, fetch_yahoo_intraday, parse_amfi_navs, parse_amfi_schemes,
)

logger = logging.getLogger(__name__)

SESSION_CLOSE = time(15, 30)
BARS_FINAL_AFTER = time(15, 45)  # today's daily bar is final after this
SETTLE = timedelta(minutes=30)  # a foreign session's bar is final this long after its close
MAX_JUMP = 0.20
CONFIRM_TOLERANCE = 0.02
STALE_AFTER = timedelta(days=4)  # a weekend plus a holiday
DELAY = timedelta(minutes=market_live.DELAY_MINUTES)
BAR = timedelta(minutes=market_live.BAR_MINUTES)
HISTORY = "2y"  # daily bars stored when an instrument is added
HISTORY_DAYS = 730

YAHOO = "yahoo"
AMFI = "amfi"


@dataclass
class PriceUpdate:
    symbol: str
    status: str  # "ok" or "held"
    price: Optional[float]  # the new current_price in rupees; None when held
    prev_close: Optional[float]
    as_of: datetime
    source: str
    held_price: Optional[float] = None
    native_price: Optional[float] = None  # in the listing's own currency, foreign listings only
    fx_rate: Optional[float] = None  # rupees per unit of that currency


# ---------------------------------------------------------------------------
# Decisions (pure functions, unit-tested in test_simple.py)
# ---------------------------------------------------------------------------

def bar_as_of(trade_date: date, now: datetime) -> datetime:
    """When a daily bar's close was the price: now while that session is open, else the close."""
    close_at = datetime.combine(trade_date, SESSION_CLOSE, IST)
    return min(now, close_at)


@dataclass
class Quote:
    """The latest price that may be shown now, from today's 5-minute bars."""
    price: float
    as_of: datetime  # end of the bar it comes from
    day_open: Optional[float]
    day_high: Optional[float]
    day_low: Optional[float]


def shown_bars(bars: List[IntradayBar], now: datetime) -> List[IntradayBar]:
    """Today's 5-minute bars that ended at least DELAY ago."""
    today = now.astimezone(IST).date()
    return [b for b in bars if b.start.astimezone(IST).date() == today and b.start + BAR <= now - DELAY]


def delayed_quote(bars: List[IntradayBar], now: datetime) -> Optional[Quote]:
    shown = shown_bars(bars, now)
    if not shown:
        return None
    highs = [b.high for b in shown if b.high is not None]
    lows = [b.low for b in shown if b.low is not None]
    return Quote(
        price=shown[-1].close,
        as_of=shown[-1].start + BAR,
        day_open=shown[0].open,
        day_high=max(highs) if highs else None,
        day_low=min(lows) if lows else None,
    )


def apply_delay(bars: List[Bar], quote: Optional[Quote], now: datetime) -> Tuple[List[Bar], Optional[datetime]]:
    """Daily bars as they may be shown now, and the as-of time of the last one if it changed.

    Until today's bar is final (BARS_FINAL_AFTER, which is also when the delay
    runs out), today's in-progress bar gives way to the delayed quote, or is
    dropped when there isn't one yet, so nothing fresher than DELAY is stored.
    """
    local = now.astimezone(IST)
    if not bars or bars[-1].trade_date != local.date() or local.time() >= BARS_FINAL_AFTER:
        return bars, None
    if quote is None:
        return bars[:-1], None
    today = replace(bars[-1], open=quote.day_open, high=quote.day_high, low=quote.day_low, close=quote.price, adj_close=quote.price)
    return bars[:-1] + [today], quote.as_of


def decide_price(symbol: str, bars: List[Bar], stored: Dict, now: datetime,
                 as_of: Optional[datetime] = None) -> Optional[PriceUpdate]:
    """Turn a ticker's recent daily bars into a price update, applying the ±20% hold."""
    if not bars:
        return None
    latest = bars[-1]
    prev_close = bars[-2].close if len(bars) >= 2 else None
    as_of = as_of or bar_as_of(latest.trade_date, now)

    # The very first price has nothing to fall back on, so it can't be held
    if stored.get("current_price") and prev_close and abs(latest.close / prev_close - 1) > MAX_JUMP:
        held = stored.get("held_price")
        confirmed = (
            stored.get("price_status") == "held"
            and held
            and abs(latest.close / held - 1) <= CONFIRM_TOLERANCE
        )
        if not confirmed:
            return PriceUpdate(symbol, "held", None, prev_close, as_of, YAHOO, held_price=latest.close)

    return PriceUpdate(symbol, "ok", latest.close, prev_close, as_of, YAHOO)


def decide_nav(symbol: str, nav: Nav, previous_nav: Optional[float]) -> PriceUpdate:
    """A NAV is the fund's official daily price, so it is never held."""
    as_of = datetime.combine(nav.nav_date, time(0, 0), IST)
    return PriceUpdate(symbol, "ok", nav.nav, previous_nav, as_of, AMFI)


def final_bars(bars: List[Bar], now: datetime) -> List[Bar]:
    """Bars safe to store: finished sessions only (today's once the market has closed)."""
    local = now.astimezone(IST)
    today = local.date()
    return [b for b in bars if b.trade_date < today or (b.trade_date == today and local.time() >= BARS_FINAL_AFTER)]


def finished_bars(bars: List[Bar], exchange: Exchange, now: datetime) -> List[Bar]:
    """A foreign listing's bars, without the session that is still trading."""
    def settled(day: date) -> bool:
        return now >= datetime.combine(day, exchange.close, ZoneInfo(exchange.timezone)) + SETTLE

    return [b for b in bars if settled(b.trade_date)]


def rate_on(rates: List[Bar], day: date) -> Optional[float]:
    """The exchange rate on a day: that day's close, or the last one before it."""
    i = bisect_right([r.trade_date for r in rates], day)
    return rates[i - 1].close if i else None


def to_rupees(bars: List[Bar], rates: List[Bar], divisor: int = 1) -> List[Bar]:
    """Bars in rupees, each at its own day's exchange rate. Days before the first known rate are dropped."""
    converted = []
    for bar in bars:
        rate = rate_on(rates, bar.trade_date)
        if rate is None:
            continue

        def rupees(value: Optional[float]) -> Optional[float]:
            return None if value is None else value * rate / divisor

        converted.append(replace(bar, open=rupees(bar.open), high=rupees(bar.high), low=rupees(bar.low),
                                 close=rupees(bar.close), adj_close=rupees(bar.adj_close)))
    return converted


def decide_foreign_price(symbol: str, native: List[Bar], rates: List[Bar], exchange: Exchange,
                         stored: Dict) -> Tuple[Optional[PriceUpdate], List[Bar]]:
    """The latest completed close in rupees, and the rupee bars behind it."""
    bars = to_rupees(native, rates, exchange.divisor)
    if not bars:
        return None, []
    latest = bars[-1].trade_date
    as_of = datetime.combine(latest, exchange.close, ZoneInfo(exchange.timezone))
    update = decide_price(symbol, bars, stored, as_of, as_of=as_of)
    update.native_price = native[-1].close / exchange.divisor
    update.fx_rate = rate_on(rates, latest)
    return update, bars


def is_stale(as_of: Optional[datetime], now: datetime) -> bool:
    return as_of is None or now - as_of > STALE_AFTER


# ---------------------------------------------------------------------------
# Database access (Aurora Data API via the shared Database class)
# ---------------------------------------------------------------------------

def _param(name: str, value) -> Dict:
    if value is None:
        return {"name": name, "value": {"isNull": True}}
    if isinstance(value, bool):
        return {"name": name, "value": {"booleanValue": value}}
    if isinstance(value, int):
        return {"name": name, "value": {"longValue": value}}
    if isinstance(value, float):
        return {"name": name, "value": {"stringValue": repr(round(value, 6))}}
    if isinstance(value, (date, datetime)):
        return {"name": name, "value": {"stringValue": value.isoformat()}}
    return {"name": name, "value": {"stringValue": str(value)}}


def _params(**values) -> List[Dict]:
    return [_param(name, value) for name, value in values.items()]


def _float(value) -> Optional[float]:
    return float(value) if value not in (None, "") else None


def _timestamp(value) -> Optional[datetime]:
    """Data API returns TIMESTAMPTZ as a UTC string without an offset."""
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def load_targets(db, symbols: Optional[List[str]] = None) -> List[Dict]:
    """Listings and funds somebody holds or watches, or exactly the given symbols. Never people's own assets."""
    rows = db.query_raw(
        """
        SELECT i.symbol, i.yahoo_ticker, i.amfi_scheme_code, i.current_price, i.prev_close,
               i.price_as_of::text AS price_as_of, i.price_source, i.price_status, i.held_price
        FROM instruments i
        WHERE i.owner_clerk_user_id IS NULL
          AND (i.yahoo_ticker IS NOT NULL OR i.amfi_scheme_code IS NOT NULL)
          AND CASE WHEN CAST(:symbols AS text) IS NULL
                   THEN EXISTS (SELECT 1 FROM positions p WHERE p.symbol = i.symbol)
                     OR EXISTS (SELECT 1 FROM watchlist w WHERE w.symbol = i.symbol)
                   ELSE i.symbol = ANY(string_to_array(:symbols, ',')) END
        ORDER BY i.symbol
        """,
        _params(symbols=",".join(symbols) if symbols is not None else None),
    )
    for row in rows:
        row["held_price"] = _float(row.get("held_price"))
        row["current_price"] = _float(row.get("current_price"))
        row["price_as_of"] = _timestamp(row.get("price_as_of"))
    return rows


def write_price(db, update: PriceUpdate) -> None:
    if update.status == "held":
        db.execute_raw(
            "UPDATE instruments SET price_status = 'held', held_price = :held::numeric WHERE symbol = :symbol",
            _params(held=update.held_price, symbol=update.symbol),
        )
        return
    db.execute_raw(
        """
        UPDATE instruments
        SET current_price = :price::numeric, prev_close = :prev_close::numeric,
            native_price = :native_price::numeric, fx_rate = :fx_rate::numeric,
            price_as_of = :as_of::timestamptz, price_source = :source,
            price_status = 'ok', held_price = NULL
        WHERE symbol = :symbol AND owner_clerk_user_id IS NULL
        """,
        _params(price=update.price, prev_close=update.prev_close, native_price=update.native_price,
                fx_rate=update.fx_rate, as_of=update.as_of, source=update.source, symbol=update.symbol),
    )


def write_bars(db, symbol: str, bars: List[Bar], source: str) -> int:
    if not bars:
        return 0
    sql = """
        INSERT INTO price_bars_daily (symbol, trade_date, open, high, low, close, adj_close, volume, source)
        VALUES (:symbol, :trade_date::date, :open::numeric, :high::numeric, :low::numeric,
                :close::numeric, :adj_close::numeric, :volume, :source)
        ON CONFLICT (symbol, trade_date) DO UPDATE SET
            open = EXCLUDED.open, high = EXCLUDED.high, low = EXCLUDED.low, close = EXCLUDED.close,
            adj_close = EXCLUDED.adj_close, volume = EXCLUDED.volume, source = EXCLUDED.source,
            ingested_at = NOW()
    """
    parameter_sets = [
        _params(symbol=symbol, trade_date=b.trade_date, open=b.open, high=b.high, low=b.low,
                close=b.close, adj_close=b.adj_close, volume=b.volume, source=source)
        for b in bars
    ]
    client = db.client
    for start in range(0, len(parameter_sets), 200):
        client.client.batch_execute_statement(
            resourceArn=client.cluster_arn, secretArn=client.secret_arn, database=client.database,
            sql=sql, parameterSets=parameter_sets[start:start + 200],
        )
    return len(parameter_sets)


def previous_bar_close(db, symbol: str, before: date) -> Optional[float]:
    rows = db.query_raw(
        """
        SELECT close FROM price_bars_daily
        WHERE symbol = :symbol AND trade_date < :before::date
        ORDER BY trade_date DESC LIMIT 1
        """,
        _params(symbol=symbol, before=before),
    )
    return _float(rows[0]["close"]) if rows else None


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------

def refresh_exchange_prices(db, now: datetime, targets: Optional[List[Dict]] = None, period: str = "10d") -> Dict[str, Any]:
    """Batched Yahoo downloads (daily and 5-minute bars) for every NSE and BSE target.

    Writes delayed prices to Aurora, then publishes the same prices to DynamoDB.
    """
    targets = load_targets(db) if targets is None else targets
    targets = [t for t in targets if t.get("yahoo_ticker") and not is_foreign(t["yahoo_ticker"])]
    tickers = [t["yahoo_ticker"] for t in targets]
    bars_by_ticker = fetch_yahoo_daily(tickers, period=period)
    try:
        intraday = fetch_yahoo_intraday(tickers)
    except Exception as e:
        # Without 5-minute bars, today's price waits (apply_delay drops the in-progress bar)
        logger.error(f"Yahoo intraday download failed: {e}")
        intraday = {}

    results: Dict[str, str] = {}
    live: List[Dict] = []
    for target in targets:
        symbol, ticker = target["symbol"], target["yahoo_ticker"]
        bars = bars_by_ticker.get(ticker, [])
        try:
            quote = delayed_quote(intraday.get(ticker, []), now)
            shown, as_of = apply_delay(bars, quote, now)
            update = decide_price(symbol, shown, target, now, as_of=as_of)
            if update is None:
                results[symbol] = "no data"
                logger.warning(f"{symbol}: no Yahoo data for {ticker}")
                continue
            write_price(db, update)
            stored = write_bars(db, symbol, final_bars(bars, now), YAHOO)
            if update.status == "held":
                results[symbol] = _held(update)
                continue  # DynamoDB keeps the last confirmed price
            results[symbol] = f"{update.price} ({stored} bars)"
            live.append(_live_item(symbol, update, quote, now))
        except Exception as e:
            logger.error(f"{symbol}: price refresh failed: {e}")
            results[symbol] = f"error: {e}"

    return {"prices": results, "live": publish_live(live, now)}


def _held(update: PriceUpdate) -> str:
    logger.warning(f"{update.symbol}: {update.held_price} is >20% from {update.prev_close}; held for confirmation")
    return f"held {update.held_price} (prev close {update.prev_close})"


def refresh_global_prices(db, now: datetime, targets: Optional[List[Dict]] = None, period: str = "10d") -> Dict[str, str]:
    """Foreign listings: the last completed close, in rupees at that day's exchange rate."""
    targets = load_targets(db) if targets is None else targets
    targets = [t for t in targets if is_foreign(t.get("yahoo_ticker"))]
    if not targets:
        return {}
    exchanges = {t["symbol"]: exchange_for_ticker(t["yahoo_ticker"]) for t in targets}
    pairs = {e.currency: f"{e.currency}INR=X" for e in exchanges.values()}
    downloaded = fetch_yahoo_daily([t["yahoo_ticker"] for t in targets] + list(pairs.values()), period=period)

    results: Dict[str, str] = {}
    for target in targets:
        symbol, exchange = target["symbol"], exchanges[target["symbol"]]
        try:
            native = finished_bars(downloaded.get(target["yahoo_ticker"], []), exchange, now)
            rates = downloaded.get(pairs[exchange.currency], [])
            update, bars = decide_foreign_price(symbol, native, rates, exchange, target)
            if update is None:
                results[symbol] = "no data"
                logger.warning(f"{symbol}: no price or no {exchange.currency} rate")
                continue
            write_price(db, update)
            stored = write_bars(db, symbol, bars, YAHOO)
            results[symbol] = _held(update) if update.status == "held" else (
                f"{update.price:.2f} ({exchange.currency} {update.native_price:.2f} at {update.fx_rate:.4f}, {stored} bars)")
        except Exception as e:
            logger.error(f"{symbol}: price refresh failed: {e}")
            results[symbol] = f"error: {e}"
    return results


def _live_item(symbol: str, update: PriceUpdate, quote: Optional[Quote], now: datetime) -> Dict:
    today = quote is not None and update.as_of == quote.as_of  # the day range only while the quote is the price
    return market_live.latest_item(
        symbol, price=update.price, prev_close=update.prev_close, as_of=update.as_of,
        source=update.source, updated_at=now,
        day_open=quote.day_open if today else None,
        day_high=quote.day_high if today else None,
        day_low=quote.day_low if today else None,
    )


def publish_live(live: List[Dict], now: datetime) -> str:
    """Write the delayed prices to DynamoDB. A failure here never undoes the Aurora prices."""
    try:
        today = now.astimezone(IST).date()
        holidays = holidays_between(today - timedelta(days=7), today + timedelta(days=60))
        written = market_live.write_latest(live + [market_live.meta_item(holidays, YAHOO, now)])
        return f"{written - 1} prices"
    except Exception as e:
        logger.error(f"Publishing to DynamoDB failed: {e}")
        return f"error: {e}"


def refresh_navs(db, navs: Dict[str, Nav], targets: List[Dict]) -> Dict[str, str]:
    """Store the latest NAV of every given fund."""
    results: Dict[str, str] = {}
    for target in targets:
        symbol = target["symbol"]
        nav = navs.get(target["amfi_scheme_code"])
        if nav is None:
            results[symbol] = "no NAV from AMFI"
            logger.warning(f"{symbol}: no NAV for scheme {target['amfi_scheme_code']}")
            continue
        try:
            update = decide_nav(symbol, nav, previous_bar_close(db, symbol, nav.nav_date))
            write_price(db, update)
            write_bars(db, symbol, [Bar(nav.nav_date, None, None, None, nav.nav, nav.nav, None)], AMFI)
            results[symbol] = f"NAV {nav.nav} of {nav.nav_date}"
        except Exception as e:
            logger.error(f"{symbol}: NAV refresh failed: {e}")
            results[symbol] = f"error: {e}"
    return results


def refresh_funds(db, catalogue: bool) -> Dict[str, Any]:
    """The day's NAVs for held and watched funds and, with catalogue, every scheme for search."""
    text = fetch_amfi_file()
    targets = [t for t in load_targets(db) if t.get("amfi_scheme_code")]
    navs = parse_amfi_navs(text, (t["amfi_scheme_code"] for t in targets))
    body: Dict[str, Any] = {"navs": refresh_navs(db, navs, targets)}
    if catalogue:
        body["fund_schemes"] = db.fund_schemes.replace_current(current_schemes(parse_amfi_schemes(text)))
    return body


def current_schemes(schemes: List[Dict]) -> List[Dict]:
    """Schemes still publishing a NAV: AMFI's file keeps merged and matured ones for years."""
    newest = max((s["nav_date"] for s in schemes), default=None)
    if newest is None:
        return []
    cutoff = (date.fromisoformat(newest) - timedelta(days=30)).isoformat()
    return [s for s in schemes if s["nav_date"] >= cutoff]


def add_nav_history(db, target: Dict, fund_house: Optional[str], today: date, days: int = HISTORY_DAYS) -> int:
    """Past NAVs for one fund, from its fund house's history report (a few 90-day reports at a time)."""
    code = AMFI_FUND_HOUSES.get(fund_house or "")
    if code is None:
        logger.warning(f"{target['symbol']}: no AMFI code for fund house {fund_house!r}, so no history")
        return 0
    spans, end = [], today
    while end > today - timedelta(days=days):
        start = max(end - timedelta(days=AMFI_HISTORY_DAYS - 1), today - timedelta(days=days))
        spans.append((start, end))
        end = start - timedelta(days=1)
    scheme = target["amfi_scheme_code"]
    with ThreadPoolExecutor(4) as pool:
        reports = pool.map(lambda span: fetch_amfi_nav_history(code, *span, {scheme}), spans)
        navs = {n.nav_date: n.nav for report in reports for n in report}
    return write_bars(db, target["symbol"], [Bar(d, None, None, None, v, v, None) for d, v in sorted(navs.items())], AMFI)


def price_symbols(db, symbols: List[str], now: datetime) -> Dict[str, Any]:
    """Price newly added instruments now, with two years of history.

    Funds get the NAV already in fund_schemes first, so it shows at once, and
    their history after it.
    """
    targets = load_targets(db, symbols)
    body: Dict[str, Any] = {}
    if any(t.get("yahoo_ticker") and not is_foreign(t["yahoo_ticker"]) for t in targets):
        body.update(refresh_exchange_prices(db, now, targets, HISTORY))
    if any(is_foreign(t.get("yahoo_ticker")) for t in targets):
        body["global"] = refresh_global_prices(db, now, targets, HISTORY)
    funds = [t for t in targets if t.get("amfi_scheme_code")]
    if funds:
        schemes = {t["symbol"]: db.fund_schemes.find(t["amfi_scheme_code"]) or {} for t in funds}
        navs = {
            s["scheme_code"]: Nav(s["scheme_code"], float(s["nav"]), date.fromisoformat(s["nav_date"]))
            for s in schemes.values() if s.get("nav")
        }
        body["navs"] = refresh_navs(db, navs, funds)
        history = {}
        for target in funds:
            try:
                history[target["symbol"]] = add_nav_history(db, target, schemes[target["symbol"]].get("fund_house"),
                                                            now.astimezone(IST).date())
            except Exception as e:
                logger.error(f"{target['symbol']}: NAV history failed: {e}")
                history[target["symbol"]] = f"error: {e}"
        body["nav_history"] = history
        refresh_navs(db, navs, funds)  # again, now that the previous NAV is known
    return body


def mark_stale(db, now: datetime) -> None:
    db.execute_raw(
        "UPDATE instruments SET price_status = 'stale' "
        "WHERE price_status = 'ok' AND owner_clerk_user_id IS NULL AND price_as_of < :cutoff::timestamptz",
        _params(cutoff=now - STALE_AFTER),
    )
    db.execute_raw(
        "UPDATE instruments SET price_status = 'missing' "
        "WHERE owner_clerk_user_id IS NULL AND (current_price IS NULL OR current_price = 0)"
    )


def write_snapshots(db, now: datetime) -> int:
    """One row per user for today (IST): holdings value, cost basis and cash.

    invested_value is the holdings' cost basis from the transaction ledger;
    it stays NULL for a user while any holding has no known cost.
    """
    response = db.execute_raw(
        """
        INSERT INTO portfolio_snapshots (clerk_user_id, snap_date, market_value, invested_value, cash)
        SELECT a.clerk_user_id, :snap_date::date,
               COALESCE(SUM(h.value), 0),
               CASE WHEN SUM(h.unknown_cost) = 0 OR SUM(h.unknown_cost) IS NULL THEN COALESCE(SUM(h.cost), 0) END,
               COALESCE(SUM(a.cash_balance), 0)
        FROM accounts a
        LEFT JOIN (
            SELECT p.account_id, SUM(p.quantity * i.current_price) AS value, SUM(p.cost_basis) AS cost,
                   SUM(CASE WHEN p.cost_basis IS NULL THEN 1 ELSE 0 END) AS unknown_cost
            FROM positions p JOIN instruments i ON i.symbol = p.symbol
            GROUP BY p.account_id
        ) h ON h.account_id = a.id
        GROUP BY a.clerk_user_id
        ON CONFLICT (clerk_user_id, snap_date) DO UPDATE SET
            market_value = EXCLUDED.market_value, invested_value = EXCLUDED.invested_value, cash = EXCLUDED.cash
        """,
        _params(snap_date=now.astimezone(IST).date()),
    )
    return response.get("numberOfRecordsUpdated", 0)
