"""
Tests for src/performance.py (no AWS).

    uv run test_performance.py
"""

import sys
from datetime import date, timedelta

from src.performance import compute, own_asset_series
from src.returns import Series, Txn, xirr

START = date(2024, 1, 1)
TODAY = date(2026, 1, 1)


def daily(start, end, fn):
    out, d = [], start
    while d <= end:
        if d.weekday() < 5:
            out.append((d, fn((d - start).days)))
        d += timedelta(days=1)
    return Series.of(out)


# A fund that grows 10% a year
FUND = daily(date(2023, 1, 2), TODAY, lambda n: 50 * 1.1 ** (n / 365))


def test_a_fund_growing_10_percent_a_year_has_a_10_percent_xirr():
    txns = [Txn("buy", START, "NIFTYBEES", 100, FUND.at(START))]
    result = compute(txns, {"NIFTYBEES": FUND.at(TODAY)}, {"NIFTYBEES": FUND}, TODAY, "all")
    assert result["available"] and abs(result["summary"]["xirr"] - 0.10) < 1e-3, result["summary"]
    assert "benchmark" not in result and result["series"]["fields"] == ["d", "value", "invested"]


def test_under_a_year_shows_no_xirr():
    day = TODAY - timedelta(days=200)
    txns = [Txn("buy", day, "NIFTYBEES", 10, FUND.at(day))]
    result = compute(txns, {"NIFTYBEES": FUND.at(TODAY)}, {"NIFTYBEES": FUND}, TODAY, "all")
    assert result["summary"]["xirr"] is None and result["summary"]["abs_return_pct"] > 0


def test_a_new_own_asset_does_not_cut_the_chart_short():
    bought, valued = date(2024, 6, 3), date(2025, 12, 31)
    txns = [Txn("buy", START, "NIFTYBEES", 10, FUND.at(START)), Txn("buy", bought, "OWN-SHOP", 1, 100000.0)]
    values = own_asset_series(Series.of([(valued, 150000.0)]), [t for t in txns if t.symbol == "OWN-SHOP"])
    assert (values.at(bought), values.at(date(2025, 6, 1)), values.at(TODAY)) == (100000.0, 100000.0, 150000.0)
    result = compute(txns, {"NIFTYBEES": FUND.at(TODAY), "OWN-SHOP": 150000.0}, {"NIFTYBEES": FUND, "OWN-SHOP": values}, TODAY, "all")
    assert result["coverage"]["holdings_measured"] == 2
    rows = {d: value for d, value, _ in result["series"]["rows"]}
    assert min(rows) == START.isoformat(), "the fund's history before the shop was bought is kept"
    before = [v for d, v in rows.items() if d < bought.isoformat()]
    after = [v for d, v in rows.items() if d >= bought.isoformat()]
    assert max(before) < 100000 < min(after), "the shop counts from the day it was bought"


def test_the_chart_waits_for_a_price_of_something_already_held():
    listed = date(2025, 6, 2)
    late = Series.of([(listed, 120.0), (TODAY, 130.0)])
    txns = [Txn("buy", START, "NIFTYBEES", 10, FUND.at(START)), Txn("buy", START, "NEWCO", 10, 100.0)]
    result = compute(txns, {"NIFTYBEES": FUND.at(TODAY), "NEWCO": 130.0}, {"NIFTYBEES": FUND, "NEWCO": late}, TODAY, "all")
    assert result["series"]["rows"][0][0] >= listed.isoformat(), result["series"]["rows"][0]


def test_unknown_cost_and_unpriced_holdings_are_left_out_and_listed():
    txns = [
        Txn("buy", START, "NIFTYBEES", 10, FUND.at(START)),
        Txn("opening_balance", START, "OLDFUND", 5, None),
        Txn("buy", START, "NOPRICE", 5, 100),
    ]
    result = compute(txns, {"NIFTYBEES": FUND.at(TODAY), "NOPRICE": None}, {"NIFTYBEES": FUND}, TODAY)
    reasons = {e["symbol"]: e["reason"] for e in result["coverage"]["excluded"]}
    assert reasons == {"OLDFUND": "unknown_cost", "NOPRICE": "no_prices"}
    assert result["coverage"]["holdings_measured"] == 1
    assert [h["symbol"] for h in result["holdings"]] == ["NIFTYBEES"]


def test_sales_and_dividends_count_towards_the_gain():
    mid = date(2025, 1, 1)
    txns = [Txn("buy", START, "NIFTYBEES", 10, 50.0), Txn("sell", mid, "NIFTYBEES", 5, 60.0),
            Txn("dividend", mid, "NIFTYBEES", amount=10.0)]
    result = compute(txns, {"NIFTYBEES": 70.0}, {"NIFTYBEES": FUND}, TODAY, "all")
    s = result["summary"]
    assert s["paid_in"] == 500 and s["paid_out"] == 310 and s["market_value"] == 350
    assert s["gain"] == 160 and abs(s["abs_return_pct"] - 0.32) < 1e-9
    assert s["realised"] == 50 and s["dividends"] == 10
    expected = xirr([(START, -500.0), (mid, 310.0), (TODAY, 350.0)])
    assert abs(s["xirr"] - expected) < 1e-6


def test_chart_starts_when_every_holding_has_prices_and_respects_the_range():
    txns = [Txn("buy", START, "NIFTYBEES", 10, FUND.at(START))]
    result = compute(txns, {"NIFTYBEES": FUND.at(TODAY)}, {"NIFTYBEES": FUND}, TODAY, "3m")
    rows = result["series"]["rows"]
    assert rows[0][0] >= (TODAY - timedelta(days=92)).isoformat() and rows[-1][0] == "2026-01-01"
    value, invested = rows[-1][1:]
    assert abs(value - 10 * FUND.at(TODAY)) < 0.01 and invested == round(10 * FUND.at(START), 2)
    assert len(compute(txns, {"NIFTYBEES": FUND.at(TODAY)}, {"NIFTYBEES": FUND}, TODAY, "all")["series"]["rows"]) <= 401


def test_no_transactions():
    assert compute([], {}, {}, TODAY)["available"] is False


def main():
    tests = [(name, fn) for name, fn in globals().items() if name.startswith("test_") and callable(fn)]
    failures = 0
    for name, fn in tests:
        try:
            fn()
            print(f"PASS {name}")
        except AssertionError as e:
            failures += 1
            print(f"FAIL {name}: {e}")
        except Exception as e:
            failures += 1
            print(f"ERROR {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - failures}/{len(tests)} passed")
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()
