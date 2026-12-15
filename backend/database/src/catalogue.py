"""
What can be held, and how it is named and classified.

The catalogue is open: people add any company on the exchanges below, any
mutual fund in AMFI's list, and their own assets that have no market price.
Everything here is a pure function, shared by the API (search and add), the
pricer (currency and closing time) and the agents (labels).

Symbols are the catalogue's key and never clash between markets:

    RELIANCE        NSE (the plain symbol, as in broker files)
    XYZ.BO          listed only on BSE
    AAPL.US         a US listing; other markets keep Yahoo's suffix (VOD.L)
    MF122639        an AMFI scheme code
    OWN-7K2M9QXA    somebody's own asset, visible only to them

A ref says where to look something up before it is in the catalogue:
"yahoo:RELIANCE.NS" or "amfi:122639".
"""

import html
import re
import secrets
from dataclasses import dataclass
from datetime import time
from typing import Dict, Iterable, List, Optional, Tuple

SYMBOL_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9&._-]{0,19}$")
REF_PATTERN = re.compile(r"^(yahoo:[A-Z0-9][A-Z0-9&._-]{0,24}|amfi:\d{4,8})$")
FUND_PREFIX = "MF"
OWN_PREFIX = "OWN-"
PENDING = "pending"  # instruments.classified_by while the Tagger still has to look


# ---------------------------------------------------------------------------
# Exchanges
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Exchange:
    label: str
    yahoo_suffix: str
    suffix: str  # ours
    currency: str
    region: str  # a RegionType in schemas.py
    timezone: str
    close: time
    divisor: int = 1  # London quotes in pence


_NY = ("USD", "north_america", "America/New_York", time(16, 0))

# Keyed by the exchange code Yahoo returns. Anything not listed here (futures,
# crypto, OTC and secondary listings) can't be added. The US venues share one
# label: a saved listing keeps its suffix, which doesn't say which of them it's on.
EXCHANGES: Dict[str, Exchange] = {
    "NSI": Exchange("NSE", ".NS", "", "INR", "india", "Asia/Kolkata", time(15, 30)),
    "BSE": Exchange("BSE", ".BO", ".BO", "INR", "india", "Asia/Kolkata", time(15, 30)),
    "NMS": Exchange("US", "", ".US", *_NY),
    "NGM": Exchange("US", "", ".US", *_NY),
    "NCM": Exchange("US", "", ".US", *_NY),
    "NYQ": Exchange("US", "", ".US", *_NY),
    "ASE": Exchange("US", "", ".US", *_NY),
    "PCX": Exchange("US", "", ".US", *_NY),
    "BTS": Exchange("US", "", ".US", *_NY),
    "LSE": Exchange("London", ".L", ".L", "GBP", "europe", "Europe/London", time(16, 30), 100),
    "GER": Exchange("Xetra", ".DE", ".DE", "EUR", "europe", "Europe/Berlin", time(17, 30)),
    "PAR": Exchange("Paris", ".PA", ".PA", "EUR", "europe", "Europe/Paris", time(17, 30)),
    "AMS": Exchange("Amsterdam", ".AS", ".AS", "EUR", "europe", "Europe/Amsterdam", time(17, 30)),
    "MIL": Exchange("Milan", ".MI", ".MI", "EUR", "europe", "Europe/Rome", time(17, 30)),
    "MCE": Exchange("Madrid", ".MC", ".MC", "EUR", "europe", "Europe/Madrid", time(17, 30)),
    "EBS": Exchange("Swiss", ".SW", ".SW", "CHF", "europe", "Europe/Zurich", time(17, 30)),
    "JPX": Exchange("Tokyo", ".T", ".T", "JPY", "asia", "Asia/Tokyo", time(15, 30)),
    "HKG": Exchange("Hong Kong", ".HK", ".HK", "HKD", "asia", "Asia/Hong_Kong", time(16, 0)),
    "SES": Exchange("Singapore", ".SI", ".SI", "SGD", "asia", "Asia/Singapore", time(17, 0)),
    "TOR": Exchange("Toronto", ".TO", ".TO", "CAD", "north_america", "America/Toronto", time(16, 0)),
    "ASX": Exchange("Australia", ".AX", ".AX", "AUD", "oceania", "Australia/Sydney", time(16, 0)),
}
_BY_SUFFIX = {e.yahoo_suffix: e for e in EXCHANGES.values() if e.yahoo_suffix}
_US = EXCHANGES["NYQ"]
CURRENCIES = sorted({e.currency for e in EXCHANGES.values() if e.currency != "INR"})


def exchange_for_ticker(ticker: str) -> Exchange:
    """The market a Yahoo ticker trades on, from its suffix (no suffix means the US)."""
    dot = ticker.rfind(".")
    return _BY_SUFFIX.get(ticker[dot:], _US) if dot > 0 else _US


def is_foreign(ticker: Optional[str]) -> bool:
    return bool(ticker) and exchange_for_ticker(ticker).currency != "INR"


def symbol_for_ticker(ticker: str) -> Optional[str]:
    """Our catalogue symbol for a Yahoo ticker; None when it can't be one."""
    ticker = ticker.strip().upper()
    exchange = exchange_for_ticker(ticker)
    base = ticker[: -len(exchange.yahoo_suffix)] if exchange.yahoo_suffix else ticker
    symbol = f"{base}{exchange.suffix}"
    # An Indian symbol that looks like one of our own prefixes would be ambiguous
    if not SYMBOL_PATTERN.match(symbol) or is_fund_symbol(symbol) or symbol.startswith(OWN_PREFIX):
        return None
    return symbol


def symbol_for_scheme(scheme_code: str) -> str:
    return f"{FUND_PREFIX}{scheme_code}"


def is_fund_symbol(symbol: str) -> bool:
    return bool(re.match(rf"^{FUND_PREFIX}\d{{4,8}}$", symbol or ""))


def is_own_symbol(symbol: str) -> bool:
    return (symbol or "").startswith(OWN_PREFIX)


def spoken_names(symbol: str, name: Optional[str]) -> List[str]:
    """Every way a text may name a holding, for the checks on named securities: AAPL.US, AAPL and Apple Inc."""
    return list(dict.fromkeys(n for n in (symbol, label(symbol, safe_name(name)), safe_name(name)) if n))


def new_own_symbol() -> str:
    """A random key, so nobody can guess or enumerate another person's assets."""
    alphabet = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
    return OWN_PREFIX + "".join(secrets.choice(alphabet) for _ in range(10))


def label(symbol: str, name: Optional[str]) -> str:
    """What to call a holding in text: the ticker people know (RELIANCE, AAPL), or the name when the symbol is only a code.

    The same rule as labelOf in frontend/lib/instruments.ts.
    """
    if name and (is_fund_symbol(symbol) or is_own_symbol(symbol)):
        return name
    ticker = re.sub(r"\.[A-Z]+$", "", symbol)
    return ticker if re.search("[A-Z]", ticker) else name or symbol


def safe_name(name: Optional[str]) -> str:
    """A name as it may appear in a model's input: one short phrase, cut where a second sentence starts.

    People name their own assets, so a name can try to carry an instruction.
    """
    return re.split(r"[!?\n]|\.\s+(?=[A-Za-z]+ [a-z])", name or "", maxsplit=1)[0].strip()[:120]


# ---------------------------------------------------------------------------
# Classification from market data (no AI)
# ---------------------------------------------------------------------------

YAHOO_SECTORS = {
    "Technology": "technology",
    "Healthcare": "healthcare",
    "Financial Services": "financials",
    "Consumer Cyclical": "consumer_discretionary",
    "Consumer Defensive": "consumer_staples",
    "Industrials": "industrials",
    "Energy": "energy",
    "Basic Materials": "materials",
    "Utilities": "utilities",
    "Real Estate": "real_estate",
    "Communication Services": "communication",
}

# Yahoo files NSE's ETFs under "EQUITY", so their names have to say what they are
ETF_NAME = re.compile(r"\b(etf|etfs|exchange traded|bees|index fund)\b|bees$", re.IGNORECASE)
TRUST_NAME = re.compile(r"\b(reit|real estate investment trust|invit|infrastructure (investment )?trust)\b", re.IGNORECASE)


@dataclass
class Classification:
    instrument_type: str
    asset_class: Dict[str, float]
    regions: Dict[str, float]
    sectors: Dict[str, float]
    classified_by: str


def classify_company(name: str, quote_type: str, sector: Optional[str], exchange: Exchange) -> Classification:
    """A listing's type and allocations from the exchange data.

    A company sits wholly in its sector. A fund that trades like a share holds
    many things, so it is left pending for the Tagger instead of guessed.
    """
    regions = {exchange.region: 100.0}
    if quote_type == "ETF" or (not sector and ETF_NAME.search(name or "")):
        return Classification("etf", {}, {}, {}, PENDING)
    if TRUST_NAME.search(name or ""):
        return Classification("reit", {"real_estate": 100.0}, regions, {"real_estate": 100.0}, "market")
    ours = YAHOO_SECTORS.get(sector or "")
    if not ours:
        # Still certainly a share; only the sector is unknown
        return Classification("stock", {"equity": 100.0}, regions, {"other": 100.0}, PENDING)
    return Classification("stock", {"equity": 100.0}, regions, {ours: 100.0}, "market")


def classify_fund(category: Optional[str], name: str) -> Classification:
    """A mutual fund's allocations from SEBI's category, as AMFI publishes it.

    Only what the category settles is filled in. Index, hybrid, sectoral and
    overseas funds depend on what they hold, so they are pending for the Tagger.
    """
    c = (category or "").lower()
    n = (name or "").lower()
    pending = Classification("mutual_fund", {}, {}, {}, PENDING)
    india = {"india": 100.0}

    if "gold etf" in c or "silver etf" in c:
        return Classification("mutual_fund", {"commodities": 100.0}, {"global": 100.0}, {"commodities": 100.0}, "amfi")
    if any(word in c for word in ("hybrid", "index fund", "etf", "exchange traded", "fund of funds", "fof", "overseas",
                                  "solution oriented", "children", "retirement", "life cycle")):
        return pending
    if c.startswith("equity scheme") or c == "growth" or c == "elss":
        if "sectoral" in c or "thematic" in c:
            return Classification("mutual_fund", {"equity": 100.0}, india, {"other": 100.0}, PENDING)
        return Classification("mutual_fund", {"equity": 100.0}, india, {"diversified": 100.0}, "amfi")
    if c.startswith(("debt scheme", "income", "gilt")) or "fixed term" in c:
        if "gilt" in c or "gilt" in n:
            sectors = {"government_related": 100.0}
        elif any(word in c for word in ("corporate bond", "credit risk", "banking and psu")):
            sectors = {"corporate": 100.0}
        else:
            sectors = {"diversified": 100.0}
        return Classification("mutual_fund", {"fixed_income": 100.0}, india, sectors, "amfi")
    return pending


def fund_name(scheme: str, plan: str = "", option: str = "") -> str:
    """"Parag Parikh Flexi Cap Fund - Direct Plan - Growth" from AMFI's three columns."""
    parts = [scheme.strip()]
    for extra in (plan.strip(), option.strip()):
        if extra and extra != "-" and extra.lower() not in " - ".join(parts).lower():
            parts.append(extra)
    return " - ".join(parts)


# ---------------------------------------------------------------------------
# People's own assets
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class OwnKind:
    label: str
    instrument_type: str
    asset_class: str
    sector: str


OWN_KINDS: Dict[str, OwnKind] = {
    "private_company": OwnKind("Private company", "stock", "equity", "other"),
    "unlisted_shares": OwnKind("Unlisted shares", "stock", "equity", "other"),
    "fixed_deposit": OwnKind("Fixed deposit", "deposit", "fixed_income", "other"),
    "bond": OwnKind("Bond", "bond", "fixed_income", "corporate"),
    "gold": OwnKind("Gold or silver", "commodity", "commodities", "commodities"),
    "property": OwnKind("Property", "property", "real_estate", "real_estate"),
    "other": OwnKind("Something else", "other", "alternatives", "other"),
}


def clean_own_name(name: str) -> str:
    """One line of ordinary text; raises ValueError with a message for the user."""
    text = re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f<>{}\[\]|`]", " ", name or "")).strip()
    if len(text) < 2:
        raise ValueError("Give it a name of at least two characters.")
    if len(text) > 80:
        raise ValueError("Keep the name under 80 characters.")
    return text


# ---------------------------------------------------------------------------
# Search results
# ---------------------------------------------------------------------------

def company_result(quote: Dict) -> Optional[Dict]:
    """One Yahoo search hit as a search result; None for anything that can't be held here."""
    ticker = str(quote.get("symbol") or "").upper()
    exchange = EXCHANGES.get(quote.get("exchange") or "")
    if quote.get("quoteType") not in ("EQUITY", "ETF") or not exchange or not ticker.endswith(exchange.yahoo_suffix):
        return None
    symbol = symbol_for_ticker(ticker)
    if not symbol or not REF_PATTERN.match(f"yahoo:{ticker}"):
        return None
    # Yahoo sends some names HTML-encoded: "Holidays &amp; Resorts"
    name = html.unescape(quote.get("longname") or quote.get("shortname") or symbol).strip()[:255]
    kind = classify_company(name, quote["quoteType"], quote.get("sector"), exchange)
    return {
        "ref": f"yahoo:{ticker}", "symbol": symbol, "name": name, "instrument_type": kind.instrument_type,
        "exchange": exchange.label, "region": exchange.region, "currency": exchange.currency,
        "category": quote.get("industry") or quote.get("sector"), "sector": quote.get("sector"),
    }


def fund_result(row: Dict) -> Dict:
    return {
        "ref": f"amfi:{row['scheme_code']}", "symbol": symbol_for_scheme(row["scheme_code"]), "name": row["name"],
        "instrument_type": "mutual_fund", "exchange": "AMFI", "region": "india", "currency": "INR",
        "category": row.get("category"), "sector": None,
    }


def _same_company(name: str) -> str:
    text = re.sub(r"\b(limited|ltd|inc|incorporated|corp|corporation|plc|company|co|the)\b", "", (name or "").lower())
    return re.sub(r"[^a-z0-9]", "", text)


def _match_rank(query: str, result: Dict) -> int:
    q = query.strip().lower()
    symbol = result["symbol"].lower()
    name = result["name"].lower()
    if symbol == q or symbol.rsplit(".", 1)[0] == q:
        return 0
    if name == q or name.startswith(q + " "):
        return 1
    if symbol.startswith(q):
        return 2
    if name.startswith(q):
        return 3
    if re.search(rf"\b{re.escape(q)}", name):
        return 4
    return 5


_REGION_RANK = {"india": 0, "north_america": 1}

# What people call a company when its listing uses another name, so a search by
# everyday name finds it. Only names the exchanges' own search misses.
EVERYDAY_NAMES = {
    "sbi": "SBIN.NS", "lic": "LICI.NS", "lic india": "LICI.NS", "hul": "HINDUNILVR.NS", "zomato": "ETERNAL.NS",
    "ril": "RELIANCE.NS", "l&t": "LT.NS", "hcl": "HCLTECH.NS", "bob": "BANKBARODA.NS", "vi": "IDEA.NS",
    "hpcl": "HINDPETRO.NS", "iocl": "IOC.NS", "indian oil": "IOC.NS", "policybazaar": "POLICYBZR.NS", "groww": "GROWW.NS",
    "physics wallah": "PWL.NS", "physicswallah": "PWL.NS", "google": "GOOGL",
}
# The same for funds: most "bluechip" schemes are now named "large cap"
_FUND_WORDS = ((r"\bblue ?chip\b", "large cap"), (r"\bppfas\b", "parag parikh"))


def fund_wording(query: str) -> str:
    """A fund search in today's words, to try when the words as typed find nothing."""
    for pattern, word in _FUND_WORDS:
        query = re.sub(pattern, word, query, flags=re.IGNORECASE)
    return query


def merge_results(query: str, *sources: Iterable[Dict], limit: int = 20) -> List[Dict]:
    """One ranked list: an everyday name or exact symbol first, then India, then how well it matches.

    When a company and a fund match equally well, the company comes first.

    A company listed in several places appears once, at its best-ranked listing,
    with the other Indian exchange noted in also_on.
    """
    ticker = EVERYDAY_NAMES.get(query.strip().lower())
    known_as = symbol_for_ticker(ticker) if ticker else None

    def rank(result: Dict) -> Tuple:
        match = _match_rank(query, result)
        return (
            0 if result.get("owned") else 1,
            0 if result["symbol"] == known_as else 1,
            0 if match == 0 else 1,
            _REGION_RANK.get(result["region"], 2),
            match,
            1 if result["instrument_type"] == "mutual_fund" else 0,
            0 if result["exchange"] != "BSE" else 1,
        )

    merged: List[Dict] = []
    by_symbol: Dict[str, Dict] = {}
    by_company: Dict[str, Dict] = {}
    candidates = [r for source in sources for r in source]
    for result in sorted(candidates, key=rank):  # sorted() is stable, so earlier sources win ties
        known = by_symbol.get(result["symbol"])
        if known:
            for key, value in result.items():
                if known.get(key) in (None, ""):
                    known[key] = value
            continue
        if result["instrument_type"] != "mutual_fund" and not result.get("owned"):
            twin = by_company.get(_same_company(result["name"]))
            if twin:
                if {twin["exchange"], result["exchange"]} <= {"NSE", "BSE"} and result["exchange"] not in twin["also_on"]:
                    twin["also_on"].append(result["exchange"])
                continue
        entry = {**result, "also_on": list(result.get("also_on") or [])}
        by_symbol[entry["symbol"]] = entry
        by_company.setdefault(_same_company(entry["name"]), entry)
        merged.append(entry)
    return merged[:limit]
