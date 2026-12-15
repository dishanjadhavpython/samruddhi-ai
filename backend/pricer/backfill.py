#!/usr/bin/env python3
"""
One-off history backfill for price_bars_daily: about two years of daily bars
or NAVs for everything that is held or watched, or for the symbols given.

Adding an instrument in the app already does this for it; run this after
loading seed data or restoring a database. Safe to re-run: every row is an upsert.

Usage:
    cd backend/pricer
    uv run backfill.py
    uv run backfill.py RELIANCE MF122639 AAPL.US
"""

import argparse
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv(override=True)

from src import Database

from refresh_prices import load_targets, price_symbols


def main():
    parser = argparse.ArgumentParser(description="Backfill daily price history")
    parser.add_argument("symbols", nargs="*", help="symbols to fill (default: everything held or watched)")
    args = parser.parse_args()

    db = Database()
    symbols = args.symbols or [t["symbol"] for t in load_targets(db)]
    if not symbols:
        print("Nothing is held or watched yet.")
        return
    print(f"Filling {len(symbols)} instruments...")
    result = price_symbols(db, symbols, datetime.now(timezone.utc))
    for part in ("prices", "global", "navs", "nav_history"):
        for symbol, outcome in result.get(part, {}).items():
            print(f"  {part:<12} {symbol:<14} {outcome}")


if __name__ == "__main__":
    main()
