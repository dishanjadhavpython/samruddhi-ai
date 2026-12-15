"""
FastAPI backend for Samruddhi AI
Handles all API routes with Clerk JWT authentication
"""

import os
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Literal, Optional, Tuple
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import uuid

from fastapi import FastAPI, HTTPException, Depends, Query, status, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError
import boto3
from mangum import Mangum
from dotenv import load_dotenv
from fastapi_clerk_auth import ClerkConfig, ClerkHTTPBearer, HTTPAuthorizationCredentials

import lookup
from src import Database
from src import catalogue, ledger, market_live, performance
from src.catalogue import SYMBOL_PATTERN
from src.market_session import IST
from src.projection import ASSUMPTIONS as PROJECTION_ASSUMPTIONS
from src.returns import TXN_TYPES, Series, Txn
from src.schemas import (
    UserCreate,
    AccountCreate,
    PositionCreate,
    JobCreate, JobUpdate,
    JobType, JobStatus,
    HoldingAccountType,
)
from src.transactions_csv import TEMPLATE as TRANSACTIONS_TEMPLATE
from src.transactions_csv import parse as parse_transactions_csv

# Load environment variables
load_dotenv(override=True)

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Initialize FastAPI app
app = FastAPI(
    title="Samruddhi AI API",
    description="Backend API for AI-powered financial planning",
    version="1.0.0"
)

# CORS configuration
# Get origins from CORS_ORIGINS env var (comma-separated) or fall back to localhost
cors_origins = os.getenv("CORS_ORIGINS", "http://localhost:3000").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Custom exception handlers for better error messages
@app.exception_handler(ValidationError)
async def validation_exception_handler(request: Request, exc: ValidationError):
    """Handle Pydantic validation errors with user-friendly messages"""
    return JSONResponse(
        status_code=422,
        content={"detail": "Invalid input data. Please check your request and try again."}
    )

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    """Handle HTTP exceptions with improved messages"""
    # Map technical errors to user-friendly messages
    user_friendly_messages = {
        401: "Your session has expired. Please sign in again.",
        403: "You don't have permission to access this resource.",
        404: "The requested resource was not found.",
        429: "Too many requests. Please slow down and try again later.",
        500: "An internal error occurred. Please try again later.",
        503: "The service is temporarily unavailable. Please try again later."
    }

    message = user_friendly_messages.get(exc.status_code, exc.detail)
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": message}
    )

@app.exception_handler(Exception)
async def general_exception_handler(request: Request, exc: Exception):
    """Handle unexpected errors gracefully"""
    logger.error(f"Unexpected error: {exc}", exc_info=True)
    return JSONResponse(
        status_code=500,
        content={"detail": "An unexpected error occurred. Our team has been notified."}
    )

# Initialize services
db = Database()

# SQS client for job queueing
sqs_client = boto3.client('sqs', region_name=os.getenv('DEFAULT_AWS_REGION', 'us-east-1'))
SQS_QUEUE_URL = os.getenv('SQS_QUEUE_URL', '')

# The pricer prices anything newly added straight away, instead of at its next scheduled run
lambda_client = boto3.client('lambda', region_name=os.getenv('DEFAULT_AWS_REGION', 'us-east-1'))
PRICER_FUNCTION = os.getenv('PRICER_FUNCTION', f"{os.getenv('NAME_PREFIX', 'samruddhi')}-pricer")

# Clerk authentication setup (exactly like saas reference)
clerk_config = ClerkConfig(jwks_url=os.getenv("CLERK_JWKS_URL"))
clerk_guard = ClerkHTTPBearer(clerk_config)

async def get_current_user_id(creds: HTTPAuthorizationCredentials = Depends(clerk_guard)) -> str:
    """Extract user ID from validated Clerk token"""
    # The clerk_guard dependency already validated the token
    # creds.decoded contains the JWT payload
    user_id = creds.decoded["sub"]
    logger.info(f"Authenticated user: {user_id}")
    return user_id

# Request/Response models
class UserResponse(BaseModel):
    user: Dict[str, Any]
    created: bool

class UserUpdate(BaseModel):
    """Update user settings"""
    display_name: Optional[str] = None
    years_until_retirement: Optional[int] = Field(None, ge=0, le=60)
    target_retirement_income: Optional[float] = Field(None, ge=0)
    asset_class_targets: Optional[Dict[str, float]] = None
    region_targets: Optional[Dict[str, float]] = None
    # Personal inputs (migration 005)
    date_of_birth: Optional[date] = None
    monthly_contribution: Optional[float] = Field(None, ge=0, le=10_000_000)
    monthly_expenses: Optional[float] = Field(None, ge=0, le=10_000_000)
    emergency_fund_months: Optional[int] = Field(None, ge=0, le=36)
    horizon_years: Optional[int] = Field(None, ge=0, le=60)
    # The AI disclosure version the user just accepted (migration 006)
    ai_disclosure_version: Optional[str] = Field(None, max_length=20)

class AccountUpdate(BaseModel):
    """Update account"""
    account_name: Optional[str] = None
    account_purpose: Optional[str] = None
    cash_balance: Optional[float] = Field(None, ge=0)
    account_type: Optional[HoldingAccountType] = None

class PositionUpdate(BaseModel):
    """Update position"""
    quantity: Optional[float] = None

# Bump with the disclosure copy (frontend/components/Disclosure.tsx and
# AI_DISCLOSURE_VERSION in frontend/lib/ai.ts); users accept again before their next analysis
AI_DISCLOSURE_VERSION = "2026-12-15"
AI_FEEDBACK_PER_DAY = 20

class AiFeedbackIn(BaseModel):
    """"Report a problem" on AI-written text"""
    surface: str = Field(..., description="report, retirement, charts, market_narrative or other")
    category: str = Field(..., description="advice, wrong_number, outdated, unclear or other")
    message: Optional[str] = Field(None, max_length=2000)
    job_id: Optional[str] = None

class AnalyzeRequest(BaseModel):
    analysis_type: str = Field(default="portfolio", description="Type of analysis to perform")
    options: Dict[str, Any] = Field(default_factory=dict, description="Analysis options")

class AnalyzeResponse(BaseModel):
    job_id: str
    message: str


def _age(dob: date, today: date) -> int:
    return today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))


def _owned_account(account_id: str, clerk_user_id: str) -> Dict:
    try:
        uuid.UUID(str(account_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Account not found")
    account = db.accounts.find_by_id(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="Account not found")
    if account.get('clerk_user_id') != clerk_user_id:
        raise HTTPException(status_code=403, detail="Not authorized")
    return account


PICK_FIRST = "{symbol} isn't in the app yet. Search for it and pick it from the results first."


def _visible_instrument(symbol: str, clerk_user_id: str) -> Dict:
    """The catalogue row behind a symbol. Someone else's own asset looks exactly like an unknown symbol."""
    symbol = symbol.strip().upper()
    row = db.instruments.find_visible(symbol, clerk_user_id) if SYMBOL_PATTERN.match(symbol) else None
    if not row:
        # An own asset's symbol is only a code, so the message leaves it out
        shown = "That" if catalogue.is_own_symbol(symbol) else symbol[:20] or "That"
        raise HTTPException(status_code=400, detail=PICK_FIRST.format(symbol=shown))
    return row


def _request_prices(symbols: List[str]) -> None:
    """Ask the pricer to price these now. If that fails, its next scheduled run still will."""
    if not symbols:
        return
    try:
        lambda_client.invoke(
            FunctionName=PRICER_FUNCTION, InvocationType="Event",
            Payload=json.dumps({"mode": "symbols", "symbols": symbols[:50]}).encode(),
        )
    except Exception as e:
        logger.error(f"Couldn't start the pricer for {symbols}: {e}")


def _needs_price(row: Dict) -> bool:
    """A shared listing with no price yet, or an old one because nobody held it."""
    return not row.get("owner_clerk_user_id") and row.get("price_status") in (None, "missing", "stale")


def _add_by_ref(ref: str, clerk_user_id: str) -> Dict:
    """The catalogue row for a search result, added if it's new.

    The name, type and classification are looked up here; nothing the browser
    says about the instrument is used except the ref.
    """
    if ref.startswith("own:"):
        return _visible_instrument(ref[4:], clerk_user_id)
    if not catalogue.REF_PATTERN.match(ref):
        raise HTTPException(status_code=400, detail="That isn't something the search returned. Search again and pick a result.")
    source, code = ref.split(":", 1)
    if source == "amfi":
        symbol = catalogue.symbol_for_scheme(code)
        existing = db.instruments.find_visible(symbol, clerk_user_id)
        if existing:
            return existing
        scheme = db.fund_schemes.find(code)
        if not scheme:
            raise HTTPException(status_code=400, detail="AMFI doesn't list that fund. Search again and pick a result.")
        kind = catalogue.classify_fund(scheme.get("category"), scheme["name"])
        row = {"symbol": symbol, "name": scheme["name"], "currency": "INR", "category": scheme.get("category"),
               "isin": scheme.get("isin_growth"), "amfi_scheme_code": code}
    else:
        symbol = catalogue.symbol_for_ticker(code)
        existing = db.instruments.find_visible(symbol, clerk_user_id) if symbol else None
        if existing:
            return existing
        try:
            found = lookup.find(code) if symbol else None
        except lookup.LookupUnavailable as e:
            logger.error(f"Lookup of {code} failed: {e}")
            raise HTTPException(status_code=502, detail="Company search isn't answering right now. Try again in a minute.")
        if not found:
            raise HTTPException(status_code=400, detail="That isn't listed on an exchange the app covers.")
        quote, result = found["quote"], found["result"]
        kind = catalogue.classify_company(result["name"], quote.get("quoteType"), quote.get("sector"),
                                          catalogue.exchange_for_ticker(code))
        row = {"symbol": symbol, "name": result["name"], "currency": result["currency"], "category": result["category"],
               "yahoo_ticker": code}
    db.instruments.add_listing(**row, instrument_type=kind.instrument_type, classified_by=kind.classified_by,
                               asset_class=kind.asset_class, regions=kind.regions, sectors=kind.sectors)
    logger.info(f"Added {symbol} to the catalogue from {ref} ({kind.classified_by})")
    return db.instruments.find_by_symbol(symbol)


def _wait_for_price(symbol: str, seconds: float = 12) -> None:
    """Give a just-added instrument's price time to arrive, so its opening balance has a cost."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        row = db.instruments.find_by_symbol(symbol)
        if not row or row.get("current_price") not in (None, ""):
            return
        time.sleep(1.5)
    logger.warning(f"{symbol} still has no price after {seconds}s")


def _number(value) -> Optional[float]:
    return float(value) if value not in (None, "") else None


def _ref_of(row: Dict) -> str:
    if row.get("owner_clerk_user_id"):
        return f"own:{row['symbol']}"
    return f"amfi:{row['amfi_scheme_code']}" if row.get("amfi_scheme_code") else f"yahoo:{row['yahoo_ticker']}"


def _instrument_summary(row: Dict) -> Dict:
    """What the browser may know about an instrument (never whose it is)."""
    own = bool(row.get("owner_clerk_user_id"))
    ticker = row.get("yahoo_ticker")
    return {
        "ref": _ref_of(row),
        "symbol": row["symbol"],
        "name": row["name"],
        "instrument_type": row["instrument_type"],
        "category": row.get("category"),
        "exchange": catalogue.exchange_for_ticker(ticker).label if ticker else None if own else "AMFI",
        "currency": row.get("currency") or "INR",
        "own": own,
        "classified_by": row.get("classified_by"),
        "allocation_asset_class": row.get("allocation_asset_class"),
        "allocation_regions": row.get("allocation_regions"),
        "allocation_sectors": row.get("allocation_sectors"),
        "current_price": _number(row.get("current_price")),
        "prev_close": _number(row.get("prev_close")),
        "native_price": _number(row.get("native_price")),
        "fx_rate": _number(row.get("fx_rate")),
        "price_as_of": row.get("price_as_of"),
        "price_source": row.get("price_source"),
        "price_status": row.get("price_status"),
    }

# API Routes

@app.get("/health")
def health_check():
    """Health check endpoint"""
    return {"status": "healthy", "timestamp": datetime.now().isoformat()}

@app.get("/api/user", response_model=UserResponse)
def get_or_create_user(
    clerk_user_id: str = Depends(get_current_user_id),
    creds: HTTPAuthorizationCredentials = Depends(clerk_guard)
):
    """Get user or create if first time"""

    try:
        # Check if user exists
        user = db.users.find_by_clerk_id(clerk_user_id)

        if user:
            return UserResponse(user=user, created=False)

        # Create new user with defaults from JWT token
        token_data = creds.decoded
        display_name = token_data.get('name') or token_data.get('email', '').split('@')[0] or "New User"

        # Create user with ALL defaults in one operation
        user_data = {
            'clerk_user_id': clerk_user_id,
            'display_name': display_name,
            'years_until_retirement': 20,
            'target_retirement_income': 60000,
            'asset_class_targets': {"equity": 70, "fixed_income": 30},
            'region_targets': {"india": 70, "international": 30}
        }

        # Insert directly with all data
        created_clerk_id = db.users.db.insert('users', user_data, returning='clerk_user_id')

        # Fetch the created user
        created_user = db.users.find_by_clerk_id(clerk_user_id)
        logger.info(f"Created new user: {clerk_user_id}")

        return UserResponse(user=created_user, created=True)

    except Exception as e:
        logger.error(f"Error in get_or_create_user: {e}")
        raise HTTPException(status_code=500, detail="Failed to load user profile")

@app.put("/api/user")
def update_user(user_update: UserUpdate, clerk_user_id: str = Depends(get_current_user_id)):
    """Update user settings"""

    try:
        # Get user
        user = db.users.find_by_clerk_id(clerk_user_id)

        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Update user - users table uses clerk_user_id as primary key
        update_data = user_update.model_dump(exclude_unset=True)
        if "ai_disclosure_version" in update_data:
            if update_data["ai_disclosure_version"] != AI_DISCLOSURE_VERSION:
                raise HTTPException(status_code=400, detail="That disclosure version is out of date. Reload the page and try again.")
            update_data["ai_disclosure_accepted_at"] = datetime.now(timezone.utc)
        dob = update_data.get("date_of_birth")
        if dob is not None:
            age = _age(dob, datetime.now(IST).date())
            if not 18 <= age <= 100:
                raise HTTPException(status_code=400, detail="Enter a date of birth for someone aged 18 to 100.")

        # Use the database client directly since users table has clerk_user_id as PK
        db.users.db.update(
            'users',
            update_data,
            "clerk_user_id = :clerk_user_id",
            {'clerk_user_id': clerk_user_id}
        )

        # Return updated user
        updated_user = db.users.find_by_clerk_id(clerk_user_id)
        return updated_user

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating user: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/accounts")
def list_accounts(clerk_user_id: str = Depends(get_current_user_id)):
    """List user's accounts"""

    try:
        # Get accounts for user
        accounts = db.accounts.find_by_user(clerk_user_id)
        return accounts

    except Exception as e:
        logger.error(f"Error listing accounts: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/accounts")
def create_account(account: AccountCreate, clerk_user_id: str = Depends(get_current_user_id)):
    """Create new account"""

    try:
        # Verify user exists
        user = db.users.find_by_clerk_id(clerk_user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Create account
        account_id = db.accounts.create_account(
            clerk_user_id=clerk_user_id,
            account_name=account.account_name,
            account_purpose=account.account_purpose,
            cash_balance=getattr(account, 'cash_balance', Decimal('0')),
            account_type=account.account_type,
        )

        # Return created account
        created_account = db.accounts.find_by_id(account_id)
        return created_account

    except Exception as e:
        logger.error(f"Error creating account: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/accounts/{account_id}")
def update_account(account_id: str, account_update: AccountUpdate, clerk_user_id: str = Depends(get_current_user_id)):
    """Update account"""

    try:
        # Verify account belongs to user
        account = db.accounts.find_by_id(account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        # Verify ownership - accounts table stores clerk_user_id directly
        if account.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        # Update account
        update_data = account_update.model_dump(exclude_unset=True)
        db.accounts.update(account_id, update_data)

        # Return updated account
        updated_account = db.accounts.find_by_id(account_id)
        return updated_account

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error updating account: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/accounts/{account_id}")
def delete_account(account_id: str, clerk_user_id: str = Depends(get_current_user_id)):
    """Delete an account and all its positions"""

    try:
        # Verify account belongs to user
        account = db.accounts.find_by_id(account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        # Verify ownership - accounts table stores clerk_user_id directly
        if account.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        # Delete all positions first (due to foreign key constraint)
        positions = db.positions.find_by_account(account_id)
        for position in positions:
            db.positions.delete(position['id'])

        # Delete the account
        db.accounts.delete(account_id)

        return {"message": "Account deleted successfully"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting account: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/accounts/{account_id}/positions")
def list_positions(account_id: str, clerk_user_id: str = Depends(get_current_user_id)):
    """Get positions for account"""

    try:
        # Verify account belongs to user
        account = db.accounts.find_by_id(account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        # Verify ownership - accounts table stores clerk_user_id directly
        if account.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        # One query: each position comes back with its full instrument row,
        # including price_as_of, price_source and price_status
        positions = db.positions.find_by_account_with_instruments(account_id)

        return {"positions": positions}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error listing positions: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/positions")
def create_position(position: PositionCreate, clerk_user_id: str = Depends(get_current_user_id)):
    """Create position"""

    try:
        # Verify account belongs to user
        account = db.accounts.find_by_id(position.account_id)
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        # Verify ownership - accounts table stores clerk_user_id directly
        if account.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        symbol = _visible_instrument(position.symbol, clerk_user_id)["symbol"]
        _wait_for_price(symbol)

        # The holding's quantity lives in the ledger as an opening balance
        ledger.set_quantity(db, position.account_id, symbol, float(position.quantity), datetime.now(IST).date())
        created = db.positions.find_holding(position.account_id, symbol)
        position_id = created["id"] if created else None

        # Return created position
        created_position = db.positions.find_by_id(position_id)
        return created_position

    except HTTPException:
        raise
    except ledger.LedgerConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error creating position: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.put("/api/positions/{position_id}")
def update_position(position_id: str, position_update: PositionUpdate, clerk_user_id: str = Depends(get_current_user_id)):
    """Update position"""

    try:
        # Get position and verify ownership
        position = db.positions.find_by_id(position_id)
        if not position:
            raise HTTPException(status_code=404, detail="Position not found")

        account = db.accounts.find_by_id(position['account_id'])
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        # Verify ownership - accounts table stores clerk_user_id directly
        if account.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        # Quantity changes go through the ledger (the holding's opening balance)
        update_data = position_update.model_dump(exclude_unset=True)
        if update_data.get("quantity") is not None:
            ledger.set_quantity(db, position['account_id'], position['symbol'], float(update_data["quantity"]))

        # Return updated position
        updated_position = db.positions.find_by_id(position_id)
        return updated_position

    except HTTPException:
        raise
    except ledger.LedgerConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except Exception as e:
        logger.error(f"Error updating position: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.delete("/api/positions/{position_id}")
def delete_position(position_id: str, clerk_user_id: str = Depends(get_current_user_id)):
    """Delete position"""

    try:
        # Get position and verify ownership
        position = db.positions.find_by_id(position_id)
        if not position:
            raise HTTPException(status_code=404, detail="Position not found")

        account = db.accounts.find_by_id(position['account_id'])
        if not account:
            raise HTTPException(status_code=404, detail="Account not found")

        # Verify ownership - accounts table stores clerk_user_id directly
        if account.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        ledger.remove_holding(db, position['account_id'], position['symbol'])
        return {"message": "Position deleted"}

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error deleting position: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ---------------------------------------------------------------------------
# Search, the catalogue, people's own assets and the watchlist
# ---------------------------------------------------------------------------

class AddInstrument(BaseModel):
    ref: str = Field(..., max_length=40, description="The ref of a search result")


class OwnAssetIn(BaseModel):
    name: str = Field(..., max_length=200)
    kind: str = Field(..., description=f"One of {sorted(catalogue.OWN_KINDS)}")
    value: float = Field(..., gt=0, le=1e12, description="What one unit is worth, in rupees")
    valued_on: date


class OwnAssetEdit(BaseModel):
    name: Optional[str] = Field(None, max_length=200)
    value: Optional[float] = Field(None, gt=0, le=1e12)
    valued_on: Optional[date] = None


SEARCH_MIN, SEARCH_MAX = 2, 60
COMPANY_SEARCH_DOWN = "Company search isn't answering right now, so these results cover only funds and what's already in the app."


def _catalogue_results(rows: List[Dict]) -> List[Dict]:
    """Catalogue rows in the shape of search results"""
    results = []
    for row in rows:
        summary = _instrument_summary(row)
        ticker = row.get("yahoo_ticker")
        results.append({
            "ref": summary["ref"], "symbol": row["symbol"], "name": row["name"], "instrument_type": row["instrument_type"],
            "exchange": summary["exchange"] or "Yours", "currency": summary["currency"], "category": row.get("category"),
            "region": catalogue.exchange_for_ticker(ticker).region if ticker else "india",
            "sector": None, "owned": summary["own"],
        })
    return results


def _search(query: str, clerk_user_id: str, limit: int = 20) -> Dict:
    """Everything that matches, from the catalogue, AMFI's fund list and the exchanges."""
    with ThreadPoolExecutor(3) as pool:
        ours = pool.submit(lambda: _catalogue_results(db.instruments.search(query, clerk_user_id)))
        funds = pool.submit(lambda: db.fund_schemes.search(query) or db.fund_schemes.search(catalogue.fund_wording(query)))
        companies = pool.submit(lookup.search, query)
        message, found = None, []
        try:
            found = companies.result()
        except lookup.LookupUnavailable as e:
            logger.error(f"Company search failed: {e}")
            message = COMPANY_SEARCH_DOWN
        sources = (ours.result(), found, [catalogue.fund_result(r) for r in funds.result()])
    return {"results": catalogue.merge_results(query, *sources, limit=limit), "partial": message is not None, "message": message}


@app.get("/api/search")
def search_everything(
    q: str = Query(..., description="A name, symbol, ISIN or fund"),
    clerk_user_id: str = Depends(get_current_user_id),
):
    """Companies, funds and the user's own assets matching some text.

    Nothing is stored. When company search is down the response says so
    (partial and message), so a short list is never mistaken for a full one.
    """
    query = " ".join(q.split())[:SEARCH_MAX]
    if len(query) < SEARCH_MIN:
        return {"query": query, "results": [], "partial": False, "message": None}
    return {"query": query, **_search(query, clerk_user_id)}


@app.get("/api/instruments")
def list_instruments(clerk_user_id: str = Depends(get_current_user_id)):
    """The shared catalogue plus the user's own assets."""
    return [_instrument_summary(row) for row in db.instruments.visible(clerk_user_id)]


@app.post("/api/instruments")
def add_instrument(body: AddInstrument, clerk_user_id: str = Depends(get_current_user_id)):
    """Put a search result in the catalogue and have it priced; safe to repeat.

    pricing is true while the price is on its way: poll
    GET /api/instruments/{symbol} until current_price appears.
    """
    row = _add_by_ref(body.ref.strip(), clerk_user_id)
    pricing = _needs_price(row)
    if pricing:
        _request_prices([row["symbol"]])
    return {**_instrument_summary(row), "pricing": pricing}


@app.get("/api/instruments/{symbol}")
def get_instrument(symbol: str, clerk_user_id: str = Depends(get_current_user_id)):
    return _instrument_summary(_visible_instrument(symbol, clerk_user_id))


@app.post("/api/own-assets", status_code=201)
def create_own_asset(body: OwnAssetIn, clerk_user_id: str = Depends(get_current_user_id)):
    """Add something with no market price: a private company, a deposit, a flat. Only its owner sees it."""
    kind = catalogue.OWN_KINDS.get(body.kind)
    if not kind:
        raise HTTPException(status_code=400, detail="Choose what kind of asset it is.")
    _not_in_future(body.valued_on)
    try:
        name = catalogue.clean_own_name(body.name)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    symbol = db.instruments.create_own(
        clerk_user_id, symbol=catalogue.new_own_symbol(), name=name, category=kind.label,
        instrument_type=kind.instrument_type, asset_class={kind.asset_class: 100.0},
        regions={"india": 100.0}, sectors={kind.sector: 100.0},
    )
    db.instruments.set_own_value(clerk_user_id, symbol, body.value, body.valued_on)
    return _instrument_summary(db.instruments.find_visible(symbol, clerk_user_id))


@app.put("/api/own-assets/{symbol}")
def update_own_asset(symbol: str, body: OwnAssetEdit, clerk_user_id: str = Depends(get_current_user_id)):
    """Rename an own asset, or record what it is worth on a date."""
    row = _visible_instrument(symbol, clerk_user_id)
    if not row.get("owner_clerk_user_id"):
        raise HTTPException(status_code=400, detail="Its price comes from the market, so it can't be changed here.")
    if body.name is not None:
        try:
            db.instruments.rename_own(clerk_user_id, row["symbol"], catalogue.clean_own_name(body.name))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    if body.value is not None:
        valued_on = body.valued_on or datetime.now(IST).date()
        _not_in_future(valued_on)
        db.instruments.set_own_value(clerk_user_id, row["symbol"], body.value, valued_on)
        ledger.refresh_estimates(db, row["symbol"])
    return _instrument_summary(db.instruments.find_visible(row["symbol"], clerk_user_id))


@app.delete("/api/own-assets/{symbol}")
def delete_own_asset(symbol: str, clerk_user_id: str = Depends(get_current_user_id)):
    row = _visible_instrument(symbol, clerk_user_id)
    if not row.get("owner_clerk_user_id"):
        raise HTTPException(status_code=400, detail="That isn't one of your own assets.")
    if not db.instruments.delete_own(clerk_user_id, row["symbol"]):
        raise HTTPException(status_code=409, detail="You still hold it or have transactions for it. Remove those first.")
    return {"message": "Asset deleted"}


def _rate_on(currency: str, day: date) -> Optional[Dict]:
    try:
        return lookup.fx_rate(currency, day)
    except lookup.LookupUnavailable as e:
        logger.error(f"Exchange rate lookup failed: {e}")
        return None


@app.get("/api/fx")
def exchange_rate(
    currency: str = Query(..., pattern="^[A-Z]{3}$"),
    on: Optional[date] = Query(None, description="The day, by default today"),
    clerk_user_id: str = Depends(get_current_user_id),
):
    """Rupees per unit of a currency on a day, to convert a foreign trade."""
    if currency != "INR" and currency not in catalogue.CURRENCIES:
        raise HTTPException(status_code=400, detail=f"{currency} isn't a supported currency.")
    day = on or datetime.now(IST).date()
    _not_in_future(day)
    rate = _rate_on(currency, day)
    return rate or {"currency": currency, "rate": None, "as_of": None, "source": None}


# --- Company page ---------------------------------------------------------

COMPANY_DISCLAIMER = (
    "Prices are completed or delayed prices from Yahoo Finance (demo data) or NAVs from AMFI. They describe the past. "
    "This page shows facts only; it is not investment advice."
)


def _year_range(rows: List[Dict], today: date) -> Optional[Dict]:
    """Highest and lowest price of the last 52 weeks, from daily highs and lows (or closes for NAVs)."""
    cutoff = (today - timedelta(days=365)).isoformat()
    year = [r for r in rows if r["d"] >= cutoff]
    if not year:
        return None
    return {
        "low": min(r["l"] if r["l"] is not None else r["c"] for r in year),
        "high": max(r["h"] if r["h"] is not None else r["c"] for r in year),
        "from": year[0]["d"], "to": year[-1]["d"],
    }


def _company_from_catalogue(row: Dict, clerk_user_id: str, today: date) -> Dict:
    rows = db.prices.bars(row["symbol"], today - timedelta(days=366))
    return {
        **_instrument_summary(row), "added": True,
        "year_range": None if row.get("owner_clerk_user_id") else _year_range(rows, today),
        "holdings": db.positions.for_symbol(clerk_user_id, row["symbol"]),
        "watched": db.watchlist.has(clerk_user_id, row["symbol"]),
        "quote_currency": "INR", "bars": None,
    }


def _company_preview(ref: str, clerk_user_id: str, today: date) -> Dict:
    """Facts about something nobody has added, read from the source and not stored."""
    source, code = ref.split(":", 1)
    base = {"ref": ref, "added": False, "own": False, "holdings": [], "watched": False, "fx_rate": None, "price_status": "ok"}
    if source == "amfi":
        scheme = db.fund_schemes.find(code)
        if not scheme:
            raise HTTPException(status_code=400, detail="AMFI doesn't list that fund.")
        kind = catalogue.classify_fund(scheme.get("category"), scheme["name"])
        nav = _number(scheme.get("nav"))
        return {
            **base, **catalogue.fund_result(scheme), "classified_by": kind.classified_by, "fund_house": scheme.get("fund_house"),
            "allocation_asset_class": kind.asset_class, "allocation_sectors": kind.sectors, "allocation_regions": kind.regions,
            "current_price": nav, "prev_close": None, "native_price": None, "price_source": "amfi",
            "price_as_of": f"{scheme['nav_date']}T00:00:00+05:30" if scheme.get("nav_date") else None,
            "year_range": None, "quote_currency": "INR", "bars": None,
        }
    try:
        found = lookup.find(code)
        prices = lookup.preview(code) if found else None
    except lookup.LookupUnavailable as e:
        logger.error(f"Company preview for {code} failed: {e}")
        raise HTTPException(status_code=502, detail="Company data isn't answering right now. Try again in a minute.")
    if not found:
        raise HTTPException(status_code=400, detail="That isn't listed on an exchange the app covers.")
    result = found["result"]
    kind = catalogue.classify_company(result["name"], found["quote"].get("quoteType"), result["sector"], catalogue.exchange_for_ticker(code))
    rupees = result["currency"] == "INR"
    price = (prices or {}).get("price")
    rows = (prices or {}).get("rows") or []
    return {
        **base, **result, "classified_by": kind.classified_by,
        "allocation_asset_class": kind.asset_class, "allocation_sectors": kind.sectors, "allocation_regions": kind.regions,
        "current_price": price if rupees else None, "native_price": None if rupees else price,
        "prev_close": (prices or {}).get("prev_close"), "price_source": "yahoo", "price_as_of": (prices or {}).get("as_of"),
        "price_status": "ok" if price else "missing",
        # What prev_close, year_range and bars are in: rupees once added, the listing's own currency until then
        "quote_currency": result["currency"],
        "year_range": _year_range(rows, today), "bars": _bars_payload(result["symbol"], "1y", rows, lookup.SOURCE),
    }


@app.get("/api/company")
def company(
    ref: str = Query(..., max_length=40, description="The ref of a search result, or own:SYMBOL"),
    clerk_user_id: str = Depends(get_current_user_id),
):
    """Facts about one company, fund or own asset. Opening something nobody has added stores nothing."""
    ref = ref.strip()
    today = datetime.now(IST).date()
    if ref.startswith("own:"):
        body = _company_from_catalogue(_visible_instrument(ref[4:], clerk_user_id), clerk_user_id, today)
    else:
        if not catalogue.REF_PATTERN.match(ref):
            raise HTTPException(status_code=400, detail="That isn't something the search returned.")
        source, code = ref.split(":", 1)
        symbol = catalogue.symbol_for_scheme(code) if source == "amfi" else catalogue.symbol_for_ticker(code)
        row = db.instruments.find_visible(symbol, clerk_user_id) if symbol else None
        body = _company_from_catalogue(row, clerk_user_id, today) if row else _company_preview(ref, clerk_user_id, today)
        body["pricing"] = bool(row) and _needs_price(row)
        if body["pricing"]:
            _request_prices([row["symbol"]])
    return {**body, "disclaimer": COMPANY_DISCLAIMER}


# --- Watchlist ------------------------------------------------------------

@app.get("/api/watchlist")
def get_watchlist(clerk_user_id: str = Depends(get_current_user_id)):
    return {"items": [{**_instrument_summary(row), "watched_since": row["watched_since"]} for row in db.watchlist.list(clerk_user_id)],
            "limit": db.watchlist.LIMIT}


@app.post("/api/watchlist", status_code=201)
def watch(body: AddInstrument, clerk_user_id: str = Depends(get_current_user_id)):
    """Follow a search result without holding it. The pricer keeps it up to date."""
    if body.ref.startswith("own:"):
        raise HTTPException(status_code=400, detail="You value that one yourself, so there's nothing to watch.")
    watched = db.watchlist.list(clerk_user_id)
    row = _add_by_ref(body.ref.strip(), clerk_user_id)
    if row["symbol"] not in {w["symbol"] for w in watched} and len(watched) >= db.watchlist.LIMIT:
        raise HTTPException(status_code=400, detail=f"A watchlist holds {db.watchlist.LIMIT}. Remove one first.")
    db.watchlist.add(clerk_user_id, row["symbol"])
    pricing = _needs_price(row)
    if pricing:
        _request_prices([row["symbol"]])
    return {**_instrument_summary(row), "pricing": pricing}


@app.delete("/api/watchlist/{symbol}")
def unwatch(symbol: str, clerk_user_id: str = Depends(get_current_user_id)):
    db.watchlist.remove(clerk_user_id, symbol.strip().upper())
    return {"message": "Removed"}


# ---------------------------------------------------------------------------
# Analysis jobs
# ---------------------------------------------------------------------------

@app.post("/api/analyze", response_model=AnalyzeResponse)
def trigger_analysis(request: AnalyzeRequest, clerk_user_id: str = Depends(get_current_user_id)):
    """Trigger portfolio analysis"""

    try:
        # Get user
        user = db.users.find_by_clerk_id(clerk_user_id)

        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # The one-time AI disclosure comes before the first analysis (plan section 9)
        if user.get("ai_disclosure_version") != AI_DISCLOSURE_VERSION:
            raise HTTPException(
                status_code=428,
                detail="Read how AI is used in Samruddhi AI and accept it before running an analysis.",
            )

        # The Planner only calls the Reporter and Charter when there are
        # positions, so a cash-only run would finish with no report or charts
        if db.positions.count_by_user(clerk_user_id) == 0:
            raise HTTPException(
                status_code=400,
                detail="Add at least one holding before running an analysis. Cash balances on their own aren't reviewed.",
            )

        # Create job
        job_id = db.jobs.create_job(
            clerk_user_id=clerk_user_id,
            job_type="portfolio_analysis",
            request_payload=request.model_dump()
        )

        message = {
            'job_id': str(job_id),
            'clerk_user_id': clerk_user_id,
            'analysis_type': request.analysis_type,
            'options': request.options
        }
        try:
            sqs_client.send_message(
                QueueUrl=SQS_QUEUE_URL,
                MessageBody=json.dumps(message)
            )
        except Exception as e:
            # Not queued, so no agent will ever pick it up: don't leave it "pending"
            logger.error(f"Couldn't queue analysis job {job_id}: {e}")
            db.jobs.update_status(str(job_id), 'failed', error_message="The analysis couldn't be started.")
            raise HTTPException(status_code=503, detail="The analysis couldn't be started. Please try again shortly.")
        logger.info(f"Sent analysis job to SQS: {job_id}")

        return AnalyzeResponse(
            job_id=str(job_id),
            message="Analysis started. Check job status for results."
        )

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error triggering analysis: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/ai-feedback", status_code=201)
def report_ai_problem(feedback: AiFeedbackIn, clerk_user_id: str = Depends(get_current_user_id)):
    """Record a problem a user found in AI-written text, for a person to review."""
    if feedback.surface not in db.ai_feedback.SURFACES:
        raise HTTPException(status_code=400, detail="Choose where the problem is.")
    if feedback.category not in db.ai_feedback.CATEGORIES:
        raise HTTPException(status_code=400, detail="Choose what kind of problem it is.")
    try:
        job_id = None
        if feedback.job_id:
            try:
                job_id = str(uuid.UUID(feedback.job_id))
            except ValueError:
                raise HTTPException(status_code=400, detail="Unknown analysis.")
            job = db.jobs.find_by_id(job_id)
            if not job or job.get("clerk_user_id") != clerk_user_id:
                raise HTTPException(status_code=404, detail="Analysis not found.")
        if db.ai_feedback.count_since(clerk_user_id, datetime.now(timezone.utc) - timedelta(days=1)) >= AI_FEEDBACK_PER_DAY:
            raise HTTPException(status_code=429, detail="You've sent a lot of reports today. Try again tomorrow.")
        message = (feedback.message or "").strip() or None
        feedback_id = db.ai_feedback.create(clerk_user_id, feedback.surface, feedback.category, message, job_id)
        logger.info(f"AI feedback {feedback_id}: {feedback.surface}/{feedback.category} job={job_id}")
        return {"id": feedback_id, "status": "open"}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error saving AI feedback: {e}")
        raise HTTPException(status_code=500, detail="Couldn't save the report. Try again.")

@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str, clerk_user_id: str = Depends(get_current_user_id)):
    """Get job status and results"""

    try:
        # Get job
        job = db.jobs.find_by_id(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")

        # Verify job belongs to user - jobs table stores clerk_user_id directly
        if job.get('clerk_user_id') != clerk_user_id:
            raise HTTPException(status_code=403, detail="Not authorized")

        return job

    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"Error getting job status: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/jobs")
def list_jobs(
    fields: str = "full",
    limit: int = 100,
    clerk_user_id: str = Depends(get_current_user_id),
):
    """List user's analysis jobs.

    fields=summary leaves out the JSONB payloads (flags, chart count and a
    report excerpt instead), which keeps long lists under the Data API's
    1 MiB response limit. Fetch one job's full results with /api/jobs/{id}.
    """

    try:
        limit = max(1, min(limit, 100))
        if fields == "summary":
            user_jobs = db.jobs.find_summaries_by_user(clerk_user_id, limit=limit)
        else:
            user_jobs = db.jobs.find_by_user(clerk_user_id, limit=limit)
        # Sort by created_at descending (most recent first)
        user_jobs.sort(key=lambda x: x.get('created_at', ''), reverse=True)
        return {"jobs": user_jobs}

    except Exception as e:
        logger.error(f"Error listing jobs: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# ---------------------------------------------------------------------------
# Delayed prices: DynamoDB only, written by backend/pricer
# ---------------------------------------------------------------------------

SNAPSHOT_DISCLAIMER = (
    "Prices are delayed by at least 15 minutes and come from Yahoo Finance (demo data, not licensed "
    "for public display). This is not investment advice."
)


def _symbol_list(text: Optional[str], limit: int) -> List[str]:
    symbols = [s for s in dict.fromkeys(part.strip().upper() for part in (text or "").split(",")) if s]
    if len(symbols) > limit:
        raise HTTPException(status_code=400, detail=f"Ask for at most {limit} symbols at a time.")
    bad = [s for s in symbols if not SYMBOL_PATTERN.match(s)]
    if bad:
        raise HTTPException(status_code=400, detail=f"Not a symbol: {', '.join(bad[:3])}")
    return symbols


@app.get("/api/market/snapshot")
def market_snapshot(
    symbols: Optional[str] = Query(None, description="Comma-separated symbols, at most 99"),
    clerk_user_id: str = Depends(get_current_user_id),
):
    """The latest delayed prices for the given symbols, plus the session state.

    Reads only DynamoDB (src/market_live.py), never Aurora, so open tabs can
    poll it every minute while NSE is open. Behind sign-in: serving it publicly
    would count as open-website display under the data licences (plan section 7.3).
    """
    started = time.perf_counter()
    wanted = _symbol_list(symbols, market_live.MAX_SYMBOLS)
    try:
        body = market_live.read_snapshot(wanted, datetime.now(timezone.utc))
    except Exception as e:
        logger.error(f"Error reading the market snapshot: {e}")
        raise HTTPException(status_code=503, detail="Delayed prices are unavailable right now. Please try again shortly.")
    body["disclaimer"] = SNAPSHOT_DISCLAIMER
    response = JSONResponse(body)
    response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
    response.headers["Cache-Control"] = "private, no-store"
    return response


BAR_RANGES = {"6m": 183, "1y": 366, "3y": 1096, "max": None}
BAR_SOURCES = {"yahoo": "Yahoo Finance (demo data)", "amfi": "AMFI", "owner": "Your own valuations"}


@app.get("/api/instruments/{symbol}/bars")
def instrument_bars(
    symbol: str,
    range_: str = Query("1y", alias="range"),
    clerk_user_id: str = Depends(get_current_user_id),
):
    """Daily bars for the chart on a holding's detail: OHLC for exchange prices, closes for NAVs."""
    symbol = _visible_instrument(symbol, clerk_user_id)["symbol"]
    if range_ not in BAR_RANGES:
        raise HTTPException(status_code=400, detail=f"range must be one of {list(BAR_RANGES)}")
    days = BAR_RANGES[range_]
    start = date(1990, 1, 1) if days is None else datetime.now(IST).date() - timedelta(days=days)
    try:
        rows = db.prices.bars(symbol, start)
    except Exception as e:
        logger.error(f"Error loading bars for {symbol}: {e}")
        raise HTTPException(status_code=500, detail=str(e))
    return _bars_payload(symbol, range_, rows, ", ".join(sorted({BAR_SOURCES.get(r["source"], r["source"]) for r in rows})))


def _bars_payload(symbol: str, range_: str, rows: List[Dict], source: str) -> Dict:
    ohlc = bool(rows) and all(r["o"] is not None and r["h"] is not None and r["l"] is not None for r in rows)
    return {
        "symbol": symbol,
        "range": range_,
        "kind": "ohlc" if ohlc else "close",
        "fields": ["d", "o", "h", "l", "c"] if ohlc else ["d", "c"],
        "rows": [[r["d"], r["o"], r["h"], r["l"], r["c"]] if ohlc else [r["d"], r["c"]] for r in rows],
        "as_of": rows[-1]["d"] if rows else None,
        "source": source,
    }


# ---------------------------------------------------------------------------
# Transactions (Phase 3): the ledger behind each holding's quantity and cost
# ---------------------------------------------------------------------------

class TransactionIn(BaseModel):
    account_id: str
    txn_type: str
    trade_date: date
    symbol: Optional[str] = Field(None, max_length=20)
    quantity: Optional[float] = None
    price: Optional[float] = Field(None, ge=0)
    amount: Optional[float] = Field(None, ge=0)
    fees: float = Field(0, ge=0)
    note: Optional[str] = Field(None, max_length=500)
    update_cash: bool = False
    # A price in the listing's own currency instead of rupees; without a rate, that day's is used
    native_price: Optional[float] = Field(None, gt=0)
    fx_rate: Optional[float] = Field(None, gt=0)


class TransactionEdit(BaseModel):
    trade_date: Optional[date] = None
    quantity: Optional[float] = None
    price: Optional[float] = Field(None, ge=0)
    amount: Optional[float] = Field(None, ge=0)
    fees: Optional[float] = Field(None, ge=0)
    note: Optional[str] = Field(None, max_length=500)


class TransactionImport(BaseModel):
    account_id: str
    csv: str = Field(..., max_length=2_000_000)
    update_cash: bool = False
    dry_run: bool = True
    matches: Dict[str, str] = Field(default_factory=dict, description="Name in the file -> ref of what it is, or skip")
    foreign_prices: Optional[Literal["native", "inr"]] = Field(
        None, description="Whether the file prices foreign listings in their own currency or in rupees")


def _not_in_future(day: Optional[date]) -> None:
    if day and day > datetime.now(IST).date():
        raise HTTPException(status_code=400, detail="The date can't be in the future.")


def _owned_transaction(txn_id: str, clerk_user_id: str) -> Dict:
    try:
        uuid.UUID(str(txn_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Transaction not found")
    row = db.transactions.get(txn_id)
    if not row:
        raise HTTPException(status_code=404, detail="Transaction not found")
    if row.get("clerk_user_id") != clerk_user_id:
        raise HTTPException(status_code=403, detail="Not authorized")
    return row


@app.get("/api/transactions")
def list_transactions(
    account_id: Optional[str] = None,
    symbol: Optional[str] = None,
    clerk_user_id: str = Depends(get_current_user_id),
):
    """A user's ledger, newest first, optionally for one account or symbol."""
    if account_id:
        _owned_account(account_id, clerk_user_id)
    rows = db.transactions.for_user(clerk_user_id, account_id, symbol.upper() if symbol else None)
    return {"transactions": rows, "types": list(TXN_TYPES)}


@app.get("/api/transactions/template")
def transactions_template(clerk_user_id: str = Depends(get_current_user_id)):
    """The CSV layout the importer reads, with three example rows."""
    return {"filename": "samruddhi-transactions-template.csv", "csv": TRANSACTIONS_TEMPLATE}


def _rupee_price(body: TransactionIn, instrument: Optional[Dict]) -> Tuple[Optional[float], Optional[float], Optional[float]]:
    """(price in rupees, native price, rate): converts a price entered in the listing's own currency."""
    if body.native_price is None:
        return body.price, None, None
    currency = (instrument or {}).get("currency") or "INR"
    if currency == "INR":
        return body.native_price, None, None
    rate = body.fx_rate or (_rate_on(currency, body.trade_date) or {}).get("rate")
    if not rate:
        raise ValueError(f"No {currency} exchange rate for that day. Enter the rate you paid, or the price in rupees.")
    return body.native_price * rate, body.native_price, rate


@app.post("/api/transactions")
def create_transaction(body: TransactionIn, clerk_user_id: str = Depends(get_current_user_id)):
    _owned_account(body.account_id, clerk_user_id)
    _not_in_future(body.trade_date)
    instrument = _visible_instrument(body.symbol, clerk_user_id) if body.symbol and body.symbol.strip() else None
    try:
        price, native_price, fx_rate = _rupee_price(body, instrument)
        txn = Txn(body.txn_type, body.trade_date, instrument["symbol"] if instrument else None, float(body.quantity or 0.0),
                  price, body.amount, body.fees)
        txn_id = ledger.add(db, body.account_id, txn, update_cash=body.update_cash, note=body.note,
                            native_price=native_price, fx_rate=fx_rate)
        return db.transactions.get(txn_id)
    except ledger.LedgerConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.put("/api/transactions/{txn_id}")
def update_transaction(txn_id: str, body: TransactionEdit, clerk_user_id: str = Depends(get_current_user_id)):
    row = _owned_transaction(txn_id, clerk_user_id)
    changes = body.model_dump(exclude_unset=True)
    _not_in_future(changes.get("trade_date"))
    try:
        ledger.edit(db, row, changes)
        return db.transactions.get(txn_id)
    except ledger.LedgerConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.delete("/api/transactions/{txn_id}")
def delete_transaction(txn_id: str, clerk_user_id: str = Depends(get_current_user_id)):
    row = _owned_transaction(txn_id, clerk_user_id)
    try:
        ledger.remove(db, row)
        return {"message": "Transaction deleted"}
    except ledger.LedgerConflict as e:
        raise HTTPException(status_code=409, detail=str(e))


def _import_keys(rows: List[Dict]) -> List[Dict]:
    """Each thing a file names once, with how many rows name it."""
    keys: Dict[str, Dict] = {}
    for row in rows:
        key = row["txn"].symbol
        if key:
            entry = keys.setdefault(key, {"key": key, "isin": row["isin"], "name": row["name"], "rows": 0})
            entry["rows"] += 1
    return list(keys.values())


def _plain_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\b(option|plan)\b", "", (text or "").lower()))


def _match_key(entry: Dict, known: Dict[str, Dict], schemes: Dict[str, Dict], clerk_user_id: str) -> Dict:
    """Match one name from a file by ISIN, then exact symbol, then exact name. Anything less certain is for the user to settle."""
    key, name = entry["key"], entry["name"]
    isin = entry["isin"] or (key if lookup.looks_like_isin(key) else None)

    def matched(result: Dict) -> Dict:
        return {**entry, "status": "matched", "match": result, "options": [], "partial": False}

    if isin in schemes:
        return matched(catalogue.fund_result(schemes[isin]))
    if key in known:
        return matched(known[key])

    options, partial = [], False
    for text in dict.fromkeys(t for t in (isin, key, name) if t):
        found = _search(text, clerk_user_id, limit=8)
        partial = partial or found["partial"]
        options = found["results"]
        listed = [r for r in options if r["region"] == "india" and not r.get("owned")]
        if text == isin and len(listed) == 1:
            return matched(listed[0])
        if text == key:
            exact = [r for r in listed if r["symbol"] in (key, f"{key}.BO")]
            if exact:
                return matched(exact[0])
        same_name = [r for r in options if _plain_name(r["name"]) == _plain_name(name or key)]
        if len(same_name) == 1:
            return matched(same_name[0])
        if options:
            break
    return {**entry, "status": "choose" if options else "not_found", "match": None, "options": options, "partial": partial}


def _match_import(rows: List[Dict], clerk_user_id: str) -> List[Dict]:
    keys = _import_keys(rows)
    known = {r["symbol"]: r for r in _catalogue_results(
        db.instruments.visible(clerk_user_id, [k["key"] for k in keys if SYMBOL_PATTERN.match(k["key"])]))}
    isins = {k["isin"] or k["key"] for k in keys if lookup.looks_like_isin(k["isin"] or k["key"])}
    schemes = db.fund_schemes.by_isins(sorted(isins))
    with ThreadPoolExecutor(6) as pool:
        return list(pool.map(lambda k: _match_key(k, known, schemes, clerk_user_id), keys))


def _foreign_rows_to_rupees(rows: List[Dict], currencies: Dict[str, str], foreign_prices: Optional[str]) -> None:
    """Convert the rows of foreign listings to rupees at each day's rate, when the file is in their own currency.

    A CSV doesn't say what currency its prices are in, so the user has to.
    """
    foreign = [r for r in rows if currencies.get(r["txn"].symbol, "INR") != "INR"]
    if not foreign or foreign_prices == "inr":
        return
    if foreign_prices is None:
        raise HTTPException(status_code=400, detail="This file has foreign shares. Say whether their prices are in rupees or in their own currency.")
    for currency in {currencies[r["txn"].symbol] for r in foreign}:
        mine = [r for r in foreign if currencies[r["txn"].symbol] == currency]
        try:
            rates = lookup.fx_rates(currency, [r["txn"].trade_date for r in mine])
        except lookup.LookupUnavailable as e:
            logger.error(f"Exchange rates for an import failed: {e}")
            raise HTTPException(status_code=502, detail="Exchange rates aren't answering right now. Try again in a minute.")
        for row in mine:
            txn = row["txn"]
            rate = (rates[txn.trade_date] or {}).get("rate")
            if not rate:
                raise HTTPException(status_code=400, detail=f"No {currency} exchange rate for line {row['line']}, {txn.trade_date}. Leave that company out and record it by hand.")
            if txn.price is not None:
                row["native_price"], row["fx_rate"] = txn.price, rate
                txn.price *= rate
            if txn.amount is not None:
                txn.amount *= rate
            txn.fees *= rate


@app.post("/api/transactions/import")
def import_transactions(body: TransactionImport, clerk_user_id: str = Depends(get_current_user_id)):
    """Preview (dry_run) or record a CSV of transactions into one account.

    The preview matches every company or fund the file names. Recording needs
    all of them settled: matches maps each name in the file to the ref of the
    search result it means, or to "skip" to leave its rows out.
    """
    _owned_account(body.account_id, clerk_user_id)
    parsed = parse_transactions_csv(body.csv)
    if body.dry_run:
        return {
            "dry_run": True,
            "columns": parsed["columns"],
            "rows": [
                {
                    "line": r["line"], "txn_type": r["txn"].txn_type, "trade_date": r["txn"].trade_date.isoformat(),
                    "symbol": r["txn"].symbol, "quantity": r["txn"].quantity if r["txn"].symbol else None,
                    "price": r["txn"].price, "amount": r["txn"].amount, "fees": r["txn"].fees, "note": r["note"],
                }
                for r in parsed["rows"]
            ],
            "errors": parsed["errors"],
            "instruments": _match_import(parsed["rows"], clerk_user_id),
        }

    names = [k["key"] for k in _import_keys(parsed["rows"])]
    unsettled = [n for n in names if not body.matches.get(n)]
    if unsettled:
        raise HTTPException(status_code=400, detail=f"Choose what {unsettled[0]} is, or leave its rows out, before importing.")
    added = {n: _add_by_ref(body.matches[n], clerk_user_id) for n in names if body.matches[n] != "skip"}
    _request_prices(sorted({r["symbol"] for r in added.values() if _needs_price(r)}))
    rows = []
    for row in parsed["rows"]:
        name = row["txn"].symbol
        if name and name not in added:
            continue
        if name:
            row["txn"].symbol = added[name]["symbol"]
        rows.append(row)
    _foreign_rows_to_rupees(rows, {r["symbol"]: r.get("currency") or "INR" for r in added.values()}, body.foreign_prices)
    try:
        result = ledger.import_rows(db, body.account_id, rows, update_cash=body.update_cash)
    except ledger.LedgerConflict as e:
        raise HTTPException(status_code=409, detail=str(e))
    return {"dry_run": False, **result, "skipped": len(parsed["rows"]) - len(rows),
            "errors": sorted(parsed["errors"] + result["errors"], key=lambda e: e["line"])}


# ---------------------------------------------------------------------------
# Performance: XIRR and absolute return on the user's own cash flows
# ---------------------------------------------------------------------------

PERFORMANCE_DISCLAIMER = (
    "Returns are worked out from the transactions and opening balances you recorded, at the latest prices "
    "in the app. They describe the past and do not predict future returns."
)


def _series(rows: List[Dict]) -> Series:
    return Series.of((date.fromisoformat(r["d"]), r["v"]) for r in rows)


@app.get("/api/portfolio/performance")
def portfolio_performance(
    range_: str = Query("1y", alias="range"),
    clerk_user_id: str = Depends(get_current_user_id),
):
    if range_ not in performance.RANGES:
        raise HTTPException(status_code=400, detail=f"range must be one of {list(performance.RANGES)}")
    try:
        rows = db.transactions.for_user(clerk_user_id)
        txns = [ledger.to_txn(r) for r in rows]
        if not txns:
            return {"available": False, "reason": "no_transactions", "disclaimer": PERFORMANCE_DISCLAIMER}
        today = datetime.now(IST).date()
        first = min(t.trade_date for t in txns)
        symbols = sorted({t.symbol for t in txns if t.symbol})
        instruments = {i["symbol"]: i for i in db.instruments.visible(clerk_user_id, symbols)}

        def price(symbol: str) -> Optional[float]:
            value = _number((instruments.get(symbol) or {}).get("current_price"))
            return value if value and value > 0 else None

        with ThreadPoolExecutor(8) as pool:
            closes = dict(zip(symbols, pool.map(lambda s: _series(db.prices.closes(s, first - timedelta(days=10))), symbols)))
        for symbol, instrument in instruments.items():
            if instrument.get("owner_clerk_user_id"):
                closes[symbol] = performance.own_asset_series(closes[symbol], [t for t in txns if t.symbol == symbol])
        estimates = [r["symbol"] for r in rows if r["txn_type"] == "opening_balance" and r["source"] == "system"]
        result = performance.compute(txns, {s: price(s) for s in symbols}, closes, today, range_, estimates)
        names = {i["symbol"]: i["name"] for i in instruments.values()}
        for holding in result.get("holdings", []) + (result.get("coverage") or {}).get("excluded", []):
            holding["name"] = names.get(holding["symbol"])
        result["disclaimer"] = PERFORMANCE_DISCLAIMER
        return result
    except Exception as e:
        logger.error(f"Error computing performance: {e}", exc_info=True)
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/api/projection/assumptions")
def projection_assumptions(clerk_user_id: str = Depends(get_current_user_id)):
    """The retirement projection's assumptions, shared by the Goals page and the Retirement agent."""
    return PROJECTION_ASSUMPTIONS


@app.delete("/api/reset-accounts")
def reset_accounts(clerk_user_id: str = Depends(get_current_user_id)):
    """Delete all accounts for the current user"""

    try:
        # Get user
        user = db.users.find_by_clerk_id(clerk_user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Get all accounts for user
        accounts = db.accounts.find_by_user(clerk_user_id)

        # Delete each account (positions will cascade delete)
        deleted_count = 0
        for account in accounts:
            try:
                # Positions are deleted automatically via CASCADE
                db.accounts.delete(account['id'])
                deleted_count += 1
            except Exception as e:
                logger.warning(f"Could not delete account {account['id']}: {e}")

        return {
            "message": f"Deleted {deleted_count} account(s)",
            "accounts_deleted": deleted_count
        }

    except Exception as e:
        logger.error(f"Error resetting accounts: {e}")
        raise HTTPException(status_code=500, detail=str(e))

@app.post("/api/populate-test-data")
def populate_test_data(clerk_user_id: str = Depends(get_current_user_id)):
    """Populate test data for the current user"""

    try:
        # Get user
        user = db.users.find_by_clerk_id(clerk_user_id)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        # Create accounts with test data
        accounts_data = [
            {
                "name": "EPF - Long-term",
                "purpose": "Primary retirement savings account with employer match",
                "cash": 5000.00,
                "positions": [
                    ("NIFTYBEES", 150),   # Nifty 50 ETF
                    ("MF120716", 100),    # UTI Nifty 50 Index Fund
                    ("LIQUIDBEES", 200),  # Liquid ETF (fixed income)
                    ("JUNIORBEES", 75),   # Nifty Next 50 ETF
                    ("BANKBEES", 50),     # Bank Nifty ETF
                ]
            },
            {
                "name": "PPF Account",
                "purpose": "Tax-free retirement growth account",
                "cash": 2500.00,
                "positions": [
                    ("NIFTYBEES", 80),    # Nifty 50 ETF
                    ("ITBEES", 60),       # IT sector ETF
                    ("GOLDBEES", 40),     # Gold ETF
                    ("SILVERBEES", 25),   # Silver ETF
                    ("MF120692", 30),     # ICICI Prudential Corporate Bond Fund
                    ("LIQUIDBEES", 45),   # Liquid ETF
                ]
            },
            {
                "name": "Demat / Trading Account",
                "purpose": "Taxable investment account for individual stocks",
                "cash": 10000.00,
                "positions": [
                    ("RELIANCE", 15),     # Reliance Industries
                    ("TCS", 50),          # Tata Consultancy Services
                    ("INFY", 10),         # Infosys
                    ("HDFCBANK", 25),     # HDFC Bank
                    ("ICICIBANK", 30),    # ICICI Bank
                    ("BHARTIARTL", 20),   # Bharti Airtel
                ]
            }
        ]

        created_accounts = []
        for account_data in accounts_data:
            # Create account
            account_id = db.accounts.create_account(
                clerk_user_id=clerk_user_id,
                account_name=account_data["name"],
                account_purpose=account_data["purpose"],
                cash_balance=Decimal(str(account_data["cash"]))
            )

            # Add positions
            for symbol, quantity in account_data["positions"]:
                try:
                    ledger.set_quantity(db, account_id, symbol, float(quantity), datetime.now(IST).date())
                except Exception as e:
                    logger.warning(f"Could not add position {symbol}: {e}")

            created_accounts.append(account_id)

        # Nobody may have held these before, so their prices can be old or missing
        held = sorted({symbol for account in accounts_data for symbol, _ in account["positions"]})
        _request_prices([r["symbol"] for r in db.instruments.visible(clerk_user_id, held) if _needs_price(r)])

        # Get all accounts with their positions for summary
        all_accounts = []
        for account_id in created_accounts:
            account = db.accounts.find_by_id(account_id)
            positions = db.positions.find_by_account(account_id)
            account['positions'] = positions
            all_accounts.append(account)

        return {
            "message": "Test data populated successfully",
            "accounts_created": len(created_accounts),
            "accounts": all_accounts
        }

    except Exception as e:
        logger.error(f"Error populating test data: {e}")
        raise HTTPException(status_code=500, detail=str(e))

# Lambda handler
handler = Mangum(app)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)