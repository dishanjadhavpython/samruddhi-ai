"""
Pricer Lambda Handler

Scheduled by terraform/9_pricer (gated behind `enable_scheduler`), in IST:

  global    06:45 Mon-Sat: foreign listings' last completed close, in rupees
  intraday  every 5 minutes, 09:15-15:45 Mon-Fri: NSE and BSE prices, 15
            minutes delayed, to Aurora and DynamoDB
  eod       16:15 Mon-Fri: prices plus today's final daily bars, NAVs and
            portfolio snapshots
  nav       23:30 Mon-Fri: AMFI publishes the day's NAVs by 23:00, so NAVs
            and snapshots again, and the scheme list behind fund search

Started by the API when somebody adds something:

  symbols   {"mode": "symbols", "symbols": ["RELIANCE"]}: a price and two
            years of history straight away

The mode comes from the event; a manual invoke with no mode runs "intraday".
The pricer never queues analysis jobs: those run only when a user asks
(POST /api/analyze).
"""

import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

try:
    from dotenv import load_dotenv

    load_dotenv(override=True)
except ImportError:
    pass

from src import Database
from src.catalogue import SYMBOL_PATTERN

from refresh_prices import (
    mark_stale, price_symbols, refresh_exchange_prices, refresh_funds, refresh_global_prices, write_snapshots,
)

logger = logging.getLogger()
logger.setLevel(logging.INFO)

MODES = ("intraday", "eod", "nav", "global", "symbols")
MAX_NEW = 50  # symbols per "symbols" run


def run(mode: str, db, now: datetime, symbols: Optional[List[str]] = None) -> Dict[str, Any]:
    body: Dict[str, Any] = {"mode": mode, "ran_at": now.isoformat()}
    if mode == "symbols":
        body.update(price_symbols(db, symbols or [], now))
        return body
    if mode in ("intraday", "eod"):
        body.update(refresh_exchange_prices(db, now))
    if mode == "global":
        body["global"] = refresh_global_prices(db, now)
    if mode in ("eod", "nav"):
        body.update(refresh_funds(db, catalogue=mode == "nav"))
        body["snapshots"] = write_snapshots(db, now)
    mark_stale(db, now)
    return body


def handler(event, context):
    """Lambda entrypoint."""
    event = event or {}
    mode = event.get("mode", "intraday")
    if mode not in MODES:
        return {"statusCode": 400, "body": json.dumps({"error": f"mode must be one of {MODES}"})}
    symbols = event.get("symbols")
    if mode == "symbols" and not (
        isinstance(symbols, list) and 0 < len(symbols) <= MAX_NEW
        and all(isinstance(s, str) and SYMBOL_PATTERN.match(s) for s in symbols)
    ):
        return {"statusCode": 400, "body": json.dumps({"error": f"symbols must be a list of 1 to {MAX_NEW} symbols"})}

    try:
        body = run(mode, Database(), datetime.now(timezone.utc), symbols)
        logger.info(f"Pricer {mode} run: {json.dumps(body)}")
        return {"statusCode": 200, "body": json.dumps(body)}
    except Exception as e:
        logger.error(f"Pricer {mode} run failed: {e}", exc_info=True)
        # Raise so the failure shows in the Lambda Errors metric and CloudWatch alarms
        raise


if __name__ == "__main__":
    # Local run against the real database: uv run lambda_handler.py [intraday|eod|nav|global|symbols SYMBOL ...]
    import sys

    chosen = sys.argv[1] if len(sys.argv) > 1 else "intraday"
    result = handler({"mode": chosen, "symbols": sys.argv[2:] or None}, None)
    print(f"Status Code: {result['statusCode']}")
    print(json.dumps(json.loads(result["body"]), indent=2))
