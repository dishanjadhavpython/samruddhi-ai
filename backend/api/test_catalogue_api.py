"""
Integration test for search, adding, own assets, the watchlist and the company
page, against the real Aurora database, the deployed pricer and Yahoo search.

Runs the FastAPI app in-process as two throwaway users, so it can check that
one person's own assets never reach another, then deletes both users.
Listings it adds (Apple and others) stay in the shared catalogue, as they would
for anyone.

    uv run test_catalogue_api.py
"""

import sys
import time
import uuid
from datetime import date, timedelta

from fastapi.testclient import TestClient

import lookup
from main import app, db, get_current_user_id

RUN = uuid.uuid4().hex[:10]
ASHA, RAVI = f"test_catalogue_a_{RUN}", f"test_catalogue_r_{RUN}"
current = {"user": ASHA}
app.dependency_overrides[get_current_user_id] = lambda: current["user"]
client = TestClient(app)
failures = []


def check(name, condition, detail=""):
    print(f"{'PASS' if condition else 'FAIL'} {name}{'' if condition else f': {str(detail)[:600]}'}")
    if not condition:
        failures.append(name)


def search(q):
    return client.get("/api/search", params={"q": q}).json()


def priced(symbol, seconds=45):
    """Poll as the browser does, until the pricer has been."""
    started = time.time()
    while time.time() - started < seconds:
        row = client.get(f"/api/instruments/{symbol}").json()
        if row.get("current_price") and row.get("price_status") == "ok":
            print(f"    {symbol}: ₹{row['current_price']:,.2f} as of {row['price_as_of']} after {time.time() - started:.0f}s")
            return row
        time.sleep(1.5)
    return row


def main() -> None:
    for user in (ASHA, RAVI):
        db.users.create_user(user, display_name="Catalogue test", years_until_retirement=20, target_retirement_income=600000)
    try:
        run()
    finally:
        for user in (ASHA, RAVI):
            db.users.db.delete("users", "clerk_user_id = :id", {"id": user})
        left = db.query_raw("SELECT COUNT(*) AS n FROM instruments WHERE owner_clerk_user_id IN (:a, :r)",
                            [{"name": "a", "value": {"stringValue": ASHA}}, {"name": "r", "value": {"stringValue": RAVI}}])[0]["n"]
        print(f"\nCleaned up both test users (own assets left: {left})")
    print(f"\n{'All checks passed' if not failures else f'{len(failures)} failed: {failures}'}")
    sys.exit(1 if failures else 0)


def run() -> None:
    account = client.post("/api/accounts", json={"account_name": "Demat", "cash_balance": 0, "account_type": "demat"}).json()["id"]

    # --- search
    body = search("reliance industries")
    top = body["results"][0]
    check("a company name finds its NSE listing first", top["symbol"] == "RELIANCE" and not body["partial"], body)
    bse = next((r for r in search("swadeshi polytex")["results"] if r["symbol"].endswith(".BO")), None)
    check("a BSE-only company is found", bse is not None and bse["exchange"] == "BSE", search("swadeshi polytex"))
    fund = next((r for r in search("parag parikh flexi cap direct")["results"] if r["symbol"] == "MF122639"), None)
    check("a fund is found by its name", fund is not None and fund["exchange"] == "AMFI", search("parag parikh flexi cap direct"))
    apple = search("apple")["results"][0]
    check("a US company is found", apple["symbol"] == "AAPL.US" and apple["currency"] == "USD", apple)
    by_isin = search("INE009A01021")["results"]
    check("an ISIN finds one company", [r["symbol"] for r in by_isin] == ["INFY"], by_isin)
    check("one letter searches nothing", search("a")["results"] == [])
    check("wildcards are ordinary characters", all("%" in r["name"] for r in search("%%")["results"]), search("%%"))

    real = lookup._get
    lookup._get = lambda *a, **k: (_ for _ in ()).throw(lookup.LookupUnavailable("down"))
    down = search("parag parikh liquid")
    lookup._get = real
    check("an outage is said out loud, with the funds that were found", down["partial"] and down["message"] and down["results"], down)

    # --- adding
    r = client.post("/api/instruments", json={"ref": "yahoo:RELIANCE.NS"}).json()
    check("RELIANCE is an energy share", r["instrument_type"] == "stock" and r["allocation_sectors"] == {"energy": 100}, r)
    for result, currency in ((bse, "INR"), (fund, "INR"), (apple, "USD")):
        if result:
            client.post("/api/instruments", json={"ref": result["ref"]})
            row = priced(result["symbol"])
            check(f"{result['symbol']} is priced straight away", row.get("current_price") and row["currency"] == currency, row)
    row = client.get("/api/instruments/AAPL.US").json()
    check("a US price is in rupees, with its dollars and rate",
          row["native_price"] and abs(row["current_price"] - row["native_price"] * row["fx_rate"]) < 0.5, row)
    check("AMFI's category classifies the fund", client.get("/api/instruments/MF122639").json()["allocation_asset_class"] == {"equity": 100})
    for bad in ("yahoo:NOSUCHCOMPANY.NS", "amfi:99999999", "symbol:TCS", "yahoo:^NSEI"):
        check(f"{bad} is refused", client.post("/api/instruments", json={"ref": bad}).status_code == 400)
    r = client.post("/api/positions", json={"account_id": account, "symbol": "ZZTYPED", "quantity": 1})
    check("a typed symbol nobody picked is refused, in plain words", r.status_code == 400 and "Search for it" in r.json()["detail"], r.text)

    # --- holding and buying
    r = client.post("/api/positions", json={"account_id": account, "symbol": "MF122639", "quantity": 100.5})
    check("a fund can be held", r.status_code == 200 and float(r.json()["cost_basis"]) > 0, r.text)
    r = client.post("/api/transactions", json={"account_id": account, "txn_type": "buy", "trade_date": "2026-03-02", "symbol": "AAPL.US",
                                               "quantity": 2, "native_price": 250, "fx_rate": 91.5})
    check("a buy in dollars is stored in rupees", r.status_code == 200 and r.json()["price"] == 22875 and r.json()["native_price"] == 250, r.text)
    r = client.post("/api/transactions", json={"account_id": account, "txn_type": "buy", "trade_date": "2026-03-03", "symbol": "AAPL.US",
                                               "quantity": 1, "native_price": 251})
    check("without a rate, that day's is used", r.status_code == 200 and 70 < (r.json()["fx_rate"] or 0) < 120, r.text)
    fx = client.get("/api/fx", params={"currency": "USD", "on": "2026-03-01"}).json()
    check("a Sunday's rate is Friday's", fx["as_of"] == "2026-02-27" and fx["rate"], fx)

    # --- own assets
    today, last_year = date.today().isoformat(), (date.today() - timedelta(days=400)).isoformat()
    r = client.post("/api/own-assets", json={"name": f"Sharma Traders {RUN}", "kind": "private_company", "value": 500000, "valued_on": today})
    own = r.json()
    check("a private company can be added", r.status_code == 201 and own["own"] and own["current_price"] == 500000, r.text)
    check("it never says whose it is", "owner_clerk_user_id" not in own and ASHA not in r.text, own)
    r = client.post("/api/transactions", json={"account_id": account, "txn_type": "buy", "trade_date": last_year, "symbol": own["symbol"],
                                               "quantity": 1, "price": 300000})
    check("and bought", r.status_code == 200, r.text)
    r = client.put(f"/api/own-assets/{own['symbol']}", json={"value": 450000, "valued_on": last_year})
    check("an older valuation doesn't replace today's", r.json()["current_price"] == 500000, r.text)
    r = client.put(f"/api/own-assets/{own['symbol']}", json={"value": 525000})
    check("a new valuation does", r.json()["current_price"] == 525000, r.text)

    typo = client.post("/api/own-assets", json={"name": f"Typo Traders {RUN}", "kind": "private_company", "value": 1250000, "valued_on": today}).json()["symbol"]
    client.post("/api/positions", json={"account_id": account, "symbol": typo, "quantity": 500})
    client.put(f"/api/own-assets/{typo}", json={"value": 2500, "valued_on": today})
    held = next(p for p in client.get(f"/api/accounts/{account}/positions").json()["positions"] if p["symbol"] == typo)
    check("correcting a value the same day corrects the estimated cost too", float(held["cost_basis"]) == 1250000, held)
    client.delete(f"/api/positions/{held['id']}")
    check("and it can go once nothing uses it", client.delete(f"/api/own-assets/{typo}").status_code == 200)
    check("a future valuation is refused", client.put(f"/api/own-assets/{own['symbol']}", json={"value": 1, "valued_on": "2999-01-01"}).status_code == 400)
    check("a market price can't be set by hand", client.put("/api/own-assets/RELIANCE", json={"value": 1}).status_code == 400)
    check("its owner finds it in search", search(f"sharma {RUN}")["results"][0]["symbol"] == own["symbol"], search(f"sharma {RUN}"))
    r = client.delete(f"/api/own-assets/{own['symbol']}")
    check("it can't be deleted while held", r.status_code == 409, r.text)
    perf = client.get("/api/portfolio/performance", params={"range": "all"}).json()
    check("performance covers every kind of holding", perf["coverage"]["holdings_measured"] == 3, perf.get("coverage"))
    check("the chart goes back to the first day everything has a value", len(perf["series"]["rows"]) > 5, len(perf["series"]["rows"]))

    # --- somebody else
    current["user"] = RAVI
    ravi_account = client.post("/api/accounts", json={"account_name": "Ravi", "cash_balance": 0}).json()["id"]
    s = own["symbol"]
    attempts = {
        "read": client.get(f"/api/instruments/{s}"),
        "chart": client.get(f"/api/instruments/{s}/bars"),
        "company page": client.get("/api/company", params={"ref": f"own:{s}"}),
        "hold": client.post("/api/positions", json={"account_id": ravi_account, "symbol": s, "quantity": 1}),
        "buy": client.post("/api/transactions", json={"account_id": ravi_account, "txn_type": "buy", "trade_date": today, "symbol": s, "quantity": 1, "price": 1}),
        "revalue": client.put(f"/api/own-assets/{s}", json={"value": 1}),
        "delete": client.delete(f"/api/own-assets/{s}"),
        "add": client.post("/api/instruments", json={"ref": f"own:{s}"}),
        "watch": client.post("/api/watchlist", json={"ref": f"own:{s}"}),
    }
    for what, response in attempts.items():
        check(f"someone else can't {what} it", response.status_code == 400 and "Sharma" not in response.text, (response.status_code, response.text))
    check("it isn't in their search", all(r["symbol"] != s for r in search(f"sharma {RUN}")["results"]))
    check("or their catalogue", all(i["symbol"] != s for i in client.get("/api/instruments").json()))
    csv = f"date,type,symbol,quantity,price\n2026-01-05,buy,{s},1,10\n"
    preview = client.post("/api/transactions/import", json={"account_id": ravi_account, "csv": csv}).json()
    check("or reachable through an import", preview["instruments"][0]["status"] == "not_found", preview)
    r = client.post("/api/transactions/import", json={"account_id": ravi_account, "csv": csv, "dry_run": False, "matches": {s: f"own:{s}"}})
    check("even when the match is forged", r.status_code == 400, r.text)
    current["user"] = ASHA
    check("its value is untouched", client.get(f"/api/instruments/{s}").json()["current_price"] == 525000)

    # --- company page and watchlist
    before = {i["symbol"] for i in client.get("/api/instruments").json()}
    unseen = next(r for q in ("infosys bpm", "marico", "voltas", "page industries", "siemens") for r in search(q)["results"]
                  if r["region"] == "india" and r["instrument_type"] == "stock" and r["symbol"] not in before)
    page = client.get("/api/company", params={"ref": unseen["ref"]}).json()
    check("a company nobody added has a price, its time and a year's range",
          not page["added"] and page["current_price"] and page["price_as_of"] and page["year_range"]["low"] <= page["current_price"] <= page["year_range"]["high"]
          and len(page["bars"]["rows"]) > 200, {k: v for k, v in page.items() if k != "bars"})
    check("opening it stored nothing", {i["symbol"] for i in client.get("/api/instruments").json()} == before)
    page = client.get("/api/company", params={"ref": "yahoo:AAPL"}).json()
    check("an added company's page shows your holding", page["added"] and page["holdings"][0]["quantity"] == 3, page.get("holdings"))
    page = client.get("/api/company", params={"ref": f"own:{s}"}).json()
    check("an own asset has a page without a market range", page["own"] and page["year_range"] is None, page)

    r = client.post("/api/watchlist", json={"ref": "yahoo:TCS.NS"})
    check("watch a company", r.status_code == 201, r.text)
    client.post("/api/watchlist", json={"ref": "yahoo:TCS.NS"})
    items = client.get("/api/watchlist").json()["items"]
    check("watching twice lists it once", [i["symbol"] for i in items] == ["TCS"], items)
    current["user"] = RAVI
    check("a watchlist is personal", client.get("/api/watchlist").json()["items"] == [])
    current["user"] = ASHA
    client.delete("/api/watchlist/TCS")
    check("stop watching", client.get("/api/watchlist").json()["items"] == [])

    # --- import matching
    csv = ("Stock name,Symbol,ISIN,Type,Quantity,Value,Exchange,Exchange Order Id,Execution date and time,Order status\n"
           "INFOSYS LIMITED,,INE009A01021,BUY,3,3600,NSE,T1,15-01-2026 09:31 AM,Executed\n"
           "Parag Parikh Flexi Cap,,INF879O01027,BUY,10,900,,T2,16-01-2026 09:31 AM,Executed\n"
           "Tata Motors,,,BUY,1,400,NSE,T3,16-01-2026 09:31 AM,Executed\n")
    found = {i["key"]: i for i in client.post("/api/transactions/import", json={"account_id": account, "csv": csv}).json()["instruments"]}
    check("import matches a share by ISIN", (found["INE009A01021"]["match"] or {}).get("symbol") == "INFY", found["INE009A01021"])
    check("import matches a fund by ISIN", (found["INF879O01027"]["match"] or {}).get("symbol") == "MF122639", found["INF879O01027"])
    check("an unclear name is left to the user", found["Tata Motors"]["status"] == "choose" and found["Tata Motors"]["options"], found["Tata Motors"])

    # A CSV doesn't say its currency, so dollar prices must never be read as rupees
    abroad = {"account_id": account, "dry_run": False, "matches": {"AAPL": "yahoo:AAPL"},
              "csv": "date,type,symbol,quantity,price,fees\n2026-01-15,buy,AAPL,2,250,1\n"}
    r = client.post("/api/transactions/import", json=abroad)
    check("an import asks what currency foreign prices are in", r.status_code == 400 and "currency" in r.json()["detail"], r.text)
    r = client.post("/api/transactions/import", json={**abroad, "foreign_prices": "native"})
    trade = next((t for t in client.get(f"/api/transactions?account_id={account}&symbol=AAPL.US").json()["transactions"] if t["source"] == "csv"), {})
    check("dollar prices are converted at that day's rate",
          r.status_code == 200 and trade.get("native_price") == 250 and 70 < trade.get("fx_rate", 0) < 130
          and abs(trade["price"] - 250 * trade["fx_rate"]) < 0.01 and abs(trade["fees"] - trade["fx_rate"]) < 0.01, (r.text, trade))
    check("a transaction names what was traded", trade.get("instrument_name", "").startswith("Apple") and trade.get("currency") == "USD", trade)


if __name__ == "__main__":
    main()
