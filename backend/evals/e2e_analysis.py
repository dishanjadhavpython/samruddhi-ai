"""
End-to-end check of a real analysis on the deployed stack.

Creates a throwaway user holding a company, an ETF, a mutual fund and a
private company of their own, queues an analysis on SQS the way the API
does, waits for the deployed agents, checks what they saved, and deletes the
user afterwards (its accounts, positions, own asset and jobs go with it; the
job's audit records stay, locked, in the audit bucket). No real user's data
is touched.

    uv run e2e_analysis.py            # run, check, clean up
    uv run e2e_analysis.py --keep     # leave the user and job in place (for replay.py)
"""

import argparse
import json
import os
import sys
import time
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import boto3
from dotenv import load_dotenv

HERE = Path(__file__).parent
load_dotenv(HERE.parent.parent / ".env", override=True)

import checks  # noqa: E402
from src import Database, catalogue, ledger  # noqa: E402
from src.guardrails import AI_DISCLOSURE  # noqa: E402

TIMEOUT_SECONDS = 900
HOLDINGS = {"RELIANCE": 60, "ITBEES": 800, "MF119091": 12}  # seeded, so they are in every deployment
OWN_NAME = "Kaveri Foods Pvt Ltd"
results = []


def check(name, ok, detail=""):
    print(f"{'PASS' if ok else 'FAIL'} {name}{'' if ok else f': {detail}'}")
    results.append(ok)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    db = Database()
    user = f"test_e2e_{uuid.uuid4().hex[:10]}"
    db.users.create_user(user, display_name="E2E test", years_until_retirement=20, target_retirement_income=Decimal("900000"))
    db.users.db.update(
        "users",
        {"horizon_years": 10, "date_of_birth": date(1990, 5, 1), "monthly_contribution": Decimal("15000"), "ai_disclosure_version": "2026-12-15"},
        "clerk_user_id = :id",
        {"id": user},
    )
    job_id = None
    try:
        account = db.accounts.create_account(user, "E2E demat", cash_balance=Decimal("50000"), account_type="demat")
        for symbol, quantity in HOLDINGS.items():
            ledger.set_quantity(db, account, symbol, quantity)
        own = catalogue.new_own_symbol()
        kind = catalogue.OWN_KINDS["private_company"]
        db.instruments.create_own(user, symbol=own, name=OWN_NAME, category=kind.label, instrument_type=kind.instrument_type,
                                  asset_class={kind.asset_class: 100}, regions={"india": 100}, sectors={kind.sector: 100})
        db.instruments.set_own_value(user, own, 250000, date.today())
        ledger.set_quantity(db, account, own, 1)
        job_id = str(db.jobs.create_job(user, "portfolio_analysis", {"analysis_type": "portfolio", "options": {"trigger": "e2e"}}))
        print(f"User {user}, job {job_id}")

        boto3.client("sqs", region_name=os.getenv("DEFAULT_AWS_REGION", "us-east-1")).send_message(
            QueueUrl=os.environ["SQS_QUEUE_URL"], MessageBody=json.dumps({"job_id": job_id, "clerk_user_id": user})
        )
        started = time.time()
        job = {}
        while time.time() - started < TIMEOUT_SECONDS:
            job = db.jobs.find_by_id(job_id) or {}
            if job.get("status") in ("completed", "failed"):
                break
            time.sleep(10)
        print(f"Finished as {job.get('status')} in {time.time() - started:.0f}s")
        verify(job)
    finally:
        if args.keep:
            print(f"\nKept user {user} and job {job_id}. Replay with: uv run replay.py {job_id}")
        else:
            db.users.db.delete("users", "clerk_user_id = :id", {"id": user})
            print(f"\nDeleted the test user {user}")
    print(f"\n{sum(results)}/{len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


def parse(value):
    return json.loads(value) if isinstance(value, str) else (value or {})


def verify(job):
    check("job completed", job.get("status") == "completed", job.get("error_message"))
    report = parse(job.get("report_payload"))
    retirement = parse(job.get("retirement_payload"))
    charts = parse(job.get("charts_payload"))

    content = report.get("content") or ""
    check("report saved", bool(content))
    check("report passed its checks", (report.get("checks") or {}).get("outcome") == "passed", report.get("checks"))
    check("judge passed the report", (report.get("judge") or {}).get("passed") is True, report.get("judge"))
    check("disclosure appended in code", content.rstrip().endswith(AI_DISCLOSURE), content[-200:])
    for name, (ok, detail) in {
        "says nothing about how the market is valued": checks.no_market_view(content),
        "calls holdings by name, not code": checks.names_not_codes(content),
        "names the user's own company": checks.must_contain(content, [OWN_NAME]),
    }.items():
        check(f"report {name}", ok, detail)
    print(f"    knowledge base: {report.get('kb_status')}, {len(report.get('citations') or [])} citation(s)")
    for c in report.get("citations") or []:
        print(f"      [{c['n']}] {c['title']} - {c['source_name']}, {c['published']}")
    audit_info = report.get("audit") or {}
    check("report written to the audit log", audit_info.get("status") == "ok", audit_info)

    check("retirement analysis saved", bool(retirement.get("analysis")))
    check("retirement written to the audit log", (retirement.get("audit") or {}).get("status") == "ok", retirement.get("audit"))
    check("charts saved", bool(charts), "no charts_payload")
    ok, detail = checks.names_not_codes(json.dumps(charts))
    check("charts call holdings by name, not code", ok, detail)


if __name__ == "__main__":
    main()
