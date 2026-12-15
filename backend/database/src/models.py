"""
Database models and query builders
"""

import json
import re
from typing import Dict, List, Optional, Any
from datetime import datetime, date
from decimal import Decimal
from .client import DataAPIClient


class BaseModel:
    """Base class for database models"""
    
    table_name = None
    
    def __init__(self, db: DataAPIClient):
        self.db = db
        if not self.table_name:
            raise ValueError("table_name must be defined")
    
    def find_by_id(self, id: Any) -> Optional[Dict]:
        """Find a record by ID"""
        sql = f"SELECT * FROM {self.table_name} WHERE id = :id::uuid"
        return self.db.query_one(sql, [{'name': 'id', 'value': {'stringValue': str(id)}}])
    
    def find_all(self, limit: int = 100, offset: int = 0) -> List[Dict]:
        """Find all records with pagination"""
        sql = f"SELECT * FROM {self.table_name} LIMIT :limit OFFSET :offset"
        params = [
            {'name': 'limit', 'value': {'longValue': limit}},
            {'name': 'offset', 'value': {'longValue': offset}}
        ]
        return self.db.query(sql, params)
    
    def create(self, data: Dict, returning: str = 'id') -> str:
        """Create a new record"""
        return self.db.insert(self.table_name, data, returning=returning)
    
    def update(self, id: Any, data: Dict) -> int:
        """Update a record by ID"""
        return self.db.update(self.table_name, data, "id = :id::uuid", {'id': str(id)})
    
    def delete(self, id: Any) -> int:
        """Delete a record by ID"""
        return self.db.delete(self.table_name, "id = :id::uuid", {'id': str(id)})


class Users(BaseModel):
    """Users table operations"""
    table_name = 'users'
    
    def find_by_clerk_id(self, clerk_user_id: str) -> Optional[Dict]:
        """Find user by Clerk ID"""
        sql = f"SELECT * FROM {self.table_name} WHERE clerk_user_id = :clerk_id"
        params = [{'name': 'clerk_id', 'value': {'stringValue': clerk_user_id}}]
        return self.db.query_one(sql, params)
    
    def create_user(self, clerk_user_id: str, display_name: str = None, 
                   years_until_retirement: int = None,
                   target_retirement_income: Decimal = None) -> str:
        """Create a new user"""
        data = {
            'clerk_user_id': clerk_user_id,
            'display_name': display_name,
            'years_until_retirement': years_until_retirement,
            'target_retirement_income': target_retirement_income
        }
        # Remove None values
        data = {k: v for k, v in data.items() if v is not None}
        return self.db.insert(self.table_name, data, returning='clerk_user_id')


def _p(name: str, value: Any) -> Dict:
    """One Data API parameter; numbers go as text and are cast in the SQL."""
    if value is None:
        return {'name': name, 'value': {'isNull': True}}
    if isinstance(value, (date, datetime)):
        return {'name': name, 'value': {'stringValue': value.isoformat()}}
    if isinstance(value, (dict, list)):
        return {'name': name, 'value': {'stringValue': json.dumps(value)}}
    return {'name': name, 'value': {'stringValue': str(value)}}


class Instruments(BaseModel):
    """The catalogue: shared listings and funds, plus people's own assets.

    An own asset (owner_clerk_user_id set) must never reach anybody else, so
    anything that starts from a user's request reads through visible() or
    find_visible(). find_by_symbol() has no such check: it is for agents and
    the ledger, which start from holdings the user already has.
    """
    table_name = 'instruments'

    def visible(self, clerk_user_id: str, symbols: List[str] = None) -> List[Dict]:
        """The shared catalogue plus this user's own assets, optionally only the given symbols."""
        return self.db.query(
            f"""
            SELECT * FROM {self.table_name}
            WHERE (owner_clerk_user_id IS NULL OR owner_clerk_user_id = :user_id)
              AND (CAST(:symbols AS text) IS NULL OR symbol = ANY(string_to_array(:symbols, ',')))
            ORDER BY symbol
            """,
            [_p('user_id', clerk_user_id), _p('symbols', ','.join(symbols) if symbols is not None else None)],
        )

    def find_visible(self, symbol: str, clerk_user_id: str) -> Optional[Dict]:
        """The one ownership check behind every endpoint that takes a symbol."""
        return self.db.query_one(
            f"""
            SELECT * FROM {self.table_name}
            WHERE symbol = :symbol AND (owner_clerk_user_id IS NULL OR owner_clerk_user_id = :user_id)
            """,
            [_p('symbol', symbol), _p('user_id', clerk_user_id)],
        )

    def find_by_symbol(self, symbol: str) -> Optional[Dict]:
        """Find instrument by symbol, whoever owns it (see the class note)"""
        return self.db.query_one(f"SELECT * FROM {self.table_name} WHERE symbol = :symbol", [_p('symbol', symbol)])

    def search(self, query: str, clerk_user_id: str, limit: int = 20) -> List[Dict]:
        """Catalogue rows this user can see whose symbol, ISIN or name contains every word"""
        words = [w for w in query.lower().split() if w][:6]
        if not words:
            return []
        where = ' AND '.join(f"lower(symbol || ' ' || COALESCE(isin, '') || ' ' || name) LIKE :w{i}" for i in range(len(words)))
        return self.db.query(
            f"""
            SELECT * FROM {self.table_name}
            WHERE (owner_clerk_user_id IS NULL OR owner_clerk_user_id = :user_id) AND {where}
            ORDER BY (owner_clerk_user_id IS NULL), length(symbol), symbol LIMIT {int(limit)}
            """,
            [_p('user_id', clerk_user_id)] + [_p(f'w{i}', f"%{_like(w)}%") for i, w in enumerate(words)],
        )

    def add_listing(self, *, symbol: str, name: str, instrument_type: str, currency: str, classified_by: str,
                    asset_class: Dict, regions: Dict, sectors: Dict, category: str = None, isin: str = None,
                    yahoo_ticker: str = None, amfi_scheme_code: str = None) -> bool:
        """Add a company or fund to the shared catalogue, without a price (backend/pricer sets it).

        Returns False when the symbol is already there, which changes nothing.
        """
        row = self.db.query_one(
            f"""
            INSERT INTO {self.table_name} (symbol, name, instrument_type, currency, classified_by, category, isin,
                                           yahoo_ticker, amfi_scheme_code, allocation_asset_class, allocation_regions,
                                           allocation_sectors, price_status)
            VALUES (:symbol, :name, :type, :currency, :classified_by, :category, :isin, :yahoo, :amfi,
                    :asset_class::jsonb, :regions::jsonb, :sectors::jsonb, 'missing')
            ON CONFLICT (symbol) DO NOTHING RETURNING symbol
            """,
            [_p('symbol', symbol), _p('name', name[:255]), _p('type', instrument_type), _p('currency', currency),
             _p('classified_by', classified_by), _p('category', category[:160] if category else None), _p('isin', isin),
             _p('yahoo', yahoo_ticker), _p('amfi', amfi_scheme_code), _p('asset_class', asset_class),
             _p('regions', regions), _p('sectors', sectors)],
        )
        return row is not None

    # --- People's own assets -------------------------------------------------

    def create_own(self, clerk_user_id: str, *, symbol: str, name: str, category: str, instrument_type: str,
                   asset_class: Dict, regions: Dict, sectors: Dict) -> str:
        """Add an asset only its owner can see. It has no value until set_own_value()."""
        return self.db.query_one(
            f"""
            INSERT INTO {self.table_name} (symbol, name, instrument_type, category, classified_by, owner_clerk_user_id,
                                           allocation_asset_class, allocation_regions, allocation_sectors, price_status)
            VALUES (:symbol, :name, :type, :category, 'owner', :user_id,
                    :asset_class::jsonb, :regions::jsonb, :sectors::jsonb, 'missing')
            RETURNING symbol
            """,
            [_p('symbol', symbol), _p('name', name), _p('type', instrument_type), _p('category', category),
             _p('user_id', clerk_user_id), _p('asset_class', asset_class), _p('regions', regions), _p('sectors', sectors)],
        )['symbol']

    def rename_own(self, clerk_user_id: str, symbol: str, name: str) -> bool:
        return bool(self.db.query_one(
            f"UPDATE {self.table_name} SET name = :name, updated_at = NOW() "
            "WHERE symbol = :symbol AND owner_clerk_user_id = :user_id RETURNING symbol",
            [_p('name', name), _p('symbol', symbol), _p('user_id', clerk_user_id)],
        ))

    def set_own_value(self, clerk_user_id: str, symbol: str, value: float, valued_on: date) -> bool:
        """Record what the owner says one unit is worth on a date.

        The only price written outside backend/pricer, and only on a row this
        user owns: both statements name the owner, so a shared listing can't be
        changed through here. An older valuation joins the history without
        replacing a newer one.
        """
        owned = self.db.query_one(
            f"""
            INSERT INTO price_bars_daily (symbol, trade_date, close, source)
            SELECT symbol, :valued_on::date, :value::numeric, 'owner' FROM {self.table_name}
            WHERE symbol = :symbol AND owner_clerk_user_id = :user_id
            ON CONFLICT (symbol, trade_date) DO UPDATE SET close = EXCLUDED.close, ingested_at = NOW()
            RETURNING symbol
            """,
            [_p('symbol', symbol), _p('user_id', clerk_user_id), _p('value', value), _p('valued_on', valued_on)],
        )
        if not owned:
            return False
        self.db.execute(
            f"""
            UPDATE {self.table_name} i
            SET current_price = v.close, prev_close = NULL, price_source = 'owner', price_status = 'ok',
                price_as_of = (v.trade_date::timestamp AT TIME ZONE 'Asia/Kolkata'), updated_at = NOW()
            FROM (SELECT trade_date, close FROM price_bars_daily WHERE symbol = :symbol
                  ORDER BY trade_date DESC LIMIT 1) v
            WHERE i.symbol = :symbol AND i.owner_clerk_user_id = :user_id
            """,
            [_p('symbol', symbol), _p('user_id', clerk_user_id)],
        )
        return True

    def delete_own(self, clerk_user_id: str, symbol: str) -> bool:
        """Remove an own asset nobody holds or has recorded transactions for."""
        return bool(self.db.query_one(
            f"""
            DELETE FROM {self.table_name} i
            WHERE i.symbol = :symbol AND i.owner_clerk_user_id = :user_id
              AND NOT EXISTS (SELECT 1 FROM positions p WHERE p.symbol = i.symbol)
              AND NOT EXISTS (SELECT 1 FROM transactions t WHERE t.symbol = i.symbol)
            RETURNING i.symbol
            """,
            [_p('symbol', symbol), _p('user_id', clerk_user_id)],
        ))

    # --- The Tagger ------------------------------------------------------------

    def classify(self, symbol: str, *, asset_class: Dict, regions: Dict, sectors: Dict) -> bool:
        """Save the Tagger's allocations for an instrument that is waiting for them.

        Only a pending row changes, and never its name, type or price: those
        come from the exchange, AMFI or the owner.
        """
        return bool(self.db.query_one(
            f"""
            UPDATE {self.table_name}
            SET allocation_asset_class = :asset_class::jsonb, allocation_regions = :regions::jsonb,
                allocation_sectors = :sectors::jsonb, classified_by = 'ai', updated_at = NOW()
            WHERE symbol = :symbol AND classified_by = 'pending' RETURNING symbol
            """,
            [_p('asset_class', asset_class), _p('regions', regions), _p('sectors', sectors), _p('symbol', symbol)],
        ))


def _like(text: str) -> str:
    """Escape LIKE's wildcards, so a typed % or _ matches itself"""
    return re.sub(r'([\\%_])', r'\\\1', text)


class FundSchemes:
    """Every mutual fund scheme in AMFI's daily file (refreshed by backend/pricer), for search."""

    CURRENT = "nav_date >= CURRENT_DATE - 45"  # merged and matured schemes drop out of search

    def __init__(self, db_client: DataAPIClient):
        self.db = db_client

    def find(self, scheme_code: str) -> Optional[Dict]:
        return self.db.query_one("SELECT * FROM fund_schemes WHERE scheme_code = :code", [_p('code', scheme_code)])

    def by_isins(self, isins: List[str]) -> Dict[str, Dict]:
        if not isins:
            return {}
        rows = self.db.query(
            """
            SELECT * FROM fund_schemes
            WHERE isin_growth = ANY(string_to_array(:isins, ',')) OR isin_reinvest = ANY(string_to_array(:isins, ','))
            """,
            [_p('isins', ','.join(isins))],
        )
        return {isin: row for row in rows for isin in (row.get('isin_growth'), row.get('isin_reinvest')) if isin in isins}

    def search(self, query: str, limit: int = 20) -> List[Dict]:
        """Current schemes whose name contains every word. Direct and Growth options come first."""
        text = query.strip().lower()
        if re.fullmatch(r'inf[a-z0-9]{9}', text):
            return list(self.by_isins([text.upper()]).values())
        # Scheme names spell it both "small cap" and "smallcap"
        words = re.sub(r'\b(small|mid|large|flexi|multi|micro) ?cap\b', r'\1+cap', text).split()[:6]
        if not words or len(max(words, key=len)) < 2:
            return []
        where = ' AND '.join(f"lower(name) LIKE :w{i}" for i in range(len(words)))
        return self.db.query(
            f"""
            SELECT * FROM fund_schemes
            WHERE {self.CURRENT} AND {where}
            ORDER BY (lower(name) LIKE :starts) DESC, (name ILIKE '%growth%') DESC, (name ILIKE '%direct%') DESC,
                     length(name), name
            LIMIT {int(limit)}
            """,
            [_p(f'w{i}', f"%{_like(w).replace('+cap', '%cap')}%") for i, w in enumerate(words)] + [_p('starts', f"{_like(text)}%")],
        )

    def replace_current(self, rows: List[Dict], batch: int = 1500) -> int:
        """Upsert the day's schemes, many per Data API call."""
        for start in range(0, len(rows), batch):
            self.db.execute(
                """
                INSERT INTO fund_schemes (scheme_code, name, fund_house, category, isin_growth, isin_reinvest, nav, nav_date)
                SELECT scheme_code, left(name, 300), left(fund_house, 120), left(category, 160), isin_growth, isin_reinvest,
                       nav, nav_date
                FROM jsonb_to_recordset(:rows::jsonb) AS r(scheme_code text, name text, fund_house text, category text,
                                                           isin_growth text, isin_reinvest text, nav numeric, nav_date date)
                ON CONFLICT (scheme_code) DO UPDATE SET
                    name = EXCLUDED.name, fund_house = EXCLUDED.fund_house, category = EXCLUDED.category,
                    isin_growth = EXCLUDED.isin_growth, isin_reinvest = EXCLUDED.isin_reinvest,
                    nav = EXCLUDED.nav, nav_date = EXCLUDED.nav_date, updated_at = NOW()
                """,
                [_p('rows', rows[start:start + batch])],
            )
        return len(rows)


class Watchlist:
    """Symbols a user follows without holding them."""

    LIMIT = 50

    def __init__(self, db_client: DataAPIClient):
        self.db = db_client

    def list(self, clerk_user_id: str) -> List[Dict]:
        return self.db.query(
            """
            SELECT i.*, w.added_at::text AS watched_since
            FROM watchlist w JOIN instruments i ON i.symbol = w.symbol
            WHERE w.clerk_user_id = :user_id ORDER BY w.added_at DESC
            """,
            [_p('user_id', clerk_user_id)],
        )

    def has(self, clerk_user_id: str, symbol: str) -> bool:
        return self.db.query_one(
            "SELECT 1 AS found FROM watchlist WHERE clerk_user_id = :user_id AND symbol = :symbol",
            [_p('user_id', clerk_user_id), _p('symbol', symbol)],
        ) is not None

    def add(self, clerk_user_id: str, symbol: str) -> None:
        self.db.execute(
            "INSERT INTO watchlist (clerk_user_id, symbol) VALUES (:user_id, :symbol) ON CONFLICT DO NOTHING",
            [_p('user_id', clerk_user_id), _p('symbol', symbol)],
        )

    def remove(self, clerk_user_id: str, symbol: str) -> int:
        return self.db.delete('watchlist', "clerk_user_id = :user_id AND symbol = :symbol",
                              {'user_id': clerk_user_id, 'symbol': symbol})


class Accounts(BaseModel):
    """Accounts table operations"""
    table_name = 'accounts'
    
    def find_by_user(self, clerk_user_id: str) -> List[Dict]:
        """Find all accounts for a user"""
        sql = f"""
            SELECT * FROM {self.table_name} 
            WHERE clerk_user_id = :user_id 
            ORDER BY created_at DESC
        """
        params = [{'name': 'user_id', 'value': {'stringValue': clerk_user_id}}]
        return self.db.query(sql, params)
    
    def create_account(self, clerk_user_id: str, account_name: str,
                      account_purpose: str = None, cash_balance: Decimal = Decimal('0'),
                      cash_interest: Decimal = Decimal('0'), account_type: str = 'other') -> str:
        """Create a new account"""
        data = {
            'clerk_user_id': clerk_user_id,
            'account_name': account_name,
            'account_purpose': account_purpose,
            'cash_balance': cash_balance,
            'cash_interest': cash_interest,
            'account_type': account_type,
        }
        return self.db.insert(self.table_name, data, returning='id')

    def adjust_cash(self, account_id: str, delta: float) -> Optional[float]:
        """Add delta to the cash balance unless that would take it below zero.

        Returns the new balance, or None when the balance was too small.
        """
        row = self.db.query_one(
            """
            UPDATE accounts SET cash_balance = cash_balance + :delta::numeric
            WHERE id = :id::uuid AND cash_balance + :delta::numeric >= 0
            RETURNING cash_balance::float AS cash_balance
            """,
            [
                {'name': 'delta', 'value': {'stringValue': f"{delta:.2f}"}},
                {'name': 'id', 'value': {'stringValue': account_id}},
            ],
        )
        return row['cash_balance'] if row else None


class Positions(BaseModel):
    """Positions table operations"""
    table_name = 'positions'
    
    def find_by_account(self, account_id: str) -> List[Dict]:
        """Find all positions in an account"""
        sql = f"""
            SELECT p.*, i.name as instrument_name, i.instrument_type, i.current_price
            FROM {self.table_name} p
            JOIN instruments i ON p.symbol = i.symbol
            WHERE p.account_id = :account_id::uuid
            ORDER BY p.symbol
        """
        params = [{'name': 'account_id', 'value': {'stringValue': account_id}}]
        return self.db.query(sql, params)
    
    def find_by_account_with_instruments(self, account_id: str) -> List[Dict]:
        """Positions in an account, each with its full instrument row under 'instrument'.

        One query instead of one instrument lookup per position.
        """
        sql = f"""
            SELECT p.*, i.name AS instrument_name, i.instrument_type, i.current_price,
                   to_jsonb(i) AS instrument
            FROM {self.table_name} p
            JOIN instruments i ON p.symbol = i.symbol
            WHERE p.account_id = :account_id::uuid
            ORDER BY p.symbol
        """
        params = [{'name': 'account_id', 'value': {'stringValue': account_id}}]
        return self.db.query(sql, params)

    def for_symbol(self, clerk_user_id: str, symbol: str) -> List[Dict]:
        """Where a user holds one instrument"""
        return self.db.query(
            """
            SELECT p.id::text AS position_id, p.account_id::text AS account_id, a.account_name,
                   p.quantity::float AS quantity, p.avg_cost::float AS avg_cost, p.cost_basis::float AS cost_basis
            FROM positions p JOIN accounts a ON a.id = p.account_id
            WHERE a.clerk_user_id = :user_id AND p.symbol = :symbol ORDER BY a.account_name
            """,
            [_p('user_id', clerk_user_id), _p('symbol', symbol)],
        )

    def count_by_user(self, clerk_user_id: str) -> int:
        """Number of positions across all of a user's accounts"""
        sql = f"""
            SELECT COUNT(*) AS count
            FROM {self.table_name} p
            JOIN accounts a ON p.account_id = a.id
            WHERE a.clerk_user_id = :clerk_user_id
        """
        params = [{'name': 'clerk_user_id', 'value': {'stringValue': clerk_user_id}}]
        rows = self.db.query(sql, params)
        return int(rows[0]['count']) if rows else 0

    def get_portfolio_value(self, account_id: str) -> Dict:
        """Calculate total portfolio value using current prices from instruments table"""
        sql = """
            SELECT 
                COUNT(DISTINCT p.symbol) as num_positions,
                SUM(p.quantity * i.current_price) as total_value,
                SUM(p.quantity) as total_shares
            FROM positions p
            JOIN instruments i ON p.symbol = i.symbol
            WHERE p.account_id = :account_id::uuid
        """
        params = [
            {'name': 'account_id', 'value': {'stringValue': account_id}}
        ]
        result = self.db.query_one(sql, params)
        if result:
            return {
                'num_positions': result.get('num_positions', 0),
                'total_value': float(result.get('total_value', 0)) if result.get('total_value') else 0,
                'total_shares': float(result.get('total_shares', 0)) if result.get('total_shares') else 0
            }
        return {'num_positions': 0, 'total_value': 0, 'total_shares': 0}
    
    def add_position(self, account_id: str, symbol: str, quantity: Decimal) -> str:
        """Add or update a position"""
        # Use UPSERT to handle existing positions
        sql = """
            INSERT INTO positions (account_id, symbol, quantity, as_of_date)
            VALUES (:account_id::uuid, :symbol, :quantity::numeric, :as_of_date::date)
            ON CONFLICT (account_id, symbol) 
            DO UPDATE SET 
                quantity = EXCLUDED.quantity,
                as_of_date = EXCLUDED.as_of_date,
                updated_at = NOW()
            RETURNING id
        """
        params = [
            {'name': 'account_id', 'value': {'stringValue': account_id}},
            {'name': 'symbol', 'value': {'stringValue': symbol}},
            {'name': 'quantity', 'value': {'stringValue': str(quantity)}},
            {'name': 'as_of_date', 'value': {'stringValue': date.today().isoformat()}}
        ]
        response = self.db.execute(sql, params)
        if response.get('records'):
            return response['records'][0][0].get('stringValue')
        return None

    def find_holding(self, account_id: str, symbol: str) -> Optional[Dict]:
        sql = f"SELECT * FROM {self.table_name} WHERE account_id = :account_id::uuid AND symbol = :symbol"
        return self.db.query_one(sql, [
            {'name': 'account_id', 'value': {'stringValue': account_id}},
            {'name': 'symbol', 'value': {'stringValue': symbol}},
        ])

    def set_from_ledger(self, account_id: str, symbol: str, quantity: float, avg_cost: Optional[float],
                        cost_basis: Optional[float], first_buy_date: Optional[date]) -> None:
        """Write a holding's quantity and cost as the ledger computed them (src/ledger.py)."""
        def num(value, digits):
            return {'stringValue': f"{value:.{digits}f}"} if value is not None else {'isNull': True}

        self.db.execute(
            """
            INSERT INTO positions (account_id, symbol, quantity, avg_cost, cost_basis, first_buy_date, as_of_date)
            VALUES (:account_id::uuid, :symbol, :quantity::numeric, :avg_cost::numeric, :cost_basis::numeric,
                    :first_buy_date::date, CURRENT_DATE)
            ON CONFLICT (account_id, symbol) DO UPDATE SET
                quantity = EXCLUDED.quantity, avg_cost = EXCLUDED.avg_cost, cost_basis = EXCLUDED.cost_basis,
                first_buy_date = EXCLUDED.first_buy_date, as_of_date = CURRENT_DATE, updated_at = NOW()
            """,
            [
                {'name': 'account_id', 'value': {'stringValue': account_id}},
                {'name': 'symbol', 'value': {'stringValue': symbol}},
                {'name': 'quantity', 'value': num(quantity, 8)},
                {'name': 'avg_cost', 'value': num(avg_cost, 4)},
                {'name': 'cost_basis', 'value': num(cost_basis, 2)},
                {'name': 'first_buy_date', 'value': {'stringValue': first_buy_date.isoformat()} if first_buy_date else {'isNull': True}},
            ],
        )

    def delete_holding(self, account_id: str, symbol: str) -> int:
        return self.db.delete(self.table_name, "account_id = :account_id::uuid AND symbol = :symbol",
                              {'account_id': account_id, 'symbol': symbol})

    def all_holdings(self) -> List[Dict]:
        """Every (account, symbol) with a position, for one-off backfills."""
        return self.db.query(
            "SELECT p.account_id::text AS account_id, p.symbol, p.quantity::float AS quantity, "
            "COALESCE(p.as_of_date, p.created_at::date)::text AS as_of_date FROM positions p ORDER BY 1, 2"
        )


class Transactions(BaseModel):
    """The transaction ledger. Positions are derived from it by src/ledger.py."""
    table_name = 'transactions'

    COLUMNS = """t.id::text AS id, t.account_id::text AS account_id, t.txn_type, t.trade_date::text AS trade_date,
                 t.symbol, t.quantity::float AS quantity, t.price::float AS price, t.amount::float AS amount,
                 t.fees::float AS fees, t.cash_effect::float AS cash_effect, t.source, t.external_ref, t.note,
                 t.native_price::float AS native_price, t.fx_rate::float AS fx_rate,
                 t.created_at::text AS created_at, t.updated_at::text AS updated_at"""

    def get(self, txn_id: str) -> Optional[Dict]:
        return self.db.query_one(
            f"SELECT {self.COLUMNS}, a.clerk_user_id FROM transactions t JOIN accounts a ON a.id = t.account_id "
            "WHERE t.id = :id::uuid",
            [{'name': 'id', 'value': {'stringValue': txn_id}}],
        )

    def for_user(self, clerk_user_id: str, account_id: str = None, symbol: str = None) -> List[Dict]:
        where = ["a.clerk_user_id = :user_id"]
        params = [{'name': 'user_id', 'value': {'stringValue': clerk_user_id}}]
        if account_id:
            where.append("t.account_id = :account_id::uuid")
            params.append({'name': 'account_id', 'value': {'stringValue': account_id}})
        if symbol:
            where.append("t.symbol = :symbol")
            params.append({'name': 'symbol', 'value': {'stringValue': symbol}})
        return self.db.query(
            f"""
            SELECT {self.COLUMNS}, a.account_name, i.name AS instrument_name, i.currency
            FROM transactions t JOIN accounts a ON a.id = t.account_id LEFT JOIN instruments i ON i.symbol = t.symbol
            WHERE {' AND '.join(where)}
            ORDER BY t.trade_date DESC, t.created_at DESC
            """,
            params,
        )

    def for_holding(self, account_id: str, symbol: str) -> List[Dict]:
        return self.db.query(
            f"SELECT {self.COLUMNS} FROM transactions t WHERE t.account_id = :account_id::uuid AND t.symbol = :symbol",
            [
                {'name': 'account_id', 'value': {'stringValue': account_id}},
                {'name': 'symbol', 'value': {'stringValue': symbol}},
            ],
        )

    def estimated_openings(self, symbol: str) -> List[Dict]:
        """Opening balances the app valued itself, not yet corrected by the user."""
        return self.db.query(
            f"""SELECT {self.COLUMNS} FROM transactions t
                WHERE t.symbol = :symbol AND t.txn_type = 'opening_balance' AND t.source = 'system'""",
            [{'name': 'symbol', 'value': {'stringValue': symbol}}],
        )

    INSERT_SQL = """
        INSERT INTO transactions (account_id, txn_type, trade_date, symbol, quantity, price, amount, fees,
                                  cash_effect, source, external_ref, note, native_price, fx_rate)
        VALUES (:account_id::uuid, :txn_type, :trade_date::date, :symbol, :quantity::numeric, :price::numeric,
                :amount::numeric, :fees::numeric, :cash_effect::numeric, :source, :external_ref, :note,
                :native_price::numeric, :fx_rate::numeric)
        ON CONFLICT (account_id, source, external_ref) DO NOTHING
    """

    @staticmethod
    def _params(account_id: str, row: Dict) -> List[Dict]:
        def num(key, digits):
            value = row.get(key)
            return {'stringValue': f"{value:.{digits}f}"} if value is not None else {'isNull': True}

        def text(key):
            value = row.get(key)
            return {'stringValue': str(value)} if value not in (None, "") else {'isNull': True}

        return [
            {'name': 'account_id', 'value': {'stringValue': account_id}},
            {'name': 'txn_type', 'value': {'stringValue': row['txn_type']}},
            {'name': 'trade_date', 'value': {'stringValue': row['trade_date'].isoformat()}},
            {'name': 'symbol', 'value': text('symbol')},
            {'name': 'quantity', 'value': num('quantity', 8)},
            {'name': 'price', 'value': num('price', 4)},
            {'name': 'amount', 'value': num('amount', 2)},
            {'name': 'fees', 'value': {'stringValue': f"{row.get('fees') or 0:.2f}"}},
            {'name': 'cash_effect', 'value': {'stringValue': f"{row.get('cash_effect') or 0:.2f}"}},
            {'name': 'source', 'value': {'stringValue': row.get('source', 'manual')}},
            {'name': 'external_ref', 'value': text('external_ref')},
            {'name': 'note', 'value': text('note')},
            {'name': 'native_price', 'value': num('native_price', 6)},
            {'name': 'fx_rate', 'value': num('fx_rate', 6)},
        ]

    def insert_row(self, account_id: str, row: Dict) -> Optional[str]:
        """Insert one ledger row; returns its id, or None when (source, external_ref) is already there."""
        found = self.db.query_one(self.INSERT_SQL + " RETURNING id::text AS id", self._params(account_id, row))
        return found['id'] if found else None

    def insert_many(self, account_id: str, rows: List[Dict], batch: int = 200) -> None:
        """Insert many rows in batched Data API calls (CSV import); duplicates are skipped."""
        sets = [self._params(account_id, row) for row in rows]
        for start in range(0, len(sets), batch):
            self.db.batch_execute(self.INSERT_SQL, sets[start:start + batch])

    def refs(self, account_id: str, source: str) -> set:
        rows = self.db.query(
            "SELECT external_ref FROM transactions WHERE account_id = :account_id::uuid AND source = :source "
            "AND external_ref IS NOT NULL",
            [
                {'name': 'account_id', 'value': {'stringValue': account_id}},
                {'name': 'source', 'value': {'stringValue': source}},
            ],
        )
        return {r['external_ref'] for r in rows}

    def update_row(self, txn_id: str, fields: Dict) -> int:
        return self.db.update(self.table_name, fields, "id = :id::uuid", {'id': txn_id})

    def delete_holding(self, account_id: str, symbol: str) -> int:
        return self.db.delete(self.table_name, "account_id = :account_id::uuid AND symbol = :symbol",
                              {'account_id': account_id, 'symbol': symbol})


class Prices:
    """Daily closes (price_bars_daily) and index series (market_series) for returns."""

    def __init__(self, db_client: DataAPIClient):
        self.db = db_client

    def close_on_or_before(self, symbol: str, day: date) -> Optional[float]:
        row = self.db.query_one(
            """
            SELECT close::float AS close FROM price_bars_daily
            WHERE symbol = :symbol AND trade_date <= :day::date AND close > 0
            ORDER BY trade_date DESC LIMIT 1
            """,
            [
                {'name': 'symbol', 'value': {'stringValue': symbol}},
                {'name': 'day', 'value': {'stringValue': day.isoformat()}},
            ],
        )
        return row['close'] if row else None

    def closes(self, symbol: str, start: date) -> List[Dict]:
        return self.db.query(
            """
            SELECT trade_date::text AS d, close::float AS v FROM price_bars_daily
            WHERE symbol = :symbol AND trade_date >= :start::date AND close > 0 ORDER BY trade_date
            """,
            [
                {'name': 'symbol', 'value': {'stringValue': symbol}},
                {'name': 'start', 'value': {'stringValue': start.isoformat()}},
            ],
        )

    def bars(self, symbol: str, start: date) -> List[Dict]:
        """Daily OHLC bars, oldest first. NAV funds have a close only."""
        return self.db.query(
            """
            SELECT trade_date::text AS d, open::float AS o, high::float AS h, low::float AS l,
                   close::float AS c, source
            FROM price_bars_daily
            WHERE symbol = :symbol AND trade_date >= :start::date AND close > 0 ORDER BY trade_date
            """,
            [
                {'name': 'symbol', 'value': {'stringValue': symbol}},
                {'name': 'start', 'value': {'stringValue': start.isoformat()}},
            ],
        )

    def series(self, series_id: str, start: date) -> List[Dict]:
        return self.db.query(
            """
            SELECT obs_date::text AS d, value::float AS v FROM market_series
            WHERE series_id = :series_id AND obs_date >= :start::date ORDER BY obs_date
            """,
            [
                {'name': 'series_id', 'value': {'stringValue': series_id}},
                {'name': 'start', 'value': {'stringValue': start.isoformat()}},
            ],
        )


class Jobs(BaseModel):
    """Jobs table operations"""
    table_name = 'jobs'
    
    def create_job(self, clerk_user_id: str, job_type: str, 
                  request_payload: Dict = None) -> str:
        """Create a new job"""
        data = {
            'clerk_user_id': clerk_user_id,
            'job_type': job_type,
            'status': 'pending',
            'request_payload': request_payload
        }
        return self.db.insert(self.table_name, data, returning='id')
    
    def update_status(self, job_id: str, status: str, error_message: str = None) -> int:
        """Update job status"""
        data = {'status': status}
        
        if status == 'running':
            data['started_at'] = datetime.utcnow()
        elif status in ['completed', 'failed']:
            data['completed_at'] = datetime.utcnow()
        
        if error_message:
            data['error_message'] = error_message
        
        return self.db.update(self.table_name, data, "id = :id::uuid", {'id': job_id})
    
    def update_report(self, job_id: str, report_payload: Dict) -> int:
        """Update job with Reporter agent's analysis"""
        data = {'report_payload': report_payload}
        return self.db.update(self.table_name, data, "id = :id::uuid", {'id': job_id})
    
    def update_charts(self, job_id: str, charts_payload: Dict) -> int:
        """Update job with Charter agent's visualization data"""
        data = {'charts_payload': charts_payload}
        return self.db.update(self.table_name, data, "id = :id::uuid", {'id': job_id})
    
    def update_retirement(self, job_id: str, retirement_payload: Dict) -> int:
        """Update job with Retirement agent's projections"""
        data = {'retirement_payload': retirement_payload}
        return self.db.update(self.table_name, data, "id = :id::uuid", {'id': job_id})
    
    def update_summary(self, job_id: str, summary_payload: Dict) -> int:
        """Update job with Planner's final summary"""
        data = {'summary_payload': summary_payload}
        return self.db.update(self.table_name, data, "id = :id::uuid", {'id': job_id})

    def find_by_user(self, clerk_user_id: str, status: str = None, 
                    limit: int = 20) -> List[Dict]:
        """Find jobs for a user"""
        if status:
            sql = f"""
                SELECT * FROM {self.table_name}
                WHERE clerk_user_id = :user_id AND status = :status
                ORDER BY created_at DESC
                LIMIT :limit
            """
            params = [
                {'name': 'user_id', 'value': {'stringValue': clerk_user_id}},
                {'name': 'status', 'value': {'stringValue': status}},
                {'name': 'limit', 'value': {'longValue': limit}}
            ]
        else:
            sql = f"""
                SELECT * FROM {self.table_name}
                WHERE clerk_user_id = :user_id
                ORDER BY created_at DESC
                LIMIT :limit
            """
            params = [
                {'name': 'user_id', 'value': {'stringValue': clerk_user_id}},
                {'name': 'limit', 'value': {'longValue': limit}}
            ]

        return self.db.query(sql, params)

    def find_summaries_by_user(self, clerk_user_id: str, limit: int = 20) -> List[Dict]:
        """A user's jobs without the large JSONB payloads.

        Keeps a list of many jobs well under the Data API's 1 MiB response
        limit. The flags say which agents delivered; report_excerpt feeds the
        dashboard's "latest insight".
        """
        sql = f"""
            SELECT id, clerk_user_id, job_type, status, request_payload, error_message,
                   created_at, started_at, completed_at, updated_at,
                   (report_payload->>'content') IS NOT NULL AS has_report,
                   CASE WHEN jsonb_typeof(charts_payload) = 'object'
                        THEN (SELECT COUNT(*) FROM jsonb_object_keys(charts_payload))
                        ELSE 0 END AS chart_count,
                   (retirement_payload->>'analysis') IS NOT NULL AS has_retirement,
                   LEFT(report_payload->>'content', 600) AS report_excerpt,
                   report_payload->>'kb_status' AS kb_status
            FROM {self.table_name}
            WHERE clerk_user_id = :user_id
            ORDER BY created_at DESC
            LIMIT :limit
        """
        params = [
            {'name': 'user_id', 'value': {'stringValue': clerk_user_id}},
            {'name': 'limit', 'value': {'longValue': limit}}
        ]
        return self.db.query(sql, params)


class Market:
    """Read side of the market pipeline (written by backend/market).

    Index-level data only; nothing here depends on the user.
    """

    def __init__(self, db_client: DataAPIClient):
        self.db = db_client

    def latest_signal(self, method_version: str) -> Optional[Dict]:
        return self.db.query_one(
            """
            SELECT as_of::text AS as_of, method_version, valuation_score::float AS valuation_score, zone,
                   indicators, history_stats, narrative, created_at::text AS created_at
            FROM market_signals
            WHERE method_version = :method_version
            ORDER BY as_of DESC LIMIT 1
            """,
            [{'name': 'method_version', 'value': {'stringValue': method_version}}],
        )

    def signal_on(self, as_of: date, method_version: str) -> Optional[Dict]:
        return self.db.query_one(
            """
            SELECT as_of::text AS as_of, method_version, valuation_score::float AS valuation_score, zone,
                   indicators, history_stats, narrative, created_at::text AS created_at
            FROM market_signals
            WHERE as_of = :as_of::date AND method_version = :method_version
            """,
            [
                {'name': 'as_of', 'value': {'stringValue': as_of.isoformat()}},
                {'name': 'method_version', 'value': {'stringValue': method_version}},
            ],
        )

    def set_narrative(self, as_of: date, method_version: str, narrative: Dict) -> int:
        """Store the day's shared narrative (backend/signals) on its signal row"""
        return self.db.update(
            'market_signals',
            {'narrative': narrative},
            "as_of = :as_of::date AND method_version = :method_version",
            {'as_of': as_of.isoformat(), 'method_version': method_version},
        )

    def chart(self, chart_id: str, method_version: str) -> Optional[Dict]:
        return self.db.query_one(
            """
            SELECT as_of::text AS as_of, payload, updated_at::text AS updated_at
            FROM market_charts
            WHERE chart_id = :chart_id AND method_version = :method_version
            """,
            [
                {'name': 'chart_id', 'value': {'stringValue': chart_id}},
                {'name': 'method_version', 'value': {'stringValue': method_version}},
            ],
        )

    def holidays(self, start: date, end: date) -> List[date]:
        rows = self.db.query(
            """
            SELECT trade_date::text AS d FROM market_holidays
            WHERE trade_date BETWEEN :start::date AND :end::date ORDER BY trade_date
            """,
            [
                {'name': 'start', 'value': {'stringValue': start.isoformat()}},
                {'name': 'end', 'value': {'stringValue': end.isoformat()}},
            ],
        )
        return [date.fromisoformat(r['d']) for r in rows]


class AiFeedback:
    """"Report a problem" on AI-written text (migration 006)"""

    SURFACES = ('report', 'retirement', 'charts', 'market_narrative', 'other')
    CATEGORIES = ('advice', 'wrong_number', 'outdated', 'unclear', 'other')

    def __init__(self, db_client: DataAPIClient):
        self.db = db_client

    def create(self, clerk_user_id: str, surface: str, category: str,
               message: Optional[str] = None, job_id: Optional[str] = None) -> str:
        return self.db.query_one(
            """
            INSERT INTO ai_feedback (clerk_user_id, job_id, surface, category, message)
            VALUES (:user_id, CAST(:job_id AS uuid), :surface, :category, :message)
            RETURNING id::text AS id
            """,
            [
                {'name': 'user_id', 'value': {'stringValue': clerk_user_id}},
                {'name': 'job_id', 'value': {'stringValue': job_id} if job_id else {'isNull': True}},
                {'name': 'surface', 'value': {'stringValue': surface}},
                {'name': 'category', 'value': {'stringValue': category}},
                {'name': 'message', 'value': {'stringValue': message} if message else {'isNull': True}},
            ],
        )['id']

    def count_since(self, clerk_user_id: str, since: datetime) -> int:
        row = self.db.query_one(
            """
            SELECT COUNT(*) AS n FROM ai_feedback
            WHERE clerk_user_id = :user_id AND created_at >= :since::timestamptz
            """,
            [
                {'name': 'user_id', 'value': {'stringValue': clerk_user_id}},
                {'name': 'since', 'value': {'stringValue': since.isoformat()}},
            ],
        )
        return int(row['n']) if row else 0


class Database:
    """Main database interface providing access to all models"""

    def __init__(self, cluster_arn: str = None, secret_arn: str = None,
                 database: str = None, region: str = None):
        """Initialize database with all model classes"""
        self.client = DataAPIClient(cluster_arn, secret_arn, database, region)

        # Initialize all models
        self.users = Users(self.client)
        self.instruments = Instruments(self.client)
        self.fund_schemes = FundSchemes(self.client)
        self.watchlist = Watchlist(self.client)
        self.accounts = Accounts(self.client)
        self.positions = Positions(self.client)
        self.jobs = Jobs(self.client)
        self.market = Market(self.client)
        self.transactions = Transactions(self.client)
        self.prices = Prices(self.client)
        self.ai_feedback = AiFeedback(self.client)
    
    def execute_raw(self, sql: str, parameters: List[Dict] = None) -> Dict:
        """Execute raw SQL for complex queries"""
        return self.client.execute(sql, parameters)
    
    def query_raw(self, sql: str, parameters: List[Dict] = None) -> List[Dict]:
        """Execute raw SELECT query"""
        return self.client.query(sql, parameters)